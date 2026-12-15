"""Unit tests for automation lifecycle and deterministic geometry planning."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from airts.contracts.automations import (
    PRODUCTION_HISTORY_LIMIT,
    Automation,
    AutomationKind,
    AutomationStatus,
    AutomationTransitionError,
    PatrolParameters,
    ProductionParameters,
    assign_formation_slots,
    build_patrol_waypoints,
)
from airts.contracts.spatial import Point, PointTarget, PolygonRegion
from airts.world.map import GameMap
from airts.world.units.catalog import EntityKind


def test_formation_slot_partition_preserves_claims_and_stable_ties() -> None:
    center = Point(0, 0)
    positions = {
        "bravo": center,
        "delta": Point(-8, 2),
        "late": Point(30, 30),
        "alpha": center,
        "echo": Point(8, 0),
    }
    slots = (center, Point(-3, 2), Point(9, 9), Point(3, 1), Point(-3, -2))
    previous = {"late": Point(9, 9)}
    expected = {
        "late": Point(9, 9),
        "alpha": center,
        "delta": Point(-3, -2),
        "bravo": Point(-3, 2),
        "echo": Point(3, 1),
    }
    assigned = assign_formation_slots(positions, slots, center, previous)
    assert tuple(assigned.items()) == tuple(expected.items())
    assert (
        assign_formation_slots(dict(reversed(positions.items())), slots[::-1], center, previous)
        == assigned
    )


def _automation() -> Automation:
    target = PointTarget(Point(3, 3))
    return Automation(
        automation_id="automation_001",
        title="Patrol Test Area",
        kind=AutomationKind.PATROL,
        owner_id="player",
        priority=0,
        created_tick=0,
        modified_tick=0,
        original_instruction="",
        entity_ids=["unit"],
        parameters=PatrolParameters(target, (Point(3, 3),)),
    )


def test_production_history_retains_only_recent_evidence() -> None:
    parameters = ProductionParameters(
        "factory",
        EntityKind.SCOUT,
        1,
        EntityKind.SCOUT.profile.production_ticks,
        None,
    )

    for index in range(PRODUCTION_HISTORY_LIMIT + 3):
        parameters.record_produced_entity(f"scout_{index:03d}")

    assert len(parameters.produced_entity_ids) == PRODUCTION_HISTORY_LIMIT
    assert parameters.produced_entity_ids[0] == "scout_003"


def test_lifecycle_records_legal_transitions_and_reasons() -> None:
    automation = _automation()

    automation.transition(AutomationStatus.VALIDATING, 0, "VALIDATION_STARTED")
    automation.transition(AutomationStatus.ACTIVE, 0, "VALIDATION_SUCCEEDED")
    automation.transition(AutomationStatus.WAITING, 3, "NO_UNITS")
    automation.transition(AutomationStatus.ACTIVE, 5, "UNITS_AVAILABLE")
    automation.transition(AutomationStatus.COMPLETED, 8, "DONE")

    assert automation.status is AutomationStatus.COMPLETED
    assert [item.current for item in automation.transition_history] == [
        AutomationStatus.PROPOSED,
        AutomationStatus.VALIDATING,
        AutomationStatus.ACTIVE,
        AutomationStatus.WAITING,
        AutomationStatus.ACTIVE,
        AutomationStatus.COMPLETED,
    ]
    assert automation.reason_code == "DONE"


def test_lifecycle_rejects_illegal_or_mutating_same_state_transitions() -> None:
    automation = _automation()

    with pytest.raises(AutomationTransitionError, match="illegal transition"):
        automation.transition(AutomationStatus.ACTIVE, 0, "SKIPPED_VALIDATION")
    with pytest.raises(AutomationTransitionError, match="same-state"):
        automation.transition(AutomationStatus.PROPOSED, 0, "CHANGED_REASON")


def test_lifecycle_supports_confirmation_before_activation() -> None:
    automation = _automation()

    automation.transition(AutomationStatus.VALIDATING, 0, "VALIDATION_STARTED")
    automation.transition(AutomationStatus.AWAITING_CONFIRMATION, 0, "CONFIRMATION_REQUIRED")
    automation.transition(AutomationStatus.ACTIVE, 2, "PLAYER_CONFIRMED")

    assert automation.status is AutomationStatus.ACTIVE


def test_blocked_automation_can_be_paused_and_retried() -> None:
    automation = _automation()
    automation.transition(AutomationStatus.VALIDATING, 0, "VALIDATION_STARTED")
    automation.transition(AutomationStatus.ACTIVE, 0, "VALIDATION_SUCCEEDED")

    automation.transition(AutomationStatus.BLOCKED, 4, "NO_PATH")
    automation.transition(AutomationStatus.PAUSED, 5, "PLAYER_PAUSED")
    automation.transition(AutomationStatus.ACTIVE, 7, "PLAYER_RESUMED")

    assert automation.status is AutomationStatus.ACTIVE
    assert automation.transition_history[-3].current is AutomationStatus.BLOCKED


def test_polygon_patrol_follows_the_boundary_in_clockwise_order(
    make_map: Callable[[int], GameMap],
) -> None:
    game_map = make_map(1)
    region = PolygonRegion((Point(2, 2), Point(9, 2), Point(9, 8), Point(5, 5), Point(3, 8)))

    first = build_patrol_waypoints(region, game_map)
    second = build_patrol_waypoints(PolygonRegion(region.points[::-1]), game_map)

    assert first == second == region.points


def test_rectangle_patrol_starts_at_upper_left_and_wraps_clockwise(
    make_map: Callable[[int], GameMap],
) -> None:
    corners = (Point(2, 2), Point(9, 2), Point(9, 8), Point(2, 8))
    region = PolygonRegion((corners[2], corners[1], corners[0], corners[3]))
    assert build_patrol_waypoints(region, make_map(1)) == corners
