"""Factory queues, costs, loops, and linked defense through commands and UI."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pygame
import pytest
from tests.integration.scenarios import (
    builder_factory_simulation,
    economy_combat_simulation,
    interaction_simulation,
    runtime_map,
)
from tests.maps import placement, scenario_map

from airts.adapters.persistence import load_simulation, save_simulation
from airts.adapters.replay import capture_replay, run_replay
from airts.contracts.automations import (
    AutomationKind,
    AutomationStatus,
    DefendParameters,
    ProductionParameters,
    patrol_parameters,
)
from airts.contracts.commands import (
    CancelAutomationCommand,
    CreateProductionBatchCommand,
    CreateProductionCommand,
    CreateSpatialReferenceCommand,
    ModifyAutomationCommand,
    MoveCommand,
    PauseAutomationCommand,
    ReduceProductionCommand,
    RemoveEntityCommand,
    ResumeAutomationCommand,
    StopCommand,
)
from airts.contracts.events import EventType
from airts.contracts.spatial import Point, PolylineTarget, rectangle_region
from airts.navigation.collision.geometry import collision_radius
from airts.presentation.app import AirtsApp
from airts.presentation.ui import automations, selection
from airts.simulation import Simulation
from airts.systems.spawning import find_spawn_point, spawn_cell_blockers
from airts.world.map import load_map_data
from airts.world.units.catalog import EntityKind


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        pytest.param({"minimum_units": 2}, "MINIMUM_UNITS_NOT_EDITABLE", id="wrong-template"),
        pytest.param({"target_count": 0}, "TARGET_COUNT_BELOW_PRODUCED", id="invalid-count"),
    ],
)
def test_rejected_production_retarget_preserves_linked_work(
    changes: dict[str, int], reason: str
) -> None:
    simulation = Simulation(runtime_map())
    created = simulation.execute(
        CreateProductionCommand(
            "factory",
            EntityKind.SCOUT,
            1,
            continuous=True,
            defend_target=rectangle_region(Point(14, 2), Point(18, 6)),
        )
    )
    simulation.advance(EntityKind.SCOUT.profile.production_ticks)
    before = simulation.snapshot()

    result = simulation.execute(
        ModifyAutomationCommand(
            created.automation_id or "",
            title="Rejected",
            priority=10,
            target=rectangle_region(Point(18, 2), Point(22, 6)),
            **changes,
        )
    )

    assert not result.accepted
    assert result.reason == reason
    assert simulation.snapshot() == before
    assert not simulation.events.query(event_types=frozenset({EventType.AUTOMATION_MODIFIED}))


def _production_ids(simulation: Simulation, automation_id: str) -> list[str]:
    parameters = simulation.automations[automation_id].parameters
    assert isinstance(parameters, ProductionParameters)
    return parameters.produced_entity_ids


def test_finite_production_completes_with_deterministic_ids_and_releases_factory() -> None:
    simulation = Simulation(runtime_map())
    created = simulation.execute(
        CreateProductionCommand("factory", EntityKind.SCOUT, 2, Point(14.5, 5.5))
    )
    automation_id = created.automation_id or ""

    simulation.advance(EntityKind.SCOUT.profile.production_ticks * 2)

    automation = simulation.automations[automation_id]
    assert automation.status is AutomationStatus.COMPLETED
    assert isinstance(automation.parameters, ProductionParameters)
    assert automation.parameters.produced_entity_ids == ["scout_001", "scout_002"]
    assert all(entity_id in simulation.entities for entity_id in ("scout_001", "scout_002"))
    assert "factory" not in simulation.assignments


def test_factory_first_patroller_joins_the_nearest_rectangle_corner() -> None:
    simulation = Simulation(runtime_map())
    target = rectangle_region(Point(8, 2), Point(20, 6))
    created = simulation.execute(
        CreateProductionCommand("factory", EntityKind.SCOUT, 1, patrol_target=target)
    )
    assert created.accepted, created.reason
    simulation.advance(EntityKind.SCOUT.profile.production_ticks)

    patrol = simulation.automations[simulation.assignments["scout_001"]]
    parameters = patrol_parameters(patrol)
    assert parameters.waypoints == target.points
    assert parameters.waypoint_indices["scout_001"] == 3


def test_continuous_factory_production_assigns_units_to_compact_area_defense() -> None:
    simulation = Simulation(runtime_map())
    simulation.resources["player"] = 10_000
    defend_target = rectangle_region(Point(14, 2), Point(22, 7))
    created = simulation.execute(
        CreateProductionCommand(
            "factory",
            EntityKind.LIGHT_TANK,
            1,
            continuous=True,
            defend_target=defend_target,
        )
    )

    simulation.advance(EntityKind.LIGHT_TANK.profile.production_ticks * 3 + 1)

    production = simulation.automations[created.automation_id or ""]
    assert isinstance(production.parameters, ProductionParameters)
    parameters = production.parameters
    assert production.status is AutomationStatus.ACTIVE
    assert parameters.continuous
    assert parameters.produced_count == 3
    defend = simulation.automations[parameters.defend_automation_id or ""]
    assert defend.kind is AutomationKind.DEFEND
    assert isinstance(defend.parameters, DefendParameters)
    assert defend.parameters.gathering_point
    assert len(defend.parameters.deployment_slots) == 3
    assert len(set(defend.parameters.stations.values())) == 3
    assert defend.entity_ids == parameters.produced_entity_ids
    assert all(
        simulation.assignments[entity_id] == defend.automation_id
        for entity_id in parameters.produced_entity_ids
    )
    assert simulation.navigation_field_build_count <= len(defend.parameters.deployment_slots)

    simulation.advance(EntityKind.LIGHT_TANK.profile.production_ticks * 2)
    assert parameters.produced_count == 5
    assert production.status is AutomationStatus.ACTIVE

    for index, entity_id in enumerate(parameters.produced_entity_ids):
        entity = simulation.entities[entity_id]
        simulation.occupancy.move(entity_id, frozenset({(index, 14)}))
        entity.position = Point(index + 0.5, 14.5)
        entity.path.clear()
        entity.move_target = None
    field_builds = simulation.navigation_field_build_count

    simulation.advance()

    dispatched = [
        entity_id
        for entity_id in parameters.produced_entity_ids
        if simulation.entities[entity_id].path
    ]
    assert len(dispatched) == min(
        len(parameters.produced_entity_ids), Simulation.GATHERING_PATH_BUDGET
    )
    assert (
        simulation.navigation_field_build_count - field_builds <= Simulation.GATHERING_PATH_BUDGET
    )


def test_factory_keeps_only_latest_continuous_production_request() -> None:
    simulation = Simulation(runtime_map())
    simulation.resources["player"] = 10_000
    first_target = rectangle_region(Point(14, 2), Point(18, 6))
    second_target = rectangle_region(Point(18, 2), Point(22, 6))
    first = simulation.execute(
        CreateProductionCommand(
            "factory",
            EntityKind.SCOUT,
            1,
            continuous=True,
            defend_target=first_target,
        )
    )
    simulation.advance(EntityKind.SCOUT.profile.production_ticks)
    first_automation = simulation.automations[first.automation_id or ""]
    assert isinstance(first_automation.parameters, ProductionParameters)
    first_defend = simulation.automations[first_automation.parameters.defend_automation_id or ""]

    second = simulation.execute(
        CreateProductionCommand(
            "factory",
            EntityKind.LIGHT_TANK,
            1,
            continuous=True,
            defend_target=second_target,
        )
    )

    second_id = second.automation_id or ""
    assert first_automation.status is AutomationStatus.CANCELED
    assert first_automation.reason_code == "SUPERSEDED_BY_LATEST_CONTINUOUS_PRODUCTION"
    assert first_defend.status is AutomationStatus.ACTIVE
    assert first_defend.entity_ids == ["scout_001"]
    assert [item.automation_id for item in simulation.production_queue("factory")] == [second_id]
    assert simulation.assignments["factory"] == second_id

    simulation.advance(EntityKind.LIGHT_TANK.profile.production_ticks)
    second_parameters = simulation.automations[second_id].parameters
    assert isinstance(second_parameters, ProductionParameters)
    second_defend = simulation.automations[second_parameters.defend_automation_id or ""]
    assert isinstance(second_defend.parameters, DefendParameters)
    assert second_defend.parameters.target == second_target
    assert second_defend.parameters.gathering_point
    assert second_defend.entity_ids == ["light_tank_002"]


def test_replacing_continuous_production_preserves_older_finite_jobs() -> None:
    simulation = Simulation(runtime_map())
    finite = simulation.execute(CreateProductionCommand("factory", EntityKind.SCOUT, 2))
    older = simulation.execute(
        CreateProductionCommand("factory", EntityKind.LIGHT_TANK, 1, continuous=True)
    )
    latest = simulation.execute(
        CreateProductionCommand("factory", EntityKind.HEAVY_TANK, 1, continuous=True)
    )

    assert simulation.automations[older.automation_id or ""].status is AutomationStatus.CANCELED
    assert [item.automation_id for item in simulation.production_queue("factory")] == [
        finite.automation_id,
        latest.automation_id,
    ]
    assert simulation.assignments["factory"] == finite.automation_id
    assert simulation.automations[latest.automation_id or ""].reason_code == "FACTORY_QUEUED"


def test_same_tick_live_job_order_survives_id_width_change_and_retirement(tmp_path: Path) -> None:
    world = Simulation(runtime_map())
    world._next_automation_number = 999
    first = world.execute(CreateProductionCommand("factory", EntityKind.SCOUT, 2))
    second = world.execute(CreateProductionCommand("factory", EntityKind.LIGHT_TANK, 1))
    assert first.accepted and second.accepted and first.automation_id
    save = tmp_path / "queue.json"
    save_simulation(world, save)
    loaded = load_simulation(save)
    assert world.live_automations == loaded.live_automations
    assert world.production_queue("factory") == loaded.production_queue("factory")
    assert world.execute(CancelAutomationCommand(first.automation_id)).accepted
    assert [job.automation_id for job in world.production_queue("factory")] == [
        second.automation_id
    ]
    assert [job.automation_id for job in world.live_automations] == [second.automation_id]


def test_exit_batch_sees_live_occupancy_and_keeps_blocker_order() -> None:
    simulation = Simulation(
        scenario_map(
            "blocked-exits",
            "Blocked exits",
            (16, 16),
            [
                placement("factory", "factory", 4, 4),
                placement("z", "heavy_tank", 4.5, 2.99),
                placement("a", "scout", 4.5, 3.5),
            ],
        )
    )
    factory = simulation.entities["factory"]
    kind = EntityKind.HEAVY_TANK
    assert spawn_cell_blockers(simulation, (4, 4), kind) is None
    assert spawn_cell_blockers(simulation, (-1, 3), kind) is None
    blockers = spawn_cell_blockers(simulation, (4, 3), kind)
    assert blockers is not None and [e.entity_id for e in blockers] == ["a", "z"]
    assert find_spawn_point(simulation, factory, kind) == Point(5.5, 3.5)
    for key in ("a", "z"):
        assert simulation.execute(RemoveEntityCommand(key)).accepted
    assert find_spawn_point(simulation, factory, kind) == Point(4.5, 3.5)


def test_blocked_exit_rechecks_kind_and_subcell_movement_without_polling_geometry() -> None:
    world = Simulation(
        scenario_map(
            "exit_changes",
            "Exit changes",
            (12, 14),
            [placement("factory", "factory", 7, 8), placement("tank", "heavy_tank", 7.5, 6.7)],
            terrain={
                "default": "water",
                "rectangles": [[7, 8, 4, 4, "grass"], [7, 6, 1, 2, "grass"]],
            },
        )
    )
    source = world.entities["factory"]
    kind = EntityKind.HEAVY_TANK
    assert find_spawn_point(world, source, kind) is None
    checks = world.collision_pair_check_count
    assert checks > 0
    assert find_spawn_point(world, source, kind) is None
    assert world.collision_pair_check_count == checks
    assert find_spawn_point(world, source, EntityKind.SCOUT) == Point(7.5, 7.5)
    assert find_spawn_point(world, source, kind) is None
    world.entities["tank"].position = Point(7.5, 6.5)
    assert find_spawn_point(world, source, kind) == Point(7.5, 7.5)
    world.entities["tank"].position = Point(7.5, 6.7)
    assert find_spawn_point(world, source, kind) is None
    assert world.execute(RemoveEntityCommand("tank")).accepted
    assert find_spawn_point(world, source, kind) == Point(7.5, 7.5)


def test_production_waits_when_no_spawn_cell_is_available() -> None:
    game_map = scenario_map(
        "blocked_factory",
        "Blocked Factory",
        (6, 6),
        [placement("factory", "factory", 1, 1)],
        terrain={"default": "water", "rectangles": [[1, 1, 4, 4, "grass"]]},
    )
    simulation = Simulation(game_map)
    created = simulation.execute(CreateProductionCommand("factory", EntityKind.SCOUT, 1))

    simulation.advance(EntityKind.SCOUT.profile.production_ticks)

    automation = simulation.automations[created.automation_id or ""]
    assert automation.status is AutomationStatus.WAITING
    assert automation.reason_code == "SPAWN_BLOCKED"


@pytest.mark.parametrize("kind", [EntityKind.SCOUT, EntityKind.HEAVY_TANK])
def test_production_preserves_disc_clearance_across_empty_neighbor_cells(kind: EntityKind) -> None:
    simulation = Simulation(
        scenario_map(
            "adjacent_factory_disc",
            "Adjacent factory disc",
            (20, 16),
            [
                placement("factory", "factory", 7, 8),
                placement("blocker", "heavy_tank", 7.5, 6.99),
            ],
        )
    )
    result = simulation.execute(CreateProductionCommand("factory", kind, 1))
    assert result.accepted
    for _ in range(kind.profile.production_ticks):
        simulation.advance()
        units = [entity for entity in simulation.entities.values() if entity.is_movable]
        for index, first in enumerate(units):
            for second in units[index + 1 :]:
                assert first.position.distance_to(second.position) >= (
                    collision_radius(first.kind) + collision_radius(second.kind) - 1e-8
                )
    assert len(units) == 2
    assert simulation.automations[result.automation_id or ""].status is AutomationStatus.COMPLETED


@pytest.mark.parametrize("completed_overrun", [0, 2])
def test_production_waits_for_actual_disc_capacity_then_resumes_without_new_overlap(
    tmp_path: Path, completed_overrun: int
) -> None:
    simulation = Simulation(
        scenario_map(
            "disc_blocked_factory",
            "Disc blocked factory",
            (12, 14),
            [
                placement("factory", "factory", 7, 8),
                placement("blocker", "heavy_tank", 7.5, 6.99),
            ],
            terrain={
                "default": "water",
                "rectangles": [[7, 8, 4, 4, "grass"], [7, 6, 1, 2, "grass"]],
            },
        )
    )
    result = simulation.execute(CreateProductionCommand("factory", EntityKind.HEAVY_TANK, 1))
    simulation.advance(EntityKind.HEAVY_TANK.profile.production_ticks)
    automation = simulation.automations[result.automation_id or ""]
    assert automation.status is AutomationStatus.WAITING
    assert automation.reason_code == "SPAWN_BLOCKED"
    assert len(simulation.entities) == 2
    parameters = automation.parameters
    assert isinstance(parameters, ProductionParameters)
    parameters.progress_ticks += completed_overrun
    completed_progress = parameters.progress_ticks
    balance = simulation.resources.copy()
    for _ in range(3):
        assert simulation.execute(PauseAutomationCommand(automation.automation_id)).accepted
        assert simulation.execute(ResumeAutomationCommand(automation.automation_id)).accepted
        simulation.advance()
        assert parameters.progress_ticks == completed_progress
    path = tmp_path / "blocked-exit.json"
    save_simulation(simulation, path)
    restored = load_simulation(path)
    assert restored.export_state() == simulation.export_state()
    simulation = restored
    automation = simulation.automations[automation.automation_id]
    assert simulation.execute(MoveCommand(("blocker",), Point(7.5, 6.5))).accepted
    for _ in range(10):
        simulation.advance()
        units = [entity for entity in simulation.entities.values() if entity.is_movable]
        if len(units) == 2:
            assert units[0].position.distance_to(units[1].position) >= 0.9 - 1e-8
    assert automation.status is AutomationStatus.COMPLETED
    assert len(simulation.entities) == 3
    assert simulation.resources == balance


def test_production_uses_legal_space_within_an_occupied_mobile_cell() -> None:
    simulation = Simulation(
        scenario_map(
            "shared_factory_exit_cell",
            "Shared factory exit cell",
            (20, 16),
            [
                placement("factory", "factory", 7, 8),
                placement("blocker", "scout", 7.01, 7.01),
            ],
        )
    )
    result = simulation.execute(CreateProductionCommand("factory", EntityKind.SCOUT, 1))
    simulation.advance(EntityKind.SCOUT.profile.production_ticks)
    produced = simulation.entities["scout_001"]
    blocker = simulation.entities["blocker"]
    assert produced.position == Point(7.5, 7.5)
    assert produced.position.distance_to(blocker.position) >= 0.6 - 1e-8
    assert produced.occupied_cells == blocker.occupied_cells
    assert simulation.automations[result.automation_id or ""].status is AutomationStatus.COMPLETED


def test_manual_factory_override_pauses_and_resume_reclaims_factory() -> None:
    simulation = Simulation(runtime_map())
    created = simulation.execute(CreateProductionCommand("factory", EntityKind.SCOUT, 1))
    automation_id = created.automation_id or ""

    simulation.execute(StopCommand(("factory",)))

    assert simulation.automations[automation_id].status is AutomationStatus.PAUSED
    assert "factory" not in simulation.assignments

    resumed = simulation.execute(ResumeAutomationCommand(automation_id))
    assert resumed.accepted
    assert simulation.assignments["factory"] == automation_id
    assert simulation.automations[automation_id].status is AutomationStatus.ACTIVE


def test_factory_production_requests_run_fifo_and_paused_jobs_resume_without_conflict() -> None:
    simulation = Simulation(runtime_map())
    first = simulation.execute(CreateProductionCommand("factory", EntityKind.SCOUT, 1))
    second = simulation.execute(CreateProductionCommand("factory", EntityKind.SCOUT, 1))
    third = simulation.execute(CreateProductionCommand("factory", EntityKind.SCOUT, 1))
    first_id = first.automation_id or ""
    second_id = second.automation_id or ""
    third_id = third.automation_id or ""

    assert first.accepted and second.accepted and third.accepted
    assert simulation.automations[first_id].status is AutomationStatus.ACTIVE
    assert simulation.automations[second_id].reason_code == "FACTORY_QUEUED"
    assert simulation.automations[third_id].reason_code == "FACTORY_QUEUED"
    assert [item.automation_id for item in simulation.production_queue("factory")] == [
        first_id,
        second_id,
        third_id,
    ]
    assert simulation.execute(PauseAutomationCommand(second_id)).accepted
    resumed_queued = simulation.execute(ResumeAutomationCommand(second_id))
    assert resumed_queued.accepted
    assert simulation.automations[second_id].status is AutomationStatus.WAITING
    assert simulation.automations[second_id].reason_code == "FACTORY_QUEUED"

    assert simulation.execute(PauseAutomationCommand(first_id)).accepted
    resumed_active = simulation.execute(ResumeAutomationCommand(first_id))
    assert resumed_active.accepted
    assert simulation.assignments["factory"] == first_id

    simulation.advance(EntityKind.SCOUT.profile.production_ticks * 3)

    assert [simulation.automations[item].status for item in (first_id, second_id, third_id)] == [
        AutomationStatus.COMPLETED
    ] * 3
    assert [_production_ids(simulation, item) for item in (first_id, second_id, third_id)] == [
        ["scout_001"],
        ["scout_002"],
        ["scout_003"],
    ]
    active_ticks = [
        next(
            transition.tick
            for transition in simulation.automations[item].transition_history
            if transition.reason_code == reason
        )
        for item, reason in (
            (first_id, "VALIDATION_SUCCEEDED"),
            (second_id, "FACTORY_QUEUE_STARTED"),
            (third_id, "FACTORY_QUEUE_STARTED"),
        )
    ]
    assert active_ticks == [
        0,
        EntityKind.SCOUT.profile.production_ticks,
        EntityKind.SCOUT.profile.production_ticks * 2,
    ]


def test_canceling_factory_job_starts_next_without_disturbing_the_active_job() -> None:
    simulation = Simulation(runtime_map())
    first = simulation.execute(CreateProductionCommand("factory", EntityKind.SCOUT, 1))
    second = simulation.execute(CreateProductionCommand("factory", EntityKind.LIGHT_TANK, 1))
    third = simulation.execute(CreateProductionCommand("factory", EntityKind.HEAVY_TANK, 1))

    assert simulation.execute(CancelAutomationCommand(third.automation_id or "")).accepted
    assert simulation.assignments["factory"] == first.automation_id
    assert [item.automation_id for item in simulation.production_queue("factory")] == [
        first.automation_id,
        second.automation_id,
    ]

    assert simulation.execute(CancelAutomationCommand(first.automation_id or "")).accepted
    assert simulation.assignments["factory"] == second.automation_id
    assert simulation.automations[second.automation_id or ""].status is AutomationStatus.ACTIVE
    assert simulation.automations[second.automation_id or ""].reason_code == "FACTORY_QUEUE_STARTED"


def test_removing_production_source_fails_automation() -> None:
    simulation = Simulation(runtime_map())
    created = simulation.execute(CreateProductionCommand("factory", EntityKind.SCOUT, 2))

    simulation.remove_entity("factory", "DESTROYED")

    automation = simulation.automations[created.automation_id or ""]
    assert automation.status is AutomationStatus.FAILED
    assert automation.reason_code == "SOURCE_ENTITY_REMOVED"


def test_production_charges_cost_and_waits_for_resources() -> None:
    simulation = economy_combat_simulation()
    created = simulation.execute(CreateProductionCommand("factory", EntityKind.LIGHT_TANK, 1))
    simulation.advance()
    assert simulation.resources["player"] == 400
    assert any(
        event.event_type is EventType.RESOURCE_CHANGED
        and event.details["reason"] == "PRODUCTION_COST"
        for event in simulation.events.events
    )
    simulation.advance(EntityKind.LIGHT_TANK.profile.production_ticks - 2)
    assert not simulation.automations[created.automation_id or ""].parameters.to_dict()[
        "produced_entity_ids"
    ]
    simulation.advance()
    assert simulation.automations[created.automation_id or ""].parameters.to_dict()[
        "produced_entity_ids"
    ] == ["light_tank_001"]

    poor = economy_combat_simulation()
    poor.resources["player"] = 50
    result = poor.execute(CreateProductionCommand("factory", EntityKind.HEAVY_TANK, 1))
    poor.advance()
    assert poor.automations[result.automation_id or ""].status is AutomationStatus.WAITING
    assert poor.resources["player"] == 50


@pytest.mark.parametrize(
    ("kind", "seconds"),
    [
        (EntityKind.SCOUT, 2),
        (EntityKind.BUILDER, 2.5),
        (EntityKind.LIGHT_TANK, 4),
        (EntityKind.HEAVY_TANK, 6.5),
        (EntityKind.ARTILLERY, 8.5),
        (EntityKind.LIGHT_ARTILLERY, 5.5),
        (EntityKind.TANK_DESTROYER, 6),
    ],
)
def test_factory_can_produce_every_mobile_unit_kind_through_shared_logic(
    kind: EntityKind,
    seconds: float,
) -> None:
    simulation = builder_factory_simulation()
    before = simulation.resources["player"]
    result = simulation.execute(CreateProductionCommand("factory", kind, 1))
    assert result.accepted
    assert kind.profile.production_ticks * Simulation.TICK_SECONDS == seconds
    production = simulation.automations[result.automation_id or ""]
    parameters = production.parameters
    assert isinstance(parameters, ProductionParameters)
    simulation.advance(kind.profile.production_ticks - 1)
    assert production.status is AutomationStatus.ACTIVE
    assert parameters.produced_count == 0
    assert parameters.progress_ticks == kind.profile.production_ticks - 1
    simulation.advance()
    assert production.status is AutomationStatus.COMPLETED
    assert simulation.entities[parameters.produced_entity_ids[0]].kind is kind
    assert simulation.resources["player"] == before - kind.profile.production_cost


@pytest.mark.parametrize(
    ("producer_kind", "unit_kind", "source_label"),
    [
        (EntityKind.FACTORY, EntityKind.HEAVY_TANK, "factories"),
        (EntityKind.COMMAND_CENTER, EntityKind.BUILDER, "command centers"),
    ],
)
def test_loop_button_toggles_same_type_selection_without_replacing_canceled_jobs(
    producer_kind: EntityKind, unit_kind: EntityKind, source_label: str
) -> None:
    data = builder_factory_simulation().game_map.to_dict()
    entities = data["entities"]
    assert isinstance(entities, list)
    for entity in entities:
        if entity["id"] in {"factory", "factory_2"}:
            entity["kind"] = producer_kind.value
    app = AirtsApp(Simulation(load_map_data(data)))
    app.selected_entities = {"factory", "factory_2"}
    app._selection_changed()
    button = pygame.Rect(10, 10, 80, 30)
    app._command_buttons = [(button, f"loop:{unit_kind.value}")]

    app._handle_command_click(button.center)

    loops = [app.simulation.continuous_production(item) for item in ("factory", "factory_2")]
    assert all(loop is not None for loop in loops)
    assert all(
        isinstance(loop.parameters, ProductionParameters) and loop.parameters.unit_kind is unit_kind
        for loop in loops
        if loop is not None
    )
    assert f"2 {source_label}" in app.notice
    app.simulation.advance(10)
    balance = app.simulation.resources["player"]
    entities = frozenset(app.simulation.entities)

    app._handle_command_click(button.center)

    assert all(
        app.simulation.continuous_production(item) is None for item in ("factory", "factory_2")
    )
    assert all(loop is not None and loop.status is AutomationStatus.CANCELED for loop in loops)
    assert len(app.simulation.automations) == 2
    assert f"canceled for 2 {source_label}" in app.notice
    assert app.automation_panel.selected_id is None
    assert app.simulation.resources["player"] == balance  # Canceling paid work does not refund it.
    app.simulation.advance(unit_kind.profile.production_ticks)
    assert frozenset(app.simulation.entities) == entities

    app._handle_command_click(button.center)
    assert all(
        app.simulation.continuous_production(item) is not None for item in ("factory", "factory_2")
    )
    assert len(app.simulation.automations) == 4


@pytest.mark.parametrize("state", ["paused", "queued"])
def test_loop_button_cancels_suspended_loops_and_preserves_finite_orders(state: str) -> None:
    app = AirtsApp(builder_factory_simulation())
    app.selected_entities = {"factory", "factory_2"}
    app._selection_changed()
    button = pygame.Rect(10, 10, 80, 30)
    app._command_buttons = [(button, "loop:scout")]
    app._handle_command_click(button.center)
    finite_ids = {}
    for factory in ("factory", "factory_2"):
        loop = app.simulation.continuous_production(factory)
        assert loop is not None
        if state == "paused":
            assert app.simulation.execute(PauseAutomationCommand(loop.automation_id)).accepted
        else:
            result = app.simulation.execute(CreateProductionCommand(factory, EntityKind.BUILDER, 2))
            assert result.accepted
            finite_ids[factory] = result.automation_id
        assert loop.status is (
            AutomationStatus.PAUSED if state == "paused" else AutomationStatus.WAITING
        )
    app._handle_command_click(button.center)
    for factory in ("factory", "factory_2"):
        assert app.simulation.continuous_production(factory) is None
        queue = app.simulation.production_queue(factory)
        if state == "queued":
            assert [job.automation_id for job in queue] == [finite_ids[factory]]
            assert app.simulation.assignments[factory] == finite_ids[factory]
        else:
            assert not queue
            assert factory not in app.simulation.assignments


@pytest.mark.parametrize("other_kind", [None, EntityKind.SCOUT, EntityKind.HEAVY_TANK])
@pytest.mark.parametrize("select_second", [False, True], ids=["unselected", "selected"])
def test_loop_fills_mixed_selection_and_only_cancels_when_all_selected_sources_match(
    other_kind: EntityKind | None, select_second: bool
) -> None:
    app = AirtsApp(builder_factory_simulation())
    assert app.simulation.execute(
        CreateProductionCommand("factory", EntityKind.SCOUT, 1, continuous=True)
    ).accepted
    if other_kind is not None:
        assert app.simulation.execute(
            CreateProductionCommand("factory_2", other_kind, 1, continuous=True)
        ).accepted
    app.selected_entities = {"factory", "factory_2"} if select_second else {"factory"}
    app._selection_changed()
    app.simulation.advance(7)
    first = app.simulation.continuous_production("factory")
    assert first is not None
    first_before = first.to_dict()
    balance = app.simulation.resources["player"]
    pygame.font.init()
    app.ui.font = pygame.font.Font(None, 22)
    app.ui.small_font = pygame.font.Font(None, 18)
    surface = pygame.Surface(app.window_size)

    def draw_loop_button(*, active: bool) -> pygame.Rect:
        app._command_buttons.clear()
        with patch.object(app.ui, "button", wraps=app.ui.button) as buttons:
            selection.draw_selection(app, surface)
        rectangle = next(rect for rect, action in app._command_buttons if action == "loop:scout")
        drawn = next(call for call in buttons.call_args_list if call.args[1] == rectangle)
        assert drawn.kwargs["active"] is active
        return rectangle

    all_matching = not select_second or other_kind is EntityKind.SCOUT
    button = draw_loop_button(active=all_matching)
    previous = app.simulation.continuous_production("factory_2")
    app._handle_command_click(button.center)
    if all_matching:
        assert all(
            app.simulation.continuous_production(key) is None for key in app.selected_entities
        )
    else:
        assert app.simulation.continuous_production("factory") is first
        assert first.to_dict() == first_before  # Keep the already paid unit and its progress.
        second = app.simulation.continuous_production("factory_2")
        assert second is not None and isinstance(second.parameters, ProductionParameters)
        assert second.parameters.unit_kind is EntityKind.SCOUT
        if previous is not None:
            assert previous.status is AutomationStatus.CANCELED
    assert app.simulation.resources["player"] == balance
    if not select_second:
        assert app.simulation.continuous_production("factory_2") is previous
    button = draw_loop_button(active=not all_matching)
    app._handle_command_click(button.center)
    for factory in app.selected_entities:
        loop = app.simulation.continuous_production(factory)
        if all_matching:
            assert loop is not None and isinstance(loop.parameters, ProductionParameters)
            assert loop.parameters.unit_kind is EntityKind.SCOUT
        else:
            assert loop is None
    if not select_second:
        assert app.simulation.continuous_production("factory_2") is previous


def test_filling_mixed_loop_selection_preserves_preempting_finite_production() -> None:
    app = AirtsApp(builder_factory_simulation())
    world = app.simulation
    loop_result = world.execute(
        CreateProductionCommand("factory", EntityKind.SCOUT, 1, continuous=True)
    )
    world.advance(7)
    finite = world.execute(CreateProductionCommand("factory", EntityKind.BUILDER, 2))
    world.advance(3)
    loop = world.automations[loop_result.automation_id or ""]
    loop_before = loop.to_dict()
    finite_before = world.automations[finite.automation_id or ""].to_dict()
    app.selected_entities = {"factory", "factory_2"}
    app._selection_changed()
    button = pygame.Rect(10, 10, 80, 30)
    app._command_buttons = [(button, "loop:scout")]

    app._handle_command_click(button.center)

    assert loop.to_dict() == loop_before
    assert world.automations[finite.automation_id or ""].to_dict() == finite_before
    assert world.assignments["factory"] == finite.automation_id
    second = world.continuous_production("factory_2")
    assert second is not None and isinstance(second.parameters, ProductionParameters)
    assert second.parameters.unit_kind is EntityKind.SCOUT


def test_factory_plus_starts_immediately_and_minus_removes_newest_request() -> None:
    app = AirtsApp(builder_factory_simulation())
    app.selected_entities = {"factory", "factory_2"}
    app._selection_changed()
    button = pygame.Rect(10, 10, 80, 30)
    for action in ("queue:scout", "queue:builder", "queue:scout"):
        app._command_buttons = [(button, action)]
        app._handle_command_click(button.center)
    for factory_id in ("factory", "factory_2"):
        queue = app.simulation.production_queue(factory_id)
        assert [
            job.parameters.unit_kind
            for job in queue
            if isinstance(job.parameters, ProductionParameters)
        ] == [EntityKind.SCOUT, EntityKind.BUILDER, EntityKind.SCOUT]
        assert app.simulation.assignments[factory_id] == queue[0].automation_id
    app._command_buttons = [(button, "reduce:scout")]
    app._handle_command_click(button.center)
    for factory_id in ("factory", "factory_2"):
        assert len(app.simulation.production_queue(factory_id)) == 2
    app.simulation.advance(EntityKind.SCOUT.profile.production_ticks)
    assert sum(entity.kind is EntityKind.SCOUT for entity in app.simulation.entities.values()) == 3
    assert "2 factories" in app.notice


@pytest.mark.parametrize("continuous", [False, True], ids=["finite", "loop"])
def test_command_center_builder_production_saves_and_replays(
    tmp_path: Path, continuous: bool
) -> None:
    simulation = Simulation(
        scenario_map(
            "command_center_production",
            "Command center production",
            (20, 20),
            [placement("center", "command_center", 5, 5)],
        )
    )
    for command in (
        CreateProductionCommand("center", EntityKind.SCOUT, 1),
        CreateProductionBatchCommand(
            "center", ((EntityKind.BUILDER, 1), (EntityKind.HEAVY_TANK, 1))
        ),
    ):
        assert not simulation.execute(command).accepted
        assert not simulation.automations
    result = simulation.execute(
        CreateProductionCommand("center", EntityKind.BUILDER, 2, continuous=continuous)
    )
    assert result.accepted
    simulation.advance(EntityKind.BUILDER.profile.production_ticks)
    save_path = tmp_path / "builder-production.json"
    save_simulation(simulation, save_path)
    restored = load_simulation(save_path)
    replayed = run_replay(capture_replay(simulation))
    assert restored.export_state() == replayed.export_state() == simulation.export_state()
    for instance in (simulation, restored, replayed):
        instance.advance(EntityKind.BUILDER.profile.production_ticks * 2)
    assert restored.export_state() == replayed.export_state() == simulation.export_state()
    parameters = simulation.automations[result.automation_id or ""].parameters
    assert isinstance(parameters, ProductionParameters)
    assert parameters.produced_count == (3 if continuous else 2)
    assert all(
        simulation.entities[key].kind is EntityKind.BUILDER
        for key in parameters.produced_entity_ids
    )


@pytest.mark.parametrize("remove_kind", [EntityKind.SCOUT, EntityKind.BUILDER])
def test_reduce_finite_batch_preserves_progress_save_and_replay(
    tmp_path: Path, remove_kind: EntityKind
) -> None:
    simulation = Simulation(runtime_map())
    result = simulation.execute(
        CreateProductionBatchCommand("factory", ((EntityKind.SCOUT, 2), (EntityKind.BUILDER, 1)))
    )
    assert result.accepted
    simulation.advance(EntityKind.SCOUT.profile.production_ticks + 3)
    parameters = simulation.automations[result.automation_id or ""].parameters
    assert isinstance(parameters, ProductionParameters)
    assert parameters.produced_count == 1
    assert parameters.progress_ticks == 3
    assert simulation.execute(ReduceProductionCommand("factory", remove_kind)).accepted
    assert parameters.target_count == 2
    assert parameters.remaining_count(remove_kind) == 0
    assert parameters.progress_ticks == (0 if remove_kind is EntityKind.SCOUT else 3)
    assert parameters.build_ticks == parameters.current_unit_kind.profile.production_ticks
    destination = tmp_path / "reduced-batch.json"
    save_simulation(simulation, destination)
    restored = load_simulation(destination)
    replayed = run_replay(capture_replay(simulation))
    assert restored.export_state() == replayed.export_state() == simulation.export_state()
    for instance in (simulation, restored, replayed):
        instance.advance(
            EntityKind.SCOUT.profile.production_ticks + EntityKind.BUILDER.profile.production_ticks
        )
    assert restored.export_state() == replayed.export_state() == simulation.export_state()
    assert parameters.produced_count == 2
    assert simulation.automations[result.automation_id or ""].status is AutomationStatus.COMPLETED


def test_minus_cancels_paid_current_unit_then_resumes_loop_without_refund() -> None:
    simulation = builder_factory_simulation()
    loop = simulation.execute(
        CreateProductionCommand("factory", EntityKind.BUILDER, 1, continuous=True)
    )
    current = simulation.execute(CreateProductionCommand("factory", EntityKind.SCOUT, 1))
    simulation.advance(3)
    balance = simulation.resources["player"]
    rejected = simulation.execute(
        ReduceProductionCommand("factory", EntityKind.SCOUT, owner_id="enemy")
    )
    assert not rejected.accepted
    assert simulation.automations[current.automation_id or ""].status is AutomationStatus.ACTIVE
    assert simulation.execute(ReduceProductionCommand("factory", EntityKind.SCOUT)).accepted
    assert simulation.automations[current.automation_id or ""].status is AutomationStatus.CANCELED
    assert simulation.resources["player"] == balance
    assert simulation.assignments["factory"] == loop.automation_id
    assert not simulation.execute(ReduceProductionCommand("factory", EntityKind.BUILDER)).accepted


def test_produce_and_defend_broadcasts_to_every_selected_factory_loop() -> None:
    simulation = builder_factory_simulation()
    loops = [
        simulation.execute(
            CreateProductionCommand(factory_id, EntityKind.LIGHT_TANK, 1, continuous=True)
        )
        for factory_id in ("factory", "factory_2")
    ]
    app = AirtsApp(simulation)
    app.selected_entities = {"factory", "factory_2"}
    app._selection_changed()
    app.active_target = PolylineTarget((Point(6, 14), Point(18, 14)))

    app._create_production()

    for result in loops:
        production = simulation.automations[result.automation_id or ""]
        parameters = production.parameters
        assert isinstance(parameters, ProductionParameters)
        assert parameters.defend_target == app.active_target
    assert "2 factories" in app.notice


def test_finite_factory_batch_obeys_order_and_exact_quantities_then_leaves_live_list() -> None:
    simulation = builder_factory_simulation()
    result = simulation.execute(
        CreateProductionBatchCommand(
            "factory",
            ((EntityKind.LIGHT_TANK, 2), (EntityKind.HEAVY_TANK, 1), (EntityKind.SCOUT, 3)),
        )
    )
    assert result.accepted

    simulation.advance(
        EntityKind.LIGHT_TANK.profile.production_ticks * 2
        + EntityKind.HEAVY_TANK.profile.production_ticks
        + EntityKind.SCOUT.profile.production_ticks * 3
    )

    automation = simulation.automations[result.automation_id or ""]
    parameters = automation.parameters
    assert isinstance(parameters, ProductionParameters)
    assert [simulation.entities[item].kind for item in parameters.produced_entity_ids] == [
        EntityKind.LIGHT_TANK,
        EntityKind.LIGHT_TANK,
        EntityKind.HEAVY_TANK,
        EntityKind.SCOUT,
        EntityKind.SCOUT,
        EntityKind.SCOUT,
    ]
    assert automation.status is AutomationStatus.COMPLETED
    assert automation not in simulation.live_automations
    completion_ticks = [
        event.tick
        for event in simulation.events.events
        if event.event_type is EventType.PRODUCTION_COMPLETED
        and event.details["automation_id"] == automation.automation_id
    ]
    elapsed = 0
    expected_ticks = []
    for kind in (
        EntityKind.LIGHT_TANK,
        EntityKind.LIGHT_TANK,
        EntityKind.HEAVY_TANK,
        EntityKind.SCOUT,
        EntityKind.SCOUT,
        EntityKind.SCOUT,
    ):
        elapsed += kind.profile.production_ticks
        expected_ticks.append(elapsed)
    assert completion_ticks == expected_ticks


def test_continuous_factory_production_repeats_one_kind_until_canceled() -> None:
    simulation = builder_factory_simulation()
    result = simulation.execute(
        CreateProductionCommand("factory", EntityKind.BUILDER, 1, continuous=True)
    )
    assert result.accepted

    simulation.advance(EntityKind.BUILDER.profile.production_ticks * 3)
    automation = simulation.automations[result.automation_id or ""]
    parameters = automation.parameters
    assert isinstance(parameters, ProductionParameters)
    assert parameters.produced_count == 3
    assert all(
        simulation.entities[item].kind is EntityKind.BUILDER
        for item in parameters.produced_entity_ids
    )
    assert automation.status is AutomationStatus.ACTIVE

    simulation.execute(CancelAutomationCommand(automation.automation_id))
    simulation.advance(EntityKind.BUILDER.profile.production_ticks * 2)
    assert parameters.produced_count == 3
    assert automation not in simulation.live_automations


def test_finite_player_queue_preempts_then_resumes_continuous_loop() -> None:
    simulation = builder_factory_simulation()
    loop_result = simulation.execute(
        CreateProductionCommand("factory", EntityKind.HEAVY_TANK, 1, continuous=True)
    )
    simulation.advance(2)
    loop = simulation.automations[loop_result.automation_id or ""]
    loop_parameters = loop.parameters
    assert isinstance(loop_parameters, ProductionParameters)
    assert loop_parameters.progress_ticks == 2

    queue_result = simulation.execute(
        CreateProductionBatchCommand("factory", ((EntityKind.SCOUT, 1), (EntityKind.BUILDER, 1)))
    )
    assert queue_result.accepted
    assert simulation.production_queue("factory")[0].automation_id == queue_result.automation_id

    simulation.advance(
        EntityKind.SCOUT.profile.production_ticks + EntityKind.BUILDER.profile.production_ticks
    )
    queue = simulation.automations[queue_result.automation_id or ""]
    queue_parameters = queue.parameters
    assert isinstance(queue_parameters, ProductionParameters)
    assert [simulation.entities[item].kind for item in queue_parameters.produced_entity_ids] == [
        EntityKind.SCOUT,
        EntityKind.BUILDER,
    ]
    assert queue.status is AutomationStatus.COMPLETED
    assert loop.status is AutomationStatus.ACTIVE
    assert loop_parameters.progress_ticks == 2


@pytest.mark.parametrize("prior_order", ["idle", "move", "defend"])
@pytest.mark.parametrize("line_target", [False, True])
def test_produce_and_defend_only_assigns_future_units(prior_order: str, line_target: bool) -> None:
    simulation = builder_factory_simulation()
    loop_result = simulation.execute(
        CreateProductionCommand(
            "factory",
            EntityKind.HEAVY_TANK,
            1,
            continuous=True,
            defend_target=(
                rectangle_region(Point(5, 12), Point(10, 18)) if prior_order == "defend" else None
            ),
        )
    )
    simulation.advance(EntityKind.HEAVY_TANK.profile.production_ticks)
    loop = simulation.automations[loop_result.automation_id or ""]
    parameters = loop.parameters
    assert isinstance(parameters, ProductionParameters)
    existing_id = parameters.produced_entity_ids[0]
    if prior_order == "move":
        assert simulation.execute(MoveCommand((existing_id,), Point(10, 10))).accepted
    existing_unit = simulation.entities[existing_id].to_dict()
    existing_assignment = simulation.assignments.get(existing_id)
    existing_defense = simulation.automations.get(parameters.defend_automation_id or "")
    existing_defense_state = existing_defense.to_dict() if existing_defense is not None else None
    app = AirtsApp(simulation)
    app.selected_entities = {"factory"}
    app._selection_changed()
    app.active_target = (
        PolylineTarget((Point(12, 12), Point(18, 18)))
        if line_target
        else rectangle_region(Point(12, 12), Point(18, 18))
    )
    app.automation_panel.new_area_auto_repair = True

    app._create_production()

    assert (
        len([item for item in simulation.automations.values() if item.kind.value == "production"])
        == 1
    )
    assert parameters.unit_kind is EntityKind.HEAVY_TANK
    assert parameters.defend_target == app.active_target
    assert parameters.defend_automation_id is None
    assert simulation.entities[existing_id].to_dict() == existing_unit
    assert simulation.assignments.get(existing_id) == existing_assignment
    if existing_defense is not None:
        assert existing_defense.to_dict() == existing_defense_state

    simulation.advance(EntityKind.HEAVY_TANK.profile.production_ticks)

    assert len(parameters.produced_entity_ids) == 2
    new_id = parameters.produced_entity_ids[-1]
    defense = simulation.automations[parameters.defend_automation_id or ""]
    assert defense.entity_ids == [new_id]
    assert isinstance(defense.parameters, DefendParameters)
    assert defense.parameters.target == app.active_target
    assert defense.parameters.auto_repair
    assert simulation.assignments[new_id] == defense.automation_id
    assert simulation.assignments.get(existing_id) == existing_assignment
    if existing_defense is not None:
        assert existing_defense.entity_ids == [existing_id]
        assert existing_defense.status is AutomationStatus.ACTIVE


def test_automation_inspector_can_attach_current_loop_to_defense_area() -> None:
    simulation = builder_factory_simulation()
    loop_result = simulation.execute(
        CreateProductionCommand("factory", EntityKind.BUILDER, 1, continuous=True)
    )
    app = AirtsApp(simulation)
    app.automation_panel.selected_id = loop_result.automation_id
    app.active_target = rectangle_region(Point(12, 12), Point(18, 18))

    app._apply_target_to_automation()

    parameters = simulation.automations[loop_result.automation_id or ""].parameters
    assert isinstance(parameters, ProductionParameters)
    assert parameters.defend_target == app.active_target


def test_factory_production_and_linked_area_defense_share_one_panel_item() -> None:
    simulation = builder_factory_simulation()
    result = simulation.execute(
        CreateProductionCommand(
            "factory",
            EntityKind.SCOUT,
            1,
            continuous=True,
            defend_target=rectangle_region(Point(5, 5), Point(9, 9)),
        )
    )
    assert result.accepted
    simulation.advance(EntityKind.SCOUT.profile.production_ticks)
    assert {item.kind for item in simulation.live_automations} == {
        AutomationKind.PRODUCTION,
        AutomationKind.DEFEND,
    }

    rows = automations.panel_rows(AirtsApp(simulation))

    assert len(rows) == 1
    assert rows[0].kind is AutomationKind.PRODUCTION


def test_factory_and_area_interaction_attaches_current_loop_to_defense() -> None:
    simulation = interaction_simulation()
    app = AirtsApp(simulation)
    target = rectangle_region(Point(8, 8), Point(13, 13))
    created_region = simulation.execute(CreateSpatialReferenceCommand(target, "Front Line"))
    factory_position = simulation.entities["factory"].selection_position

    loop = simulation.execute(
        CreateProductionCommand("factory", EntityKind.HEAVY_TANK, 1, continuous=True)
    )
    app._select_entities(factory_position, factory_position)
    app._select_entities(Point(9, 9), Point(9, 9))

    app._create_production()

    assert app.selected_entities == {"factory"}
    assert app.selected_regions == {created_region.reference_id}
    automation = simulation.automations[app.automation_panel.selected_id or ""]
    assert automation.automation_id == loop.automation_id
    assert isinstance(automation.parameters, ProductionParameters)
    assert automation.parameters.continuous
    assert automation.parameters.unit_kind is EntityKind.HEAVY_TANK
    assert automation.parameters.defend_target == target


def test_factory_produce_and_defend_supports_line_target() -> None:
    simulation = interaction_simulation()
    simulation.resources["player"] = 10_000
    app = AirtsApp(simulation)
    target = PolylineTarget((Point(8, 8), Point(13, 8), Point(15, 11)))
    loop = simulation.execute(
        CreateProductionCommand("factory", EntityKind.HEAVY_TANK, 1, continuous=True)
    )
    app.selected_entities = {"factory"}
    app._selection_changed()
    app.active_target = target

    app._create_production()
    simulation.advance(EntityKind.HEAVY_TANK.profile.production_ticks * 2)

    production = simulation.automations[loop.automation_id or ""]
    parameters = production.parameters
    assert isinstance(parameters, ProductionParameters)
    assert parameters.unit_kind is EntityKind.HEAVY_TANK
    assert parameters.defend_target == target
    defend = simulation.automations[parameters.defend_automation_id or ""]
    assert isinstance(defend.parameters, DefendParameters)
    assert not defend.parameters.gathering_point
    assert len(defend.parameters.stations) == 2
    assert all(station.y >= 8 for station in defend.parameters.stations.values())
