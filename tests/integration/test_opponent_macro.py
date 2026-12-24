"""Surplus spending and connected base growth under real production and combat."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

import pytest

from airts.contracts.automations import (
    AutomationStatus,
    ConstructionParameters,
    ProductionParameters,
)
from airts.contracts.commands import (
    CreateConstructionCommand,
    CreateProductionBatchCommand,
    CreateProductionCommand,
    MoveCommand,
    SetAIIncomeMultiplierCommand,
)
from airts.contracts.events import EventType
from airts.contracts.spatial import Point
from airts.simulation import Simulation
from airts.systems import economy, opponent_ai
from airts.systems.spawning import factory_exit_cells
from airts.world.map import Terrain, footprint_cells, load_map_data
from airts.world.opponents import SquadPhase
from airts.world.skirmish import create_skirmish_map
from airts.world.units import catalog
from airts.world.units.catalog import EntityKind


def developed_base(*, battle: bool = False) -> Simulation:
    entities: list[dict[str, object]] = [
        {"id": "human_factory", "kind": "factory", "position": [8, 8], "owner": "player"},
        {"id": "center", "kind": "command_center", "position": [154, 120], "owner": "ai"},
        {"id": "extractor", "kind": "resource_generator", "position": [168, 120], "owner": "ai"},
    ]
    entities.extend(
        {"id": f"factory_{i}", "kind": "factory", "position": [130 + i * 7, 110], "owner": "ai"}
        for i in range(4)
    )
    entities.extend(
        {
            "id": f"synth_{i}",
            "kind": "matter_synthesizer",
            "position": [130 + i * 5, 102],
            "owner": "ai",
        }
        for i in range(8)
    )
    entities.extend(
        {"id": f"worker_{i}", "kind": "builder", "position": [135.5 + i * 2, 124.5], "owner": "ai"}
        for i in range(6)
    )
    if battle:
        entities.extend(
            {
                "id": f"army_{i}",
                "kind": "heavy_tank" if i % 3 == 0 else "light_tank",
                "position": [116.5 + i % 12, 79.5 + i // 12],
                "owner": "ai",
            }
            for i in range(96)
        )
        entities.extend(
            {
                "id": f"enemy_{i}",
                "kind": "heavy_tank",
                "position": [96.5 + i % 8, 79.5 + i // 8],
                "owner": "player",
            }
            for i in range(72)
        )
        entities.append(
            {"id": "forward_factory", "kind": "factory", "position": [114, 94], "owner": "ai"}
        )
    simulation = Simulation(
        load_map_data(
            {
                "id": "developed-base",
                "name": "Developed base",
                "width": 192,
                "height": 160,
                "terrain": {
                    "default": "grass",
                    "rectangles": [[64, 0, 1, 160, "rock"], [65, 134, 127, 2, "road"]],
                },
                "resource_sites": [[168, 120], [170, 100], [170, 80], [86, 40], [28, 80]],
                "entities": entities,
                "match_slots": [
                    {"owner": "player", "controller": "player", "team": 1},
                    {"owner": "ai", "controller": "ai", "team": 2},
                ],
            }
        )
    )
    for entity in simulation.entities.values():
        if entity.owner_id == "ai" and entity.kind.upgrades:
            entity.upgrade.tier = 3
    economy.rebuild_income(simulation)
    simulation.resources["ai"] = 30000
    return simulation


def test_roster_tracks_replacement_reclassification_and_equal_size_edits() -> None:
    simulation = developed_base()
    opponent_ai._DecisionWorld(simulation)
    entities = simulation.entities
    worker = entities.pop("worker_1")
    entities["a"] = replace(worker, entity_id="a", owner_id="player")
    entities["worker_2"] = replace(entities["worker_2"], health=1)
    entities["worker_3"].kind = EntityKind.SCOUT
    entities["worker_4"].owner_id = "player"
    world = opponent_ai._DecisionWorld(simulation)
    ordered = [entities[key] for key in sorted(entities)]
    assert list(world.owned) == list(dict.fromkeys(unit.owner_id for unit in ordered))
    for owner, members in world.owned.items():
        expected = [unit for unit in ordered if unit.owner_id == owner]
        assert members == expected
        assert list(world.kinds[owner]) == list(dict.fromkeys(unit.kind for unit in expected))
        for kind, group in world.kinds[owner].items():
            assert group == [unit for unit in expected if unit.kind == kind]


def test_enemy_snapshot_tracks_building_centers_completion_and_replacement() -> None:
    simulation = developed_base(battle=True)
    home = Point(154, 120)

    def decide() -> opponent_ai._Decision:
        return opponent_ai._Decision(
            simulation,
            "ai",
            simulation.opponents["ai"],
            opponent_ai._DecisionWorld(simulation),
            home,
            home,
        )

    factory = simulation.entities["human_factory"]
    tank = simulation.entities["enemy_0"]
    tank.construction_progress = 0.5
    first = decide()
    assert first.nearest_enemy(factory.selection_position) is factory
    assert first.sensors.buildings == [factory]
    assert first.nearest_enemy(tank.position) is tank
    assert not first.threats(tank.position, 0)
    replacement = replace(tank, position=Point(80.5, 90.5), construction_progress=None)
    simulation.entities[tank.entity_id] = replacement
    second = decide()
    assert second.nearest_enemy(replacement.position) is replacement
    assert second.threats(replacement.position, 0) == [replacement]
    assert not second.threats(tank.position, 0)


def test_bridge_support_follows_a_changed_home_with_unchanged_assets() -> None:
    simulation = developed_base()
    site = simulation.entities["extractor"].selection_position
    x, y = simulation.game_map.cell_for(site)
    rows = list(simulation.game_map.terrain)
    rows[y] = (*rows[y][:x], Terrain.BRIDGE, *rows[y][x + 1 :])
    simulation.game_map = replace(simulation.game_map, terrain=tuple(rows))

    def gaps(home: Point) -> list[Point]:
        decision = opponent_ai._Decision(
            simulation,
            "ai",
            simulation.opponents["ai"],
            opponent_ai._DecisionWorld(simulation),
            home,
            home,
        )
        return opponent_ai._coverage_gaps(decision, [], EntityKind.TURRET)

    north, south = Point(site.x, site.y - 12), Point(site.x, site.y + 12)
    assert north in gaps(north)
    assert south in gaps(south)


def test_expansion_sites_share_reservations_but_keep_distinct_builder_access() -> None:
    simulation = developed_base()
    home = Point(154, 120)
    decision = opponent_ai._Decision(
        simulation,
        "ai",
        simulation.opponents["ai"],
        opponent_ai._DecisionWorld(simulation),
        home,
        home,
    )
    # Both are clear resource sites. Only the eastern site has a reachable
    # approach on the builders' side of the impassable rock wall.
    for center, reachable in ((Point(28, 80), False), (Point(86, 40), True)):
        selected = opponent_ai._construction_site(
            decision,
            EntityKind.RESOURCE_GENERATOR,
            center,
            list(decision.builders),
            exact_resource_site=True,
        )
        assert (selected is not None) == reachable
        if selected is not None:
            builder, target = selected
            assert target == center
            assert simulation.execute(
                CreateConstructionCommand(
                    builder.entity_id, EntityKind.RESOURCE_GENERATOR, target, owner_id="ai"
                )
            ).accepted


def test_decision_queries_refresh_after_construction_override_and_production() -> None:
    simulation = developed_base()
    home = Point(154, 120)
    decision = opponent_ai._Decision(
        simulation,
        "ai",
        simulation.opponents["ai"],
        opponent_ai._DecisionWorld(simulation),
        home,
        home,
    )
    pending = opponent_ai._pending_construction(decision)
    assert not pending
    before = opponent_ai._production_forecast(decision).capacity
    cash = opponent_ai._available_cash(decision)
    builders = list(decision.builders)
    site = opponent_ai._construction_site(decision, EntityKind.TURRET, Point(148, 140), builders)
    assert site is not None
    builder, point = site
    result = decision.submit(
        CreateConstructionCommand(builder.entity_id, EntityKind.TURRET, point, owner_id="ai")
    )
    assert result is not None and result.accepted
    pending = opponent_ai._pending_construction(decision)
    assert len(pending) == 1 and pending[0].position == point
    assert (
        opponent_ai._available_cash(decision) == cash - EntityKind.TURRET.profile.construction_cost
    )
    other = opponent_ai._construction_site(decision, EntityKind.TURRET, Point(148, 140), builders)
    assert other is None or other[1] != point
    result = decision.submit(MoveCommand((builder.entity_id,), Point(140.5, 145.5), "ai"))
    assert result is not None and result.accepted
    assert not opponent_ai._pending_construction(decision)
    assert opponent_ai._available_cash(decision) == cash
    result = decision.submit(
        CreateProductionCommand("factory_0", EntityKind.HEAVY_TANK, target_count=1, owner_id="ai")
    )
    assert result is not None and result.accepted
    assert opponent_ai._production_forecast(decision).capacity != before
    assert (
        opponent_ai._available_cash(decision)
        == cash - EntityKind.HEAVY_TANK.profile.production_cost
    )


def test_rich_ai_caps_funded_batches_and_keeps_unfinished_factory_jobs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    kind = EntityKind.LIGHT_TANK
    monkeypatch.setitem(catalog._ENTITY_PROFILES, kind, replace(kind.profile, production_ticks=1))
    monkeypatch.setattr(opponent_ai, "_composition_goal", lambda *args, **kwargs: kind)
    simulation = developed_base(battle=True)
    home = Point(154, 120)
    memory = simulation.opponents["ai"]
    for entity in list(simulation.entities.values()):
        if entity.kind.production_kinds and entity.entity_id not in {"factory_0", "human_factory"}:
            simulation.remove_entity(entity.entity_id)
    world = opponent_ai._DecisionWorld(simulation)
    decision = opponent_ai._Decision(simulation, "ai", memory, world, home, home)
    cash = simulation.resources["ai"]

    opponent_ai._plan_production(decision, threatened=False)
    (batch,) = simulation.production_queue("factory_0")
    assert isinstance(batch.parameters, ProductionParameters)
    assert not batch.parameters.continuous
    assert batch.parameters.target_count == opponent_ai.MAX_PRODUCTION_BATCH
    assert (
        opponent_ai._production_forecast(decision).committed
        == batch.parameters.target_count * kind.profile.production_cost
    )
    assert opponent_ai._available_cash(decision) < cash

    opponent_ai._plan_production(decision, threatened=True)
    next_decision = opponent_ai._Decision(simulation, "ai", memory, world, home, home)
    opponent_ai._plan_production(next_decision, threatened=True)
    assert next_decision.orders == 0
    assert simulation.production_queue("factory_0") == (batch,)


def test_forecast_counts_only_remaining_batches_and_prices_paid_work_once() -> None:
    world = developed_base()
    light, heavy = EntityKind.LIGHT_TANK, EntityKind.HEAVY_TANK
    assert world.execute(
        CreateProductionBatchCommand(
            "factory_0", ((light, 3), (heavy, 2), (light, 1)), owner_id="ai"
        )
    ).accepted
    order = world.production_queue("factory_0")[0].parameters
    assert isinstance(order, ProductionParameters)
    order.sequence_produced = order.produced_count = 1
    order.cost_paid = True
    home = Point(154, 120)
    decision = opponent_ai._Decision(
        world, "ai", world.opponents["ai"], opponent_ai._DecisionWorld(world), home, home
    )
    forecast = opponent_ai._production_forecast(decision)
    assert forecast.counts[light] == 3 and forecast.counts[heavy] == 2
    assert forecast.committed == 2 * (light.profile.production_cost + heavy.profile.production_cost)
    mixed = (3 * light.profile.production_cost + 2 * heavy.profile.production_cost) / (
        3 * light.profile.production_ticks + 2 * heavy.profile.production_ticks
    )
    idle = light.profile.production_cost / light.profile.production_ticks
    assert forecast.capacity == pytest.approx((mixed + 3 * idle) * world.TICKS_PER_SECOND)


def test_economic_production_uses_kind_counts_without_constructing_tactical_sensors() -> None:
    simulation = developed_base()
    assert simulation.execute(
        CreateProductionCommand("factory_0", EntityKind.LIGHT_TANK, target_count=2, owner_id="ai")
    ).accepted
    world = opponent_ai._DecisionWorld(simulation)
    decision = opponent_ai._Decision(
        simulation, "ai", simulation.opponents["ai"], world, Point(154, 120), Point(154, 120)
    )
    forecast = opponent_ai._production_forecast(decision)
    assert forecast.counts[EntityKind.LIGHT_TANK] == 2
    assert forecast.committed > 0 and forecast.income > 0 and forecast.capacity > 0
    assert opponent_ai._available_cash(decision) < simulation.resources["ai"]
    assert not world._enemies
    assert not world._views
    assert forecast.counts[EntityKind.BUILDER] >= len(decision.builders)


@pytest.mark.parametrize("near,complete", ((False, True), (True, False), (True, True)))
def test_economic_threat_alarm_matches_tactical_ranking_without_selecting_a_target(
    near: bool, complete: bool
) -> None:
    data = developed_base().game_map.to_dict()
    data["entities"].extend(
        [
            {
                "id": "raider",
                "kind": "scout",
                "owner": "player",
                "position": [150.5, 130.5] if near else [90.5, 140.5],
            },
            {"id": "ally", "kind": "heavy_tank", "owner": "friend", "position": [150.5, 132.5]},
        ]
    )
    data["match_slots"].append({"owner": "friend", "controller": "ai", "team": 2})
    simulation = Simulation(load_map_data(data))
    if not complete:
        simulation.entities["raider"].construction_progress = 1.0
    world = opponent_ai._DecisionWorld(simulation)
    decision = opponent_ai._Decision(
        simulation, "ai", simulation.opponents["ai"], world, Point(154, 120), Point(154, 120)
    )
    alarm = opponent_ai._base_threatened(decision)
    assert alarm == (near and complete)
    assert decision.simulation._opponent_candidate_count == 0
    assert decision.simulation._opponent_forecast_count == 0
    assert alarm == (opponent_ai._base_threat(decision) is not None)


@pytest.mark.parametrize("battle", [False, True], ids=["peaceful", "combat"])
def test_surplus_infills_the_base_and_funds_new_factory_output(
    battle: bool, record_property: Callable[[str, object], None]
) -> None:
    simulation = developed_base(battle=battle)
    opening = set(simulation.entities)
    combat_turns = 0
    peak_builders_working = 0
    for _ in range(90):
        simulation.advance(10)
        assert simulation._opponent_command_count <= opponent_ai.MAX_ORDERS
        combat_turns += any(
            squad.phase in {SquadPhase.ATTACKING, SquadPhase.DEFENDING}
            for squad in simulation.opponents["ai"].squads
        )
        peak_builders_working = max(
            peak_builders_working,
            sum(
                isinstance(job.parameters, ConstructionParameters)
                for job in simulation.live_automations
            ),
        )
    additions = [
        entity
        for entity in simulation.entities.values()
        if entity.owner_id == "ai"
        and entity.entity_id not in opening
        and not entity.is_movable
        and entity.is_complete
    ]
    nearby = [entity for entity in additions if entity.position.distance_to(Point(148, 114)) <= 32]
    record_property("nearby_additions", len(nearby))
    record_property("total_additions", len(additions))
    record_property("cash", simulation.resources["ai"])
    record_property("combat_turns", combat_turns)
    record_property("parallel_construction", peak_builders_working)
    assert len(nearby) >= 10
    assert {EntityKind.FACTORY, EntityKind.TURRET, EntityKind.MATTER_SYNTHESIZER}.issubset(
        {entity.kind for entity in additions}
    )
    assert any(entity.kind is EntityKind.REPAIR_HUB for entity in additions)
    assert peak_builders_working >= 4
    assert simulation.resources["ai"] < 20000
    assert any(
        isinstance(job.parameters, ProductionParameters)
        and job.parameters.factory_id not in opening
        and job.parameters.produced_count > 0
        for job in simulation.automations.values()
    )
    assert all(
        simulation.game_map.terrain_at_cell(cell) not in {Terrain.ROAD, Terrain.BRIDGE}
        for entity in additions
        for cell in footprint_cells(entity.kind, entity.position)
    )
    # Every new factory retains a static route out of the growing city, not only
    # one nominal spawn cell. Existing roads and two-cell block streets stay open.
    blocked = simulation._building_cells()
    exits = tuple(Point(float(x) + 0.5, 134.5) for x in range(66, 192))
    for entity in additions:
        cells = footprint_cells(entity.kind, entity.position)
        if entity.kind is not EntityKind.RESOURCE_GENERATOR:
            assert all(
                x % opponent_ai.BASE_BLOCK_SIZE >= opponent_ai.BASE_STREET_WIDTH
                and y % opponent_ai.BASE_BLOCK_SIZE >= opponent_ai.BASE_STREET_WIDTH
                for x, y in cells
            )
        if entity.kind is EntityKind.FACTORY:
            width, height = entity.kind.profile.footprint
            approaches = (
                Point(float(x) + 0.5, float(y) + 0.5)
                for x in range(int(entity.position.x) - 1, int(entity.position.x) + width + 1)
                for y in range(int(entity.position.y) - 1, int(entity.position.y) + height + 1)
                if (x, y) not in cells and simulation.game_map.is_cell_passable((x, y))
            )
            assert any(
                simulation._routes.can_reach_any(point, exits, blocked) for point in approaches
            )
    if battle:
        assert combat_turns >= 10
        attacks = simulation.events.query(event_types=frozenset({EventType.COMBAT_ATTACK}))
        destroyed = simulation.events.query(event_types=frozenset({EventType.ENTITY_DESTROYED}))
        record_property("combat_attacks", len(attacks))
        record_property("combat_losses", len(destroyed))
        assert len(attacks) >= 20
        assert len(destroyed) >= 5


def test_base_rescue_and_occupied_blueprint_do_not_starve_funded_macro() -> None:
    simulation = developed_base(battle=True)
    simulation.entities["worker_0"].position = Point(123.5, 88.5)
    simulation.occupancy.move("worker_0", simulation.entities["worker_0"].occupied_cells)
    assert simulation.execute(
        CreateConstructionCommand("worker_0", EntityKind.TURRET, Point(124, 84), owner_id="ai")
    ).accepted
    simulation.advance()
    # Check while traffic still occupies the smaller, single-cell blueprint.
    assert any(job.reason_code == "SITE_OCCUPIED" for job in simulation.live_automations)
    simulation.advance(19)
    assert any(squad.phase is SquadPhase.DEFENDING for squad in simulation.opponents["ai"].squads)
    assert any(
        isinstance(job.parameters, ProductionParameters) for job in simulation.live_automations
    )
    assert (
        sum(
            isinstance(job.parameters, ConstructionParameters)
            for job in simulation.live_automations
        )
        >= 2
    )
    assert simulation._opponent_command_count <= opponent_ai.MAX_ORDERS


def test_large_match_spaces_out_extra_macro_without_skipping_tactical_turns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    simulation = developed_base()
    monkeypatch.setattr(opponent_ai, "_LARGE_MATCH_ENTITY_COUNT", len(simulation.entities))
    # Give the first AI an odd tactical turn to distinguish it from extra macro.
    monkeypatch.setattr(opponent_ai, "DECISION_TICKS", 3)
    macro_turns = []
    tactical_turns = []
    monkeypatch.setattr(
        opponent_ai,
        "_plan_growth",
        lambda decision, **_: macro_turns.append(decision.simulation.tick),
    )
    monkeypatch.setattr(
        opponent_ai,
        "_drive_army",
        lambda decision, *_: tactical_turns.append(decision.simulation.tick),
    )
    for tick in (1, 2, 3):
        simulation.tick = tick
        opponent_ai.drive_opponents(simulation)
    assert macro_turns == [2]
    assert tactical_turns == [3]


def test_ai_clears_one_blocked_factory_exit_and_resumes_production(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base = developed_base()
    data = base.game_map.to_dict()
    cells = factory_exit_cells(base.entities["factory_0"])
    other_exit = factory_exit_cells(base.entities["factory_1"])[0]
    data["entities"].extend(
        {"id": f"blocker_{i}", "kind": "scout", "position": [x + 0.5, y + 0.5], "owner": "ai"}
        for i, (x, y) in enumerate((*cells, other_exit))
    )
    simulation = Simulation(load_map_data(data))
    simulation.resources["ai"] = 1000
    # Exercise one clearance decision independently of routine recruitment and growth.
    monkeypatch.setattr(opponent_ai, "drive_opponents", lambda _: None)
    result = simulation.execute(
        CreateProductionCommand("factory_0", EntityKind.SCOUT, 1, owner_id="ai")
    )
    assert result.accepted and result.automation_id is not None
    job = simulation.automations[result.automation_id]
    assert isinstance(job.parameters, ProductionParameters)
    simulation.advance(job.parameters.build_ticks)
    assert job.reason_code == "SPAWN_BLOCKED"

    home = Point(154, 120)
    decision = opponent_ai._Decision(
        simulation,
        "ai",
        simulation.opponents["ai"],
        opponent_ai._DecisionWorld(simulation),
        home,
        home,
    )
    opponent_ai._clear_production_exits(decision)
    shifted = [unit for unit in simulation.entities.values() if unit.move_target is not None]
    assert len(shifted) == 1
    assert shifted[0].entity_id != f"blocker_{len(cells)}"
    assert shifted[0].move_target is not None
    assert shifted[0].position.distance_to(shifted[0].move_target) < 8
    simulation.advance(20)
    assert job.status is AutomationStatus.COMPLETED


@pytest.mark.parametrize(
    "production_ticks,expected", [(5, EntityKind.RESOURCE_GENERATOR), (160, EntityKind.FACTORY)]
)
def test_surplus_capacity_demand_adapts_to_configured_production_times(
    monkeypatch: pytest.MonkeyPatch, production_ticks: int, expected: EntityKind
) -> None:
    monkeypatch.setitem(
        catalog._ENTITY_PROFILES,
        EntityKind.LIGHT_TANK,
        replace(EntityKind.LIGHT_TANK.profile, production_ticks=production_ticks),
    )
    data = developed_base().game_map.to_dict()
    data["entities"].extend(
        {"id": f"gun_{i}", "kind": "turret", "position": [x, y], "owner": "ai"}
        for i, (x, y) in enumerate(
            ((128, 100), (148, 96), (168, 100), (128, 118), (152, 116), (172, 120))
        )
    )
    data["entities"].append(
        {"id": "repair", "kind": "repair_hub", "position": [112, 138], "owner": "ai"}
    )
    simulation = Simulation(load_map_data(data))
    for entity in simulation.entities.values():
        if entity.owner_id == "ai" and entity.kind.upgrades:
            entity.upgrade.tier = 3
    economy.rebuild_income(simulation)
    simulation.resources["ai"] = 30000
    simulation.advance(20)
    plans = [
        job.parameters.building_kind
        for job in simulation.automations.values()
        if isinstance(job.parameters, ConstructionParameters)
    ]
    assert plans and plans[0] is expected


@pytest.mark.parametrize("multiplier", [1, 5])
def test_rich_ai_develops_all_three_default_river_bases(
    multiplier: int,
    record_property: Callable[[str, object], None],
) -> None:
    simulation = Simulation(create_skirmish_map((("player", 1), ("ai", 2), ("ai", 3), ("ai", 4))))
    assert simulation.execute(SetAIIncomeMultiplierCommand(multiplier)).accepted
    owners = ("ai_b", "ai_c", "ai_d")
    for owner in owners:
        simulation.resources[owner] = 30000
    simulation.advance(600)
    for owner in owners:
        own = [entity for entity in simulation.entities.values() if entity.owner_id == owner]
        buildings = [entity for entity in own if not entity.is_movable and entity.is_complete]
        record_property(f"{owner}_buildings", len(buildings))
        record_property(f"{owner}_cash", simulation.resources[owner])
        assert len(buildings) >= 10
        assert sum(entity.kind is EntityKind.FACTORY for entity in buildings) >= 3
        assert sum(entity.profile.can_build for entity in own) >= 6
        assert any(entity.kind is EntityKind.TURRET for entity in buildings)
        assert simulation.resources[owner] < 20000
        if multiplier == 5:
            assert sum(entity.kind is EntityKind.RESOURCE_GENERATOR for entity in buildings) >= 2


def test_fixed_resource_on_a_wide_bridge_remains_eligible_for_expansion() -> None:
    data = developed_base().game_map.to_dict()
    data["terrain"] = {
        "default": "grass",
        "rectangles": [[164, 128, 12, 20, "water"], [164, 132, 12, 12, "bridge"]],
    }
    data["resource_sites"] = [[168, 120], [170, 134]]
    simulation = Simulation(load_map_data(data))
    simulation.resources["ai"] = 30000
    simulation.advance(600)
    assert any(
        entity.owner_id == "ai"
        and entity.kind is EntityKind.RESOURCE_GENERATOR
        and entity.position == Point(170, 134)
        for entity in simulation.entities.values()
    )
