"""Compatible resting destinations settle after contact pressure ends."""

from __future__ import annotations

import pytest
from tests.integration.recovery_checks import (
    RecoveryChecks,
    _assert_restored_and_stable,
    _displace_legally,
    _positions,
    _resting_formation,
)

from airts.contracts.commands import HoldPositionCommand, MoveCommand
from airts.contracts.spatial import Point
from airts.navigation.collision.geometry import collision_radius
from airts.systems.movement import HOLD_TOLERANCE
from airts.world.units.catalog import EntityKind


@pytest.mark.parametrize(
    ("unit_count", "behavior", "direction", "count"),
    [
        *[
            (n, mode, Point(1, 0), 1)
            for n in (100, 400, 1000)
            for mode in ("hold", "settled-defend")
        ],
        (100, "hold", Point(-1, 0), 1),
        (100, "hold", Point(0, -1), 1),
        (100, "hold", Point(0, 1), 1),
        (100, "hold", Point(1, 0), 3),
    ],
)
def test_displaced_members_recover_their_original_anchors(
    unit_count: int, behavior: str, direction: Point, count: int
) -> None:
    simulation, ids, selected, anchors, automation_id = _resting_formation(
        unit_count, behavior, selected_count=count
    )
    _displace_legally(simulation, ids, selected, direction)
    before = _positions(simulation, ids)
    checks = RecoveryChecks(simulation, ids)
    for _ in range(1_000):
        before, _ = checks.advance_weak(before)
    _assert_restored_and_stable(simulation, ids, anchors, behavior, automation_id)
    assert set(simulation.entities) == set(ids)
    assert all(simulation.entities[key].entity_id == key for key in ids)


@pytest.mark.parametrize("displace_second", [False, True])
def test_independent_hold_destination_regions_recover_without_shared_leader(
    displace_second: bool,
) -> None:
    simulation, ids, _, _, _ = _resting_formation(200)
    first, second = ids[:100], ids[100:]
    for group, center in ((first, Point(30, 48)), (second, Point(66, 48))):
        for index, key in enumerate(group):
            entity = simulation.entities[key]
            entity.position = Point(center.x + (index % 10 - 4.5) * 0.6, 45.3 + index // 10 * 0.6)
            simulation.occupancy.move(key, entity.occupied_cells, frozenset(ids))
    assert simulation.execute(HoldPositionCommand(ids)).accepted
    anchors = {key: simulation.entities[key].position for key in ids}
    untouched = _positions(simulation, second)
    _displace_legally(simulation, first, (first[44],), Point(1, 0))
    if displace_second:
        _displace_legally(simulation, second, (second[44],), Point(-1, 0))
    before = _positions(simulation, ids)
    checks = RecoveryChecks(simulation, ids)
    for _ in range(1_000):
        before, _ = checks.advance_weak(before)
        if not displace_second:
            assert abs(before[len(first) :] - untouched).max() <= 1e-8
    _assert_restored_and_stable(simulation, ids, anchors, "hold")


def test_repeated_strong_pressure_restarts_return_and_preserves_passive_anchors() -> None:
    simulation, ids, selected, anchors, _ = _resting_formation(100)
    passive = tuple(key for key in ids if key not in selected)
    passive_anchors = {key: anchors[key] for key in passive}
    checks = RecoveryChecks(simulation, ids)
    for destination in (Point(70, 48), Point(25, 48)):
        assert simulation.execute(MoveCommand(selected, destination)).accepted
        checks.check_passage(selected[0], 1_000)
        _assert_restored_and_stable(simulation, passive, passive_anchors, "hold")


def test_mixed_profiles_return_with_their_existing_half_speed_budgets() -> None:
    simulation, ids, _, _, _ = _resting_formation(100)
    kinds = (EntityKind.SCOUT, EntityKind.LIGHT_TANK, EntityKind.HEAVY_TANK, EntityKind.BUILDER)
    for row in range(10):
        x = 44.0
        previous_radius = 0.0
        for column in range(10):
            index = row * 10 + column
            entity = simulation.entities[ids[index]]
            entity.kind = kinds[index % len(kinds)]
            radius = collision_radius(entity.kind)
            x += previous_radius + radius
            entity.position = Point(x, 43.95 + row * 0.9)
            simulation.occupancy.move(entity.entity_id, entity.occupied_cells, frozenset(ids))
            previous_radius = radius
    assert simulation.execute(HoldPositionCommand(ids)).accepted
    anchors = {key: simulation.entities[key].position for key in ids}
    profiles = {key: simulation.entities[key].kind for key in ids}
    selected = (min(ids, key=lambda key: anchors[key].distance_to(Point(48, 48))),)
    _displace_legally(simulation, ids, selected, Point(1, 0))
    before = _positions(simulation, ids)
    checks = RecoveryChecks(simulation, ids)
    for _ in range(1_000):
        before, _ = checks.advance_weak(before)
    _assert_restored_and_stable(simulation, ids, anchors, "hold")
    assert all(simulation.entities[key].kind is profiles[key] for key in ids)


def test_new_strong_request_during_joint_return_preserves_other_hold_intents() -> None:
    simulation, ids, selected, anchors, _ = _resting_formation(100, selected_count=2)
    returning, commanded = selected
    _displace_legally(simulation, ids, (returning,), Point(1, 0))
    before = _positions(simulation, ids)
    checks = RecoveryChecks(simulation, ids)
    for _ in range(800):
        before, _ = checks.advance_weak(before)
        if any(simulation.entities[key].recovery_released for key in ids) and any(
            simulation.entities[key].position.distance_to(anchors[key]) > HOLD_TOLERANCE
            for key in ids
        ):
            break
    else:
        pytest.fail("The interrupted run must reach an unfinished common return phase")
    passive = tuple(key for key in ids if key != commanded)
    passive_anchors = {key: anchors[key] for key in passive}
    assert simulation.execute(MoveCommand((commanded,), Point(70, 48))).accepted
    target = simulation.entities[commanded].move_target
    assert target is not None and simulation.entities[commanded].hold_anchor is None
    assert simulation.entities[commanded].recovery_request_tick is None
    assert not simulation.entities[commanded].recovery_released
    checks.check_passage(commanded, 1_000)
    _assert_restored_and_stable(simulation, passive, passive_anchors, "hold")
