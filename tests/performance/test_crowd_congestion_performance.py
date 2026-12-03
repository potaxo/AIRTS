"""Performance contracts for saturated destinations and focus-fire crowds."""

from __future__ import annotations

from statistics import median
from time import perf_counter

import pygame
import pytest
from tests.performance.frame_pacing import RealFpsProbe, assert_real_fps

from airts.contracts.automations import (
    AutomationStatus,
    DefendParameters,
    patrol_arrival_radius,
    patrol_parameters,
)
from airts.contracts.commands import (
    AttackCommand,
    CreateDefendCommand,
    CreatePatrolCommand,
    CreateProductionCommand,
    MoveCommand,
    SetFormationCommand,
)
from airts.contracts.events import EventType
from airts.contracts.spatial import Point, PointTarget, rectangle_region
from airts.navigation.collision.geometry import collision_radius
from airts.navigation.spatial_index import SpatialIndex
from airts.presentation.app import AirtsApp
from airts.simulation import Simulation
from airts.systems.movement import skip_crowded_waypoints
from airts.world.map import load_map_data
from airts.world.units.catalog import EntityKind

LARGE_FORMATION_UNIT_COUNT = 400
BRIDGE_UNIT_COUNT = 400
MINIMUM_SETTLED_SCOUT_SPACING = 0.90
MAXIMUM_MOVING_OVERLAP_FRACTION = 0.10
SCOUT_CONTACT_DISTANCE = 0.60
BRIDGE_EAST_BANK_X = 63.5
DYNAMIC_DEFENSE_DISPLAY_SIZE = (1_920, 1_080)
DYNAMIC_DEFENSE_FRAME_COUNT = 100
DYNAMIC_DEFENSE_TARGET_FPS = 100


def _crowd_simulation(
    unit_count: int,
    *,
    enemy_position: Point | None = None,
    bridge: bool = False,
) -> tuple[Simulation, tuple[str, ...]]:
    if bridge:
        columns = 20
        start_x = 8.5
        start_y = 30.5
        map_width = 120
        map_height = 80
        terrain_rectangles = [[58, 0, 5, 35, "water"], [58, 44, 5, 36, "water"]]
    else:
        columns = 40
        start_x = 2.5
        start_y = 2.5
        map_width = 80
        map_height = 60
        terrain_rectangles = []
    entity_ids = tuple(f"scout_{index:04d}" for index in range(unit_count))
    entities: list[dict[str, object]] = [
        {
            "id": entity_id,
            "kind": "scout",
            "owner": "player",
            "position": [start_x + index % columns, start_y + index // columns],
        }
        for index, entity_id in enumerate(entity_ids)
    ]
    if enemy_position is not None:
        entities.append(
            {
                "id": "focus_target",
                "kind": "scout",
                "owner": "enemy",
                "position": [enemy_position.x, enemy_position.y],
            }
        )
    simulation = Simulation(
        load_map_data(
            {
                "id": f"crowd_congestion_{unit_count}",
                "name": "Crowd Congestion Performance",
                "width": map_width,
                "height": map_height,
                "terrain": {
                    "default": "grass",
                    "rectangles": terrain_rectangles,
                },
                "entities": entities,
            }
        ),
        random_seed=73,
    )
    if enemy_position is not None:
        simulation.entities["focus_target"].health = 1_000_000
    return simulation, entity_ids


@pytest.mark.usefixtures("dense_production")
def test_four_continuous_factories_defend_without_stutter_or_deep_overlap(
    check_timing: bool,
) -> None:
    """Repeated production must not globally rematch, stack, or stall a 300-unit defense."""

    defender_ids = tuple(f"defender_{index:03d}" for index in range(296))
    simulation = Simulation(
        load_map_data(
            {
                "id": "dynamic_factory_defense_real_fps",
                "name": "Dynamic Factory Defense Real FPS",
                "width": 80,
                "height": 64,
                "terrain": {"default": "grass", "rectangles": []},
                "entities": [
                    *(
                        {
                            "id": entity_id,
                            "kind": "scout",
                            "owner": "player",
                            "position": [3.5 + index % 20, 5.5 + index // 20],
                        }
                        for index, entity_id in enumerate(defender_ids)
                    ),
                    *(
                        {
                            "id": f"factory_{index}",
                            "kind": "factory",
                            "owner": "player",
                            "position": [3 + index * 6, 50],
                        }
                        for index in range(4)
                    ),
                ],
            }
        ),
        random_seed=113,
    )
    simulation.resources["player"] = 1_000_000
    target = rectangle_region(Point(40, 8), Point(68, 35))
    defend_result = simulation.execute(
        CreateDefendCommand(defender_ids, target, gathering_point=True)
    )
    assert defend_result.accepted
    defend = simulation.automations[defend_result.automation_id or ""]
    assert isinstance(defend.parameters, DefendParameters)
    original_stations = dict(defend.parameters.stations)
    production_results = tuple(
        simulation.execute(
            CreateProductionCommand(
                f"factory_{index}",
                EntityKind.SCOUT,
                1,
                defend_target=target,
                continuous=True,
            )
        )
        for index in range(4)
    )
    assert all(result.accepted for result in production_results)

    pygame.font.init()
    app = AirtsApp(simulation)
    app.resize_layout(DYNAMIC_DEFENSE_DISPLAY_SIZE)
    app.ui.font = pygame.font.Font(None, round(24 * app.ui_scale))
    app.ui.small_font = pygame.font.Font(None, round(19 * app.ui_scale))
    app.selected_entities = set(defender_ids)
    surface = pygame.Surface(DYNAMIC_DEFENSE_DISPLAY_SIZE)
    app._draw(surface)
    minimum_separation = float("inf")
    probe = RealFpsProbe()
    for frame in range(DYNAMIC_DEFENSE_FRAME_COUNT):
        if frame % (DYNAMIC_DEFENSE_TARGET_FPS // Simulation.TICKS_PER_SECOND) == 0:
            simulation.advance()
            live_ids = tuple(
                entity_id for entity_id, entity in simulation.entities.items() if entity.is_movable
            )
            index = SpatialIndex(
                {entity_id: simulation.entities[entity_id].position for entity_id in live_ids}
            )
            for first_id, second_id in index.candidate_pairs(SCOUT_CONTACT_DISTANCE):
                minimum_separation = min(
                    minimum_separation,
                    simulation.entities[first_id].position.distance_to(
                        simulation.entities[second_id].position
                    ),
                )
        app._draw(surface)
        probe.frame_completed()

    shared_stations = {
        entity_id: parameters.stations[entity_id]
        for automation in simulation.automations.values()
        if isinstance((parameters := automation.parameters), DefendParameters)
        and parameters.target == target
        for entity_id in automation.entity_ids
    }
    assert simulation.tick == Simulation.TICKS_PER_SECOND
    assert len(shared_stations) == 304
    assert len(set(shared_stations.values())) == len(shared_stations)
    assert all(
        shared_stations[entity_id] == station for entity_id, station in original_stations.items()
    )
    assert minimum_separation >= SCOUT_CONTACT_DISTANCE * (1.0 - MAXIMUM_MOVING_OVERLAP_FRACTION)
    building_cells = simulation._building_cells()
    assert all(
        entity.occupied_cells.isdisjoint(building_cells)
        for entity in simulation.entities.values()
        if entity.is_movable
    )
    if check_timing:
        assert_real_fps(
            probe,
            DYNAMIC_DEFENSE_TARGET_FPS,
            "four-factory dynamic 300-scout defense",
        )


def _minimum_unit_separation(
    simulation: Simulation,
    entity_ids: tuple[str, ...],
    search_radius: float,
) -> float:
    positions = {entity_id: simulation.entities[entity_id].position for entity_id in entity_ids}
    index = SpatialIndex(positions)
    return min(
        (
            positions[first_id].distance_to(positions[second_id])
            for first_id, second_id in index.candidate_pairs(search_radius)
        ),
        default=float("inf"),
    )


def test_focus_attackers_hold_at_weapon_range_instead_of_converging_on_adjacency() -> None:
    simulation, entity_ids = _crowd_simulation(64, enemy_position=Point(46.5, 5.5))
    result = simulation.execute(AttackCommand(entity_ids, "focus_target"))

    simulation.advance(60)

    target = simulation.entities["focus_target"]
    in_range = tuple(
        simulation.entities[entity_id]
        for entity_id in entity_ids
        if entity_id in simulation.entities
        and simulation.entities[entity_id].position.distance_to(target.position)
        <= simulation.entities[entity_id].kind.profile.attack_range
    )
    assert result.accepted
    assert len(in_range) >= 16
    assert all(not entity.path and entity.move_target is None for entity in in_range)


def test_tiny_defend_area_allocates_distinct_physical_stations() -> None:
    simulation, entity_ids = _crowd_simulation(128)
    target = rectangle_region(Point(60, 28), Point(62, 30))
    result = simulation.execute(CreateDefendCommand(entity_ids, target))

    automation = simulation.automations[result.automation_id or ""]
    assert isinstance(automation.parameters, DefendParameters)
    stations = tuple(automation.parameters.stations.values())
    assert result.accepted
    assert len(set(stations)) == len(entity_ids)
    assert (
        min(
            first.distance_to(second)
            for index, first in enumerate(stations)
            for second in stations[index + 1 :]
        )
        >= MINIMUM_SETTLED_SCOUT_SPACING
    )


@pytest.mark.parametrize("point_loop", [False, True], ids=["rectangle", "point"])
def test_tiny_patrol_area_follows_route_points_and_keeps_turning_under_crowding(
    point_loop: bool,
) -> None:
    simulation, entity_ids = _crowd_simulation(128)
    box = rectangle_region(Point(60, 28), Point(62, 30))
    target = PointTarget(Point(60, 28)) if point_loop else box
    result = simulation.execute(CreatePatrolCommand(entity_ids, target))
    assert result.accepted
    automation = simulation.automations[result.automation_id or ""]
    parameters = patrol_parameters(automation)
    if not point_loop:
        assert parameters.waypoints == box.points
    starts = list(parameters.waypoint_indices.values())
    assert [starts.count(index) for index in range(4)] == [32] * 4

    simulation.advance(8)

    destinations = tuple(simulation.entities[entity_id].move_target for entity_id in entity_ids)
    assert all(destination is not None for destination in destinations)
    concrete = tuple(destination for destination in destinations if destination is not None)
    # Patrol entry points are shared; mobile clearance, rather than a distinct
    # permanent parking station, separates members throughout the route below.
    for key, destination in zip(entity_ids, concrete, strict=True):
        index = (parameters.waypoint_indices[key] - 1) % len(parameters.waypoints)
        radius = patrol_arrival_radius(
            parameters.waypoints,
            index,
            collision_radius(simulation.entities[key].kind),
            len(entity_ids),
        )
        assert destination.distance_to(parameters.waypoints[index]) <= radius + 1e-9
    visited = {key: set() for key in entity_ids}
    late_start = {}
    displaced: set[str] = set()
    for step in range(400):
        previous = {key: simulation.entities[key].position for key in entity_ids}
        if step == 200:
            late_start = previous
        simulation.advance()
        for key in entity_ids:
            visited[key].add(parameters.waypoint_indices[key])
            position = simulation.entities[key].position
            assert position.distance_to(previous[key]) <= (
                simulation.entities[key].speed * Simulation.TICK_SECONDS + 1e-8
            )
            if step >= 200 and position.distance_to(late_start[key]) >= 1.0:
                displaced.add(key)
        index = SpatialIndex({key: simulation.entities[key].position for key in entity_ids})
        for first, second in index.candidate_pairs(SCOUT_CONTACT_DISTANCE):
            assert (
                simulation.entities[first].position.distance_to(
                    simulation.entities[second].position
                )
                >= SCOUT_CONTACT_DISTANCE - 1e-8
            )
    assert automation.status is AutomationStatus.ACTIVE
    assert all(len(indices) >= 3 for indices in visited.values())
    assert displaced == set(entity_ids)
    assert any(
        event.event_type is EventType.MOVEMENT_BLOCKED
        and event.details.get("reason")
        == ("PATROL_WAYPOINT_CONGESTED" if point_loop else "PATROL_CORNER_CONGESTED")
        for event in simulation.events.events
    )


def test_crowded_waypoint_lookahead_preserves_the_bridge_turn() -> None:
    simulation, entity_ids = _crowd_simulation(8, bridge=True)
    mover = simulation.entities[entity_ids[0]]
    allowed_conflicts = frozenset(entity_ids)
    mover_position = Point(57.5, 28.5)
    simulation.occupancy.move(mover.entity_id, frozenset({(57, 28)}), allowed_conflicts)
    mover.position = mover_position
    for y, entity_id in zip(range(29, 36), entity_ids[1:], strict=True):
        blocker = simulation.entities[entity_id]
        blocker_position = Point(57.5, y + 0.5)
        simulation.occupancy.move(entity_id, frozenset({(57, y)}), allowed_conflicts)
        blocker.position = blocker_position
    mover.path = [
        *(Point(57.5, y + 0.5) for y in range(29, 36)),
        *(Point(x + 0.5, 35.5) for x in range(58, 66)),
    ]

    skip_crowded_waypoints(simulation, mover)

    assert mover.path[0] == Point(57.5, 35.5)


def test_large_scout_move_flows_past_a_yielding_friendly_heavy_without_jitter() -> None:
    scout_count = 152
    scout_ids = tuple(f"scout_{index:04d}" for index in range(scout_count))
    simulation = Simulation(
        load_map_data(
            {
                "id": "stationary_heavy_anchor",
                "name": "Stationary Heavy Anchor",
                "width": 44,
                "height": 44,
                "terrain": {"default": "grass", "rectangles": []},
                "entities": [
                    *(
                        {
                            "id": entity_id,
                            "kind": "scout",
                            "owner": "player",
                            "position": [8.5 + index % 19, 26.5 + index // 19],
                        }
                        for index, entity_id in enumerate(scout_ids)
                    ),
                    {
                        "id": "stationary_heavy",
                        "kind": "heavy_tank",
                        "owner": "player",
                        "position": [17.5, 20.5],
                    },
                ],
            }
        ),
        random_seed=91,
    )
    simulation.entities["stationary_heavy"].health = 1_000_000
    starts = {entity_id: simulation.entities[entity_id].position for entity_id in scout_ids}

    assert simulation.execute(MoveCommand(scout_ids, Point(17.5, 4.5))).accepted
    for _ in range(50):
        heavy = simulation.entities["stationary_heavy"]
        previous = heavy.position
        simulation.advance()
        assert heavy.position.distance_to(previous) <= heavy.speed * Simulation.TICK_SECONDS + 1e-8
        assert not heavy.path and heavy.move_target is None and not heavy.pursue_target
        assert all(
            heavy.position.distance_to(entity.position)
            >= collision_radius(heavy.kind) + collision_radius(entity.kind) - 1e-8
            for entity in simulation.entities.values()
            if entity.is_movable and entity.entity_id != heavy.entity_id
        )

    progressed = sum(
        starts[entity_id].y - simulation.entities[entity_id].position.y >= 8.0
        for entity_id in scout_ids
        if entity_id in simulation.entities
    )
    assert progressed >= 145, (
        f"only {progressed} of {scout_count} scouts made northward progress around the anchor"
    )


def test_large_tiny_defend_formation_settles_with_clearance_and_realtime_ticks(
    check_timing: bool,
) -> None:
    simulation, entity_ids = _crowd_simulation(LARGE_FORMATION_UNIT_COUNT)
    target = rectangle_region(Point(65, 28), Point(67, 30))
    result = simulation.execute(CreateDefendCommand(entity_ids, target))
    assert result.accepted
    automation = simulation.automations[result.automation_id or ""]
    assert isinstance(automation.parameters, DefendParameters)
    tick_times: list[float] = []

    unsettled = len(entity_ids)
    while simulation.tick < 800 and unsettled:
        started = perf_counter()
        simulation.advance()
        tick_times.append(perf_counter() - started)
        unsettled = sum(
            bool(simulation.entities[entity_id].path)
            or simulation.entities[entity_id].position.distance_to(
                automation.parameters.stations[entity_id]
            )
            > Simulation.DEFEND_FORMATION_TOLERANCE
            for entity_id in entity_ids
        )

    ordered = sorted(tick_times)
    p95 = ordered[int(len(ordered) * 0.95) - 1]
    center = Point(66, 29)
    distances = sorted(
        simulation.entities[entity_id].position.distance_to(
            automation.parameters.stations[entity_id]
        )
        for entity_id in entity_ids
    )
    assert unsettled == 0, (
        f"{unsettled} of {len(entity_ids)} defenders remained unsettled at tick {simulation.tick}; "
        f"{sum(bool(simulation.entities[item].path) for item in entity_ids)} retained paths, "
        f"{sum(simulation.entities[item].collision_pressure > 0 for item in entity_ids)} under collision pressure, "
        f"{sum(simulation.entities[item].route_ticks >= Simulation.DESTINATION_REPATH_TICKS for item in entity_ids)} on mature routes, "
        f"{sum(simulation.entities[item].position.distance_to(center) <= automation.parameters.assembly_radius + Simulation.DEFEND_FORMATION_TOLERANCE for item in entity_ids)} inside the assembly envelope, "
        f"{sum(distance <= 1.0 for distance in distances)} were within one unit, "
        f"median station distance {distances[len(distances) // 2]:.2f}, "
        f"maximum {distances[-1]:.2f}, and "
        f"{simulation.navigation_field_build_count} navigation fields were built; "
        f"measured tick p95 was {p95 * 1_000:.1f} ms"
    )
    assert all(not simulation.entities[entity_id].path for entity_id in entity_ids)
    assert all(
        simulation.entities[entity_id].position.distance_to(center)
        <= automation.parameters.assembly_radius + Simulation.DEFEND_FORMATION_TOLERANCE
        for entity_id in entity_ids
    )
    minimum_separation = _minimum_unit_separation(
        simulation,
        entity_ids,
        MINIMUM_SETTLED_SCOUT_SPACING,
    )
    assert minimum_separation >= MINIMUM_SETTLED_SCOUT_SPACING, (
        f"settled defenders were only {minimum_separation:.3f} units apart"
    )
    if check_timing:
        assert p95 < Simulation.TICK_SECONDS, (
            f"tiny-defense ticks had median {median(tick_times) * 1_000:.1f} ms, "
            f"p95 {p95 * 1_000:.1f} ms, max {max(tick_times) * 1_000:.1f} ms, and "
            f"{simulation.collision_pair_check_count} final collision checks"
        )


def test_large_bridge_queue_fully_crosses_without_deep_overlap() -> None:
    simulation, entity_ids = _crowd_simulation(BRIDGE_UNIT_COUNT, bridge=True)
    target = rectangle_region(Point(100, 38), Point(102, 40))
    result = simulation.execute(CreateDefendCommand(entity_ids, target))
    assert result.accepted
    automation = simulation.automations[result.automation_id or ""]
    assert isinstance(automation.parameters, DefendParameters)
    assert all(
        station.x > BRIDGE_EAST_BANK_X for station in automation.parameters.stations.values()
    )

    crossed = 0
    while simulation.tick < 1_200 and crossed < len(entity_ids):
        simulation.advance()
        crossed = sum(
            simulation.entities[entity_id].position.x >= BRIDGE_EAST_BANK_X
            for entity_id in entity_ids
        )

    assert crossed == len(entity_ids), (
        f"only {crossed} of {len(entity_ids)} scouts crossed; every ordered unit must reach "
        f"the east bank even if bridge throughput is slow"
    )

    minimum_separation = _minimum_unit_separation(
        simulation,
        entity_ids,
        SCOUT_CONTACT_DISTANCE,
    )
    required_separation = SCOUT_CONTACT_DISTANCE * (1.0 - MAXIMUM_MOVING_OVERLAP_FRACTION)
    assert minimum_separation >= required_separation, (
        f"bridge force crossed with {minimum_separation:.3f} center separation; overlap may not "
        f"exceed {MAXIMUM_MOVING_OVERLAP_FRACTION:.0%} of scout contact distance"
    )


@pytest.mark.parametrize("queued", [False, True])
def test_thousand_entity_focus_attack_holds_range_and_fits_realtime_budget(
    queued: bool,
    check_timing: bool,
) -> None:
    simulation, entity_ids = _crowd_simulation(999, enemy_position=Point(70.5, 30.5))
    starts = {key: simulation.entities[key].position for key in entity_ids}
    assert simulation.execute(AttackCommand(entity_ids, "focus_target", queued=queued)).accepted
    startup_times = []
    for tick in range(200):
        started = perf_counter()
        simulation.advance()
        if tick < 3:
            startup_times.append(perf_counter() - started)
        if tick == 0:
            assert sum(bool(simulation.entities[key].path) for key in entity_ids) >= 500
        if tick == 2:
            assert all(
                simulation.entities[key].position.distance_to(starts[key]) > 0.01
                for key in entity_ids
            )
    tick_times: list[float] = []

    for _ in range(20):
        started = perf_counter()
        simulation.advance()
        tick_times.append(perf_counter() - started)

    ordered = sorted(tick_times)
    p95 = ordered[int(len(ordered) * 0.95) - 1]
    target = simulation.entities["focus_target"]
    in_range = tuple(
        simulation.entities[entity_id]
        for entity_id in entity_ids
        if entity_id in simulation.entities
        and simulation.entities[entity_id].position.distance_to(target.position)
        <= simulation.entities[entity_id].kind.profile.attack_range
    )
    assert len(in_range) >= 24
    assert all(not entity.path and entity.move_target is None for entity in in_range)
    if check_timing:
        assert max(startup_times) < Simulation.TICK_SECONDS
        assert p95 < Simulation.TICK_SECONDS, (
            f"focus ticks had median {median(tick_times) * 1_000:.1f} ms, "
            f"p95 {p95 * 1_000:.1f} ms, max {max(tick_times) * 1_000:.1f} ms, and "
            f"{len(simulation.projectiles)} live projectiles"
        )


@pytest.mark.parametrize("queued", [False, True])
def test_thousand_entity_strict_attack_keeps_layout_with_bounded_shared_routes(
    queued: bool, check_timing: bool
) -> None:
    simulation, ids = _crowd_simulation(999, enemy_position=Point(70.5, 30.5))
    starts = {key: simulation.entities[key].position for key in ids}
    assert simulation.execute(SetFormationCommand(ids, True)).accepted
    assert simulation.execute(AttackCommand(ids, "focus_target", queued=queued)).accepted
    startup_times = []
    for tick in range(200):
        started = perf_counter()
        simulation.advance()
        if tick < 3:
            startup_times.append(perf_counter() - started)
        if tick == 0:
            assert sum(bool(simulation.entities[key].path) for key in ids) >= 500
        if tick == 2:
            assert all(
                simulation.entities[key].position.distance_to(starts[key]) > 0.01 for key in ids
            )
        assert simulation._routes.combat_route_count <= Simulation.COMBAT_PATH_BUDGET
    times = []
    for _ in range(20):
        started = perf_counter()
        simulation.advance()
        times.append(perf_counter() - started)
    # Earlier engagement lets the armed focus target inflict real casualties;
    # layout ownership follows live members rather than requiring immortality.
    live_ids = tuple(key for key in ids if key in simulation.entities)
    removed = set(ids) - set(live_ids)
    combat_deaths = {
        event.subject_id
        for event in simulation.events.query(event_types=frozenset({EventType.ENTITY_REMOVED}))
        if event.details.get("reason") == "COMBAT_DESTROYED"
    }
    assert removed <= combat_deaths
    assert live_ids
    assert len({simulation.entities[key].formation_goal for key in live_ids}) == 1
    for key in live_ids:
        unit = simulation.entities[key]
        assert unit.formation_goal is not None and unit.formation_offset is not None
        assert not unit.path
        assert (
            unit.position.distance_to(
                Point(
                    unit.formation_goal.x + unit.formation_offset.x,
                    unit.formation_goal.y + unit.formation_offset.y,
                )
            )
            < 0.05
        )
        assert unit.pursue_target and unit.attack_target_id == "focus_target"
    assert simulation.projectiles or simulation.entities["focus_target"].health < 1_000_000
    if check_timing:
        assert max(startup_times) < Simulation.TICK_SECONDS
        assert sorted(times)[int(len(times) * 0.95) - 1] < Simulation.TICK_SECONDS
