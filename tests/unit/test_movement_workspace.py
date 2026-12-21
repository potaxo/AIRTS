"""Derived movement storage follows live membership without retaining old profile rows."""

import numpy as np
import pytest

from airts import _native
from airts.contracts.spatial import Point
from airts.systems.movement import (
    _CHANGED,
    _PRESSED,
    _PRESSURE_CHANGED,
    _PROGRESSED,
    _RECOVERY_BLOCKED,
    MovementWorkspace,
    _movement_feedback,
)
from airts.world.entities import Entity, UnitState
from airts.world.map import OccupancyGrid
from airts.world.units.catalog import EntityKind


def test_native_progress_publishes_fresh_coordinates_and_clears_blockage() -> None:
    start = Point(2.25, 2.5)
    scout = Entity("a", EntityKind.SCOUT, "player", start, 1)
    scout.path = [Point(4.5, 2.5)]
    blocked = {"a"}
    _native.submit(
        [scout],
        np.array([[2.75, 2.5]]),
        np.array([0], dtype=np.int64),
        np.array([_CHANGED | _PROGRESSED], dtype=np.int64),
        OccupancyGrid(5, 5),
        {"a": scout},
        lambda *_: pytest.fail("ordinary progress needs no policy callback"),
        8,
        12,
        blocked,
        (_CHANGED, 0, _PRESSED, _PRESSURE_CHANGED, _PROGRESSED, 0),
    )
    assert scout.position == Point(2.75, 2.5)
    assert start == Point(2.25, 2.5)
    assert not blocked


@pytest.mark.parametrize("parity", [0, 1])
def test_native_movement_order_breaks_axis_ties_and_retains_front_ties(parity: int) -> None:
    positions = np.array([[2.0, 4.0], [2, 4], [4, 3], [5, 1], [1, 2], [7, 9]])
    goals = positions + np.array([[1, 0], [1, 0], [-1, 0], [0, 1], [0, -1], [0, 0]])
    targets = goals.copy()
    targets[:2] = positions[:2] + [0, 1]  # Turn before heading to the remote goal.
    routed = np.array([True, False, True, True, True, False])
    order = np.empty(len(positions), dtype=np.int64)
    for axis in (0, 1):
        # Add one vertical route on the second pass to break the original tie.
        if axis:
            routed[1] = True
            goals[1] = targets[1]
        assert _native.movement_order(positions, targets, goals, routed, parity, order) == (
            axis,
            4 + axis,
        )
        fronts = [-4, -4, 4, -1, 2, -9] if axis else [-4, -2, 4, -1, 2, -7]
        priority = np.array([1, 1, 1, 1, 0, 1] if axis else [1, 1, 0, 1, 1, 1])
        np.testing.assert_array_equal(order, np.lexsort((fronts, priority ^ parity)))


@pytest.mark.parametrize("count", [0, 255, 256, 20001])
def test_order_matches_stable_front_sort_at_scale_and_for_signed_zeros(count: int) -> None:
    rng = np.random.default_rng(345)
    positions = rng.integers(0, 256, size=(count, 2)).astype(float)
    positions[::7, 0] = -0.0
    direction = rng.choice([-1, 1], size=count)
    direction[: count // 2] = 1
    goals = positions.copy()
    goals[:, 0] += direction
    routed = np.ones(count, dtype=bool)
    routed[::5] = False
    targets = goals.copy()
    targets[::3] = positions[::3]
    signs = np.where(routed, direction, 1)
    fronts = -positions[:, 0] * signs
    fronts[routed & (targets[:, 0] == positions[:, 0])] = 0
    order = np.empty(count, dtype=np.int64)
    for parity in (0, 1):
        assert _native.movement_order(positions, targets, goals, routed, parity, order) == (
            0,
            routed.sum(),
        )
        np.testing.assert_array_equal(order, np.lexsort((fronts, (signs > 0) ^ parity)))


def test_trim_only_removes_visible_prefix_and_protects_the_last_waypoint() -> None:
    units = [
        Entity(
            str(i),
            EntityKind.SCOUT,
            "player",
            Point(1, 1),
            1,
            path=[Point(x, 1) for x in range(2, 5)],
        )
        for i in range(3)
    ]
    _native.trim_waypoints(units, np.array([0, 0, 2], dtype=np.int64))
    assert len(units[0].path) == len(units[1].path) == 3
    assert units[2].path == [Point(4, 1)]
    with pytest.raises(ValueError):
        _native.trim_waypoints(units, np.array([3, 0, 0], dtype=np.int64))


def test_native_lookahead_reads_live_prefix_and_preserves_patrol_entry() -> None:
    scout = Entity("a", EntityKind.SCOUT, "player", Point(1, 2), 1)
    patrol = Entity("b", EntityKind.SCOUT, "player", Point(3, 4), 1)
    scout.path = [Point(x, 2) for x in range(2, 7)]
    patrol.path = [Point(3, 5), Point(3, 6)]
    patrol.state = UnitState.PATROLLING
    rows, points = np.empty((2, 7)), np.empty((4, 2))
    radii = np.array([0.25, 0.25])

    def pack() -> tuple[list[Entity], int]:
        return _native.lookahead(
            [scout, patrol],
            {"a"},
            5,
            UnitState.PATROLLING,
            lambda e: e is patrol,
            2,
            radii,
            rows,
            points,
        )

    assert pack() == ([scout], 2)
    np.testing.assert_array_equal(rows[0], [1, 2, 0.25, 0, 2, 6, 2])
    np.testing.assert_array_equal(points[:2], [[3, 2], [4, 2]])
    scout.path.pop(0)
    scout.path[1] = Point(7, 8)
    scout.move_target = Point(9, 10)
    assert pack() == ([scout], 2)
    np.testing.assert_array_equal(rows[0, 5:], [9, 10])
    np.testing.assert_array_equal(points[:2], [[7, 8], [5, 2]])

    points = np.empty((3, 2))
    with pytest.raises(ValueError, match="shape"):
        pack()
    points = np.empty((4, 2), dtype=np.float32)
    with pytest.raises(ValueError, match="layout"):
        pack()
    points = np.empty((4, 2))
    points.flags.writeable = False
    with pytest.raises((BufferError, ValueError)):
        pack()


def test_mobile_rows_propagate_missing_slots_without_reusing_previous_values() -> None:
    scout = Entity("a", EntityKind.SCOUT, "player", Point(1, 2), 1)
    other = Entity("b", EntityKind.SCOUT, "player", Point(3, 4), 1)
    workspace = MovementWorkspace({"a": scout, "b": other})
    del other.formation_goal
    with pytest.raises(AttributeError, match="formation_goal"):
        workspace.mobile_rows([scout, other], 0.1)


def test_profile_rows_follow_growth_reordering_kind_changes_and_shrinkage() -> None:
    scout = Entity("scout", EntityKind.SCOUT, "player", Point(2.5, 2.5), 1)
    heavy = Entity("heavy", EntityKind.HEAVY_TANK, "player", Point(5.5, 5.5), 1)
    building = Entity("factory", EntityKind.FACTORY, "player", Point(8, 8), 1)
    heavy.formation_goal = Point(7, 7)
    workspace = MovementWorkspace({"scout": scout})
    variants = [
        [heavy, scout],
        [scout, heavy],
        [heavy] * (workspace.capacity + 1),
        [scout],
    ]
    for rows in variants:
        bodies, returning = workspace.mobile_rows([building, *rows], 0.1)
        assert bodies == rows
        assert returning == [e for e in rows if e.formation_goal is not None]
        assert all(workspace.bodies[e._motion_index] is e for e in rows)
        for name, values in (
            ("radii", [e.kind.profile.collision_radius for e in rows]),
            ("speeds", [e.kind.movement_speed * 0.1 for e in rows]),
            ("masses", [e.kind.profile.mass for e in rows]),
        ):
            np.testing.assert_array_equal(workspace.floats[name][: len(rows)], values)
    scout.kind = EntityKind.BUILDER
    workspace.mobile_rows([scout], 0.1)
    assert workspace.floats["speeds"][0] == EntityKind.BUILDER.movement_speed * 0.1
    for ordered in ([building], []):
        assert workspace.mobile_rows(ordered, 0.1) == ([], [])
        assert not workspace.bodies


def test_feedback_compacts_body_indices_and_distinguishes_pressure_from_pressure_changes() -> None:
    records = MovementWorkspace({}).records
    records = np.zeros((5, records.shape[1]))
    records[:, :2] = (1.5, 1.5)
    records[2:4, 8] = 1.0
    result = records[:, :2].copy()
    result[4, 0] = 1.6
    pressure = np.array([False, True, False, True, False])
    statuses = np.array([0, 0, 0, 0, 2], dtype=np.int64)
    feedback = np.full(5, -1, dtype=np.int64)
    indices = feedback.copy()
    count = _movement_feedback(records, result, pressure, statuses, feedback, indices, 5, 5, 0.1)

    assert indices[:count].tolist() == [1, 2, 3, 4]
    assert feedback[:count].tolist() == [
        _PRESSED | _PRESSURE_CHANGED,
        _PRESSURE_CHANGED,
        _PRESSED,
        _CHANGED | _RECOVERY_BLOCKED,
    ]
