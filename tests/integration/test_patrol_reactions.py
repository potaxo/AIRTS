"""Patrol encounters, bounded pursuit, builder work, and continuation."""

from pathlib import Path

import numpy as np
import pytest
from tests.integration.recovery_checks import RecoveryChecks
from tests.maps import placement, scenario_map

from airts.adapters.persistence import PersistenceError, load_simulation, save_simulation
from airts.adapters.replay import capture_replay, run_replay
from airts.contracts.automations import AutomationStatus, patrol_arrival_radius, patrol_parameters
from airts.contracts.commands import (
    CancelAutomationCommand,
    CreatePatrolCommand,
    HoldPositionCommand,
    ModifyAutomationCommand,
    MoveCommand,
    PauseAutomationCommand,
    ResumeAutomationCommand,
)
from airts.contracts.events import EventType
from airts.contracts.spatial import (
    Point,
    PointTarget,
    PolygonRegion,
    PolylineTarget,
    SpatialTarget,
    distance_to_target,
    rectangle_region,
)
from airts.navigation.collision.geometry import collision_radius
from airts.simulation import Simulation
from airts.systems.automation_execution import AutomationQueries
from airts.world.entities import UnitState


def patrol_simulation(
    kind: str = "scout",
    *,
    enemy_x: float = 11.5,
    building_kind: str = "resource_generator",
    building_owner: str = "player",
) -> Simulation:
    return Simulation(
        scenario_map(
            "patrol_encounters",
            "Patrol encounters",
            (50, 30),
            [
                placement("unit", kind, 4.5, 4.5),
                placement("enemy", "builder", enemy_x, 4.5, owner="enemy"),
                placement("building", building_kind, 12, 8, owner=building_owner),
            ],
        )
    )


ROUTE = PolylineTarget((Point(4.5, 4.5), Point(20.5, 4.5)))


def obstructed_patrol(
    count: int, obstacle: str
) -> tuple[Simulation, tuple[str, ...], PolylineTarget]:
    ids = tuple(f"patroller_{i:03d}" for i in range(count))
    entities = [
        {"id": key, "kind": "scout", "position": [3.5 + i % 8 * 1.2, 5.5 + i // 8 * 1.2]}
        for i, key in enumerate(ids)
    ]
    if obstacle == "building":
        entities.append({"id": "obstacle", "kind": "factory", "position": [24, 14]})
    elif obstacle == "occupied":
        entities.append({"id": "obstacle", "kind": "heavy_tank", "position": [24.5, 15.5]})
    simulation = Simulation(
        scenario_map(
            "obstructed_patrol",
            "Obstructed patrol",
            (60, 32),
            entities,
            terrain={
                "default": "grass",
                "rectangles": [[24, 15, 1, 1, obstacle]] if obstacle in {"rock", "water"} else [],
            },
        )
    )
    if obstacle == "occupied":
        assert simulation.execute(HoldPositionCommand(("obstacle",))).accepted
    return simulation, ids, PolylineTarget((Point(8.5, 15.5), Point(24.5, 15.5), Point(40.5, 15.5)))


# Rock and water share impassable routing, so use one terrain per route shape.
@pytest.mark.parametrize("count", [1, 48])
@pytest.mark.parametrize(
    ("area", "obstacle"),
    [
        pytest.param(False, "rock", id="line-rock"),
        pytest.param(False, "building", id="line-building"),
        pytest.param(False, "occupied", id="line-occupied"),
        pytest.param(True, "water", id="area-water"),
        pytest.param(True, "building", id="area-building"),
        pytest.param(True, "occupied", id="area-occupied"),
    ],
)
def test_patrol_visits_nearby_areas_when_exact_vertices_are_blocked(
    count: int, obstacle: str, area: bool
) -> None:
    simulation, ids, route = obstructed_patrol(count, obstacle)
    target = (
        PolygonRegion((Point(24.5, 15.5), Point(40.5, 15.5), Point(40.5, 27.5), Point(24.5, 27.5)))
        if area
        else route
    )
    result = simulation.execute(CreatePatrolCommand(ids, target))
    assert result.accepted and result.automation_id is not None, result.reason
    patrol = simulation.automations[result.automation_id]
    parameters = patrol_parameters(patrol)
    radius = max(collision_radius(simulation.entities[key].kind) for key in ids)
    # A crowded leg can advance within twice its arrival radius under the stall rule.
    arrival_scale = 2 if count > 1 else 1
    arrivals = tuple(
        (point, arrival.radius * arrival_scale)
        for point, arrival in zip(
            parameters.waypoints,
            parameters.arrival_areas(radius, count, simulation.game_map),
            strict=True,
        )
    )
    members = tuple(entity for entity in simulation.entities.values() if entity.is_movable)
    patrollers = tuple(simulation.entities[key] for key in ids)
    oracle = RecoveryChecks(simulation, tuple(entity.entity_id for entity in members))
    before = np.array([(entity.position.x, entity.position.y) for entity in members])
    clearances = tuple(collision_radius(entity.kind) - 1e-8 for entity in members)
    visited: dict[str, set[int]] = {key: set() for key in ids}
    blocked = simulation._building_cells()
    for _ in range(max(600, len(arrivals) * 50)):
        previous = tuple(entity.position for entity in members)
        before, _ = oracle.advance(before)
        for entity, start, clearance in zip(members, previous, clearances, strict=True):
            assert simulation._routes.disc_segment(start, entity.position, blocked, clearance)
        for entity in patrollers:
            member_visits = visited[entity.entity_id]
            for index, (point, distance) in enumerate(arrivals):
                if index not in member_visits and entity.position.distance_to(point) <= (
                    distance + 1e-9
                ):
                    member_visits.add(index)
        assert simulation.automation_route_count <= Simulation.TOTAL_AUTOMATION_ROUTE_BUDGET
    assert all(len(points) == len(arrivals) for points in visited.values()), visited
    assert patrol.status is AutomationStatus.ACTIVE
    assert simulation.navigation_field_build_count <= 2 * len(parameters.waypoints)
    if obstacle == "occupied":
        assert simulation.entities["obstacle"].state is UnitState.HOLDING


@pytest.mark.parametrize("rectangle", [False, True], ids=["line", "rectangle"])
@pytest.mark.parametrize("count", [3, 32])
def test_blocked_patrol_regions_modify_save_and_replay(
    tmp_path: Path, rectangle: bool, count: int
) -> None:
    simulation, ids, route = obstructed_patrol(count, "building")
    result = simulation.execute(CreatePatrolCommand(ids, PointTarget(Point(8, 22))))
    budget = simulation.AUTOMATION_ROUTE_BUDGET
    simulation.advance((count + budget - 1) // budget)
    assert all(simulation.entities[key].path for key in ids)
    target = rectangle_region(Point(24.5, 15.5), Point(40.5, 27.5)) if rectangle else route
    assert simulation.execute(
        ModifyAutomationCommand(result.automation_id or "", target=target)
    ).accepted
    assert all(not simulation.entities[key].path for key in ids)
    simulation.advance(30)
    destination = tmp_path / "nearby-patrol.json"
    save_simulation(simulation, destination)
    restored = load_simulation(destination)
    simulation.advance(180)
    restored.advance(180)
    assert restored.export_state() == simulation.export_state()
    assert run_replay(capture_replay(simulation)).snapshot() == simulation.snapshot()


def test_patrol_rejects_unreachable_regions_without_taking_control() -> None:
    simulation, ids, _ = obstructed_patrol(1, "rock")
    route = PolylineTarget((Point(8.5, 15.5), Point(80, 15.5)))
    assert not simulation.execute(CreatePatrolCommand(ids, route)).accepted
    assert not simulation.assignments
    isolated = Simulation(
        scenario_map(
            "isolated_patrol",
            "Isolated patrol",
            (32, 20),
            [placement("unit", "scout", 4.5, 10.5)],
            terrain={"default": "grass", "rectangles": [[14, 0, 3, 20, "water"]]},
        )
    )
    rejected = isolated.execute(
        CreatePatrolCommand(("unit",), PolylineTarget((Point(5.5, 10.5), Point(25.5, 10.5))))
    )
    assert not rejected.accepted and "NO_PATH_TO_PATROL_AREA" in rejected.reason
    assert not isolated.assignments


@pytest.mark.parametrize("narrow", [False, True], ids=["open", "one-cell-corridor"])
def test_line_patrol_uses_two_sides_when_the_terrain_allows_it(narrow: bool) -> None:
    simulation = Simulation(
        scenario_map(
            "patrol_lanes",
            "Patrol lanes",
            (30, 16),
            [
                placement("west", "scout", 8.5, 8.5),
                placement("east", "scout", 20.5, 8.5),
            ],
            terrain={
                "default": "water" if narrow else "grass",
                "rectangles": [[0, 8, 30, 1, "grass"]] if narrow else [],
            },
        )
    )
    route = PolylineTarget((Point(4.5, 8.5), Point(24.5, 8.5)))
    result = simulation.execute(CreatePatrolCommand(("west", "east"), route))
    assert result.accepted, result.reason
    simulation.advance()
    east = simulation.entities["east"].move_target
    west = simulation.entities["west"].move_target
    assert east is not None and east.x > 20.5
    assert west is not None and west.x < 8.5
    if narrow:
        assert west.y == east.y == 8.5
    else:
        assert west.y < 8.5 < east.y
        crossings: dict[str, set[bool]] = {"west": set(), "east": set()}
        for _ in range(240):
            before = {key: simulation.entities[key].position for key in crossings}
            simulation.advance()
            for key, directions in crossings.items():
                position = simulation.entities[key].position
                if (before[key].x < 15) != (position.x < 15):
                    heading_east = position.x > before[key].x
                    assert (position.y > 8.5) == heading_east
                    directions.add(heading_east)
        assert all(directions == {False, True} for directions in crossings.values())


@pytest.mark.parametrize("count", [48, 96])
def test_small_crowded_patrol_keeps_turning_without_requiring_exact_endpoint_arrival(
    count: int,
) -> None:
    simulation = Simulation(
        scenario_map(
            "crowded_small_patrol",
            "Crowded small patrol",
            (50, 35),
            [
                placement(f"unit_{i:03d}", "scout", 4.5 + i % 12 * 1.5, 4.5 + i // 12 * 1.5)
                for i in range(count)
            ],
        )
    )
    ids = tuple(simulation.entities)
    route = PolylineTarget(
        (Point(27, 12), Point(29, 12), Point(29, 14), Point(27, 14), Point(27, 12))
    )
    result = simulation.execute(CreatePatrolCommand(ids, route))
    assert result.accepted
    parameters = patrol_parameters(simulation.automations[result.automation_id or ""])
    visited = {key: set() for key in ids}
    for _ in range(400):
        simulation.advance()
        for key in ids:
            visited[key].add(parameters.waypoint_indices[key])
        assert simulation._routes.automation_route_count <= Simulation.TOTAL_AUTOMATION_ROUTE_BUDGET
    assert simulation.automations[result.automation_id or ""].status.value == "active"
    assert all(len(indices) >= 3 for indices in visited.values())
    assert all(simulation.assignments[key] == result.automation_id for key in ids)


@pytest.mark.parametrize("point_loop", [False, True])
def test_stalled_corner_skip_requires_contact_and_records_the_interrupted_leg(
    point_loop: bool,
) -> None:
    ids = tuple(f"u{i}" for i in range(16))
    world = Simulation(
        scenario_map(
            "contact",
            "Contact",
            (32, 32),
            [placement(key, "scout", 9.5 - i % 4, 11.5 - i // 4) for i, key in enumerate(ids)],
        )
    )
    target = (
        PointTarget(Point(13, 13), 2**0.5)
        if point_loop
        else rectangle_region(Point(12, 12), Point(14, 14))
    )
    result = world.execute(CreatePatrolCommand(ids, target))
    parameters = patrol_parameters(world.automations[result.automation_id or ""])
    # Only the first has both contact and proximity to its assigned lane end.
    for key in ids[:3]:
        unit = world.entities[key]
        parameters.waypoint_indices[key] = 1
        unit.path = [Point(unit.position.x + 1, 11.5) if key != ids[2] else Point(11.5, 11.5)]
        unit.move_target = unit.path[0]
        unit.no_progress_ticks = 12
    world.entities[ids[0]].contact_wait_ticks = 1
    world.entities[ids[2]].contact_wait_ticks = 1
    world.advance()
    assert parameters.waypoint_indices[ids[0]] == 2
    assert parameters.waypoint_indices[ids[1]] == 1
    assert parameters.waypoint_indices[ids[2]] == 1
    assert any(
        event.event_type is EventType.MOVEMENT_BLOCKED
        and event.subject_id == ids[0]
        and event.details["waypoint_index"] == 0
        and event.details.get("reason")
        == ("PATROL_WAYPOINT_CONGESTED" if point_loop else "PATROL_CORNER_CONGESTED")
        for event in world.events.events
    )


@pytest.mark.parametrize(
    ("shape", "count"),
    [("short", 480), ("short", 960), ("rectangle", 480), ("circle", 480), ("circle", 960)],
)
def test_large_patrol_physically_circulates_after_arrival(shape: str, count: int) -> None:
    ids = tuple(f"u{i:04}" for i in range(count))
    world = Simulation(
        scenario_map(
            "patrol_flow",
            "Patrol circulation",
            (132, 88),
            [placement(key, "scout", 4.5 + i % 24, 25.5 + i // 24) for i, key in enumerate(ids)],
        ),
        record_history=False,
    )
    target: SpatialTarget = {
        "short": PolylineTarget((Point(66, 40), Point(70, 40))),
        "rectangle": rectangle_region(Point(56, 32), Point(80, 48)),
        "circle": PointTarget(Point(68, 40), 1),
    }[shape]
    result = world.execute(CreatePatrolCommand(ids, target))
    assert result.accepted
    members = list(world.entities.values())
    window = 300 if count == 480 else 600
    world.advance(window)
    # A cursor can keep changing in a standstill. Require physical crossings
    # on both axes, well after the initial march from the west is over.
    positions = np.empty((window, len(ids), 2))
    for frame in positions:
        world.advance()
        assert world.automation_route_count <= Simulation.AUTOMATION_ROUTE_BUDGET
        frame[:] = [(unit.position.x, unit.position.y) for unit in members]
    x, y = positions.transpose(2, 0, 1)
    if shape == "short":
        crossed = (x.min(axis=0) < 67) & (x.max(axis=0) > 69)
        assert crossed.all()
    else:
        width, height = (8, 5) if shape == "rectangle" else (1, 1)
        crossed = np.logical_and.reduce(
            [
                np.any(((x - 68) * sx > width) & ((y - 40) * sy > height), axis=0)
                for sx in (-1, 1)
                for sy in (-1, 1)
            ]
        )
        assert crossed.mean() >= 0.95
    assert np.all(np.linalg.norm(np.ptp(positions, axis=0), axis=1) > 1.0)


def test_patrol_chases_beyond_weapon_range_kills_and_replays() -> None:
    simulation = patrol_simulation()
    result = simulation.execute(CreatePatrolCommand(("unit",), ROUTE))
    assert result.accepted
    simulation.advance()
    unit = simulation.entities["unit"]
    assert unit.pursue_target and unit.attack_target_id == "enemy"
    assert unit.path
    assert (
        unit.position.distance_to(simulation.entities["enemy"].position)
        > unit.kind.profile.attack_range
    )
    assert simulation.assignments["unit"] == result.automation_id
    simulation.advance(200)
    assert "enemy" not in simulation.entities
    assert not unit.pursue_target
    assert unit.state is UnitState.PATROLLING
    assert any(
        Point(*event.details["position"]).distance_to(ROUTE.points[1]) <= 2
        for event in simulation.events.query(
            event_types=frozenset({EventType.MOVEMENT_COMPLETED}), subject_id="unit"
        )
    )
    assert run_replay(capture_replay(simulation)).export_state() == simulation.export_state()


@pytest.mark.parametrize(
    "target, fleeing",
    [
        (PointTarget(Point(8, 8), radius=2), Point(18, 8)),
        (PolylineTarget((Point(4, 8), Point(35, 8))), Point(15, 16)),
        (rectangle_region(Point(4, 4), Point(35, 12)), Point(15, 20)),
    ],
    ids=["point-disk", "long-line", "filled-area"],
)
def test_patrol_leash_uses_geometry_and_returns_after_enemy_flees(
    target: SpatialTarget,
    fleeing: Point,
    tmp_path: Path,
) -> None:
    simulation = patrol_simulation(enemy_x=30.5)
    result = simulation.execute(CreatePatrolCommand(("unit",), target))
    simulation.advance(2)
    unit = simulation.entities["unit"]
    interrupted_goal = unit.move_target
    assert interrupted_goal is not None
    simulation.entities["enemy"].position = Point(unit.position.x + 6, unit.position.y)
    simulation.advance()
    assert unit.pursue_target
    cursor = patrol_parameters(simulation.automations[result.automation_id or ""]).waypoint_indices[
        "unit"
    ]
    save_path = tmp_path / "chasing.json"
    save_simulation(simulation, save_path)
    restored = load_simulation(save_path)
    for current in (simulation, restored):
        current.entities["enemy"].position = fleeing
        current.advance()
        patroller = current.entities["unit"]
        assert not patroller.pursue_target
        assert patroller.state is UnitState.PATROLLING
        assert patroller.move_target == interrupted_goal
        parameters = patrol_parameters(current.automations[result.automation_id or ""])
        assert parameters.waypoint_indices["unit"] == (cursor + 1) % len(parameters.waypoints)
    assert restored.export_state() == simulation.export_state()


def test_patrol_does_not_acquire_enemies_outside_vision_or_leash() -> None:
    simulation = patrol_simulation(enemy_x=20.5)
    assert simulation.execute(CreatePatrolCommand(("unit",), ROUTE)).accepted
    simulation.advance()
    assert not simulation.entities["unit"].pursue_target
    # Visible at the deployment position, but far from the actual patrol area.
    simulation = patrol_simulation(enemy_x=5.5)
    assert simulation.execute(CreatePatrolCommand(("unit",), PointTarget(Point(30, 20)))).accepted
    simulation.advance()
    assert not simulation.entities["unit"].pursue_target
    assert simulation.entities["unit"].path


def test_patrol_reactions_cover_members_deferred_by_route_budget() -> None:
    ids = tuple(f"scout_{index:02}" for index in range(40))
    simulation = Simulation(
        scenario_map(
            "group_patrol_encounter",
            "Group patrol encounter",
            (50, 30),
            [placement(key, "scout", 6.5 + i % 5, 5.5 + i // 5) for i, key in enumerate(ids)]
            + [placement("enemy", "builder", 11.5, 9.5, owner="enemy")],
        )
    )
    assert simulation.execute(
        CreatePatrolCommand(ids, PointTarget(Point(8.5, 8.5), radius=3))
    ).accepted
    simulation.advance()
    assert all(simulation.entities[key].pursue_target for key in ids)
    assert any(not simulation.entities[key].path for key in ids)
    simulation.entities["enemy"].position = Point(40.5, 20.5)
    simulation.advance()
    assert all(not simulation.entities[key].pursue_target for key in ids)


def test_builder_encounters_repairs_and_resumes_interrupted_leg(tmp_path: Path) -> None:
    simulation = patrol_simulation("builder")
    building = simulation.entities["building"]
    building.health -= 80
    result = simulation.execute(CreatePatrolCommand(("unit",), ROUTE))
    assert result.accepted
    simulation.advance()
    assert simulation.entities["unit"].repair_target_id is None
    for _ in range(50):
        simulation.advance()
        if simulation.entities["unit"].repair_target_id is not None:
            break
    builder = simulation.entities["unit"]
    assert builder.repair_target_id == "building"
    assert simulation.assignments["unit"] == result.automation_id
    save_path = tmp_path / "repairing.json"
    save_simulation(simulation, save_path)
    restored = load_simulation(save_path)
    simulation.advance(100)
    restored.advance(100)
    assert building.health == building.kind.profile.max_health
    assert builder.repair_target_id is None
    assert builder.state is UnitState.PATROLLING
    assert any(
        Point(*event.details["position"]).distance_to(Point(20.5, 4.5))
        <= patrol_arrival_radius(ROUTE.points, 1, collision_radius(builder.kind))
        for event in simulation.events.query(
            event_types=frozenset({EventType.MOVEMENT_COMPLETED}), subject_id="unit"
        )
    )
    assert restored.export_state() == simulation.export_state()
    building.health -= 20
    simulation.advance(100)
    assert building.health == building.kind.profile.max_health
    assert len(simulation.events.query(event_types=frozenset({EventType.REPAIR_COMPLETED}))) == 2


@pytest.mark.parametrize("ineligible", ["healthy", "enemy", "unfinished", "mobile"])
def test_builder_patrol_only_repairs_eligible_buildings(ineligible: str) -> None:
    simulation = patrol_simulation(
        "builder",
        building_kind="factory" if ineligible == "unfinished" else "resource_generator",
        building_owner="enemy" if ineligible == "enemy" else "player",
    )
    building = simulation.entities["building"]
    if ineligible in {"enemy", "unfinished"}:
        building.health -= 20
    if ineligible == "unfinished":
        building.construction_progress = 0.5
    elif ineligible == "mobile":
        simulation.entities["unit"].health -= 20
    assert simulation.execute(CreatePatrolCommand(("unit",), ROUTE)).accepted
    simulation.advance(80)
    assert simulation.entities["unit"].repair_target_id is None
    assert not simulation.events.query(event_types=frozenset({EventType.REPAIR_STARTED}))


def test_paused_builder_patrol_cannot_restore_active_repair(tmp_path: Path) -> None:
    simulation = patrol_simulation("builder")
    simulation.entities["building"].health -= 100
    result = simulation.execute(CreatePatrolCommand(("unit",), ROUTE))
    assert simulation.execute(PauseAutomationCommand(result.automation_id or "")).accepted
    simulation.entities["unit"].repair_target_id = "building"
    path = tmp_path / "invalid-paused-repair.json"
    save_simulation(simulation, path)
    with pytest.raises(PersistenceError, match="repair conflicts"):
        load_simulation(path)


@pytest.mark.parametrize("kind", ["scout", "builder"])
@pytest.mark.parametrize("control", ["pause", "cancel", "move", "removed-target"])
def test_patrol_reaction_obeys_control_and_target_removal(kind: str, control: str) -> None:
    simulation = patrol_simulation(kind)
    target = ROUTE
    if kind == "builder":
        simulation.entities["building"].health -= 100
        simulation.entities["unit"].position = Point(9.5, 8.5)
        target = PolylineTarget((Point(9.5, 8.5), Point(20.5, 8.5)))
    result = simulation.execute(CreatePatrolCommand(("unit",), target))
    simulation.advance()
    unit = simulation.entities["unit"]
    assert unit.pursue_target or unit.repair_target_id is not None
    automation_id = result.automation_id or ""
    if control == "pause":
        assert simulation.execute(PauseAutomationCommand(automation_id)).accepted
    elif control == "cancel":
        assert simulation.execute(CancelAutomationCommand(automation_id)).accepted
    elif control == "move":
        assert simulation.execute(MoveCommand(("unit",), Point(2.5, 20.5))).accepted
    else:
        assert simulation.remove_entity("enemy" if kind == "scout" else "building").accepted
    simulation.advance(2)
    assert not unit.pursue_target
    assert unit.repair_target_id is None
    if control == "pause":
        assert unit.state is UnitState.IDLE
        assert simulation.execute(ResumeAutomationCommand(automation_id)).accepted
        simulation.advance()
        assert unit.pursue_target or unit.repair_target_id is not None
    elif control == "removed-target":
        assert unit.state is UnitState.PATROLLING


@pytest.mark.parametrize(
    "target",
    [
        PointTarget(Point(40.5, 40.5), radius=10),
        PointTarget(Point(40.5, 40.5), radius=1),
        PolylineTarget((Point(15, 25), Point(75, 25), Point(75, 80))),
        PolygonRegion(
            (
                Point(25, 25),
                Point(85, 25),
                Point(85, 45),
                Point(45, 45),
                Point(45, 85),
                Point(25, 85),
            )
        ),
    ],
    ids=["disk", "local-disk", "bent-route", "concave-area"],
)
def test_patrol_broadphase_and_shared_queries_match_exhaustive_target_selection(
    target: SpatialTarget,
) -> None:
    simulation = Simulation(
        scenario_map(
            "query_geometry",
            "Query geometry",
            (120, 120),
            [
                placement(
                    f"enemy_{i:03}",
                    "builder",
                    2.5 + (i % 20) * 5,
                    2.5 + (i // 20) * 5,
                    owner="enemy",
                )
                for i in range(400)
            ],
        )
    )
    queries = AutomationQueries()
    eligible, index = queries.patrol_index(simulation, "player", target)
    expected = {
        key: entity.selection_position
        for key, entity in simulation.entities.items()
        if distance_to_target(entity.selection_position, target) <= Simulation.PATROL_PURSUIT_RADIUS
    }
    assert eligible == expected
    centers = (Point(16, 30), Point(80, 30), Point(45, 85), Point(90, 95))
    actual = index.nearest_many(tuple((point, 12.0) for point in centers))
    oracle = tuple(
        min(
            (key for key, enemy in expected.items() if point.distance_to(enemy) <= 12),
            key=lambda key: (point.distance_to(expected[key]), key),
            default=None,
        )
        for point in centers
    )
    assert actual == oracle
    cached, cached_index = queries.patrol_index(simulation, "player", target)
    assert (
        cached == expected
        and cached_index.nearest_many(tuple((point, 12.0) for point in centers)) == oracle
    )
