"""Focused tests for authoritative occupancy state."""

from __future__ import annotations

import numpy as np
import pytest

from airts import _native
from airts.contracts.spatial import Point
from airts.systems.movement import _CELL_CHANGED, _CHANGED, MovementWorkspace
from airts.world.entities import Entity
from airts.world.map import OccupancyError, OccupancyGrid
from airts.world.units.catalog import EntityKind


def test_occupancy_move_is_atomic_on_conflict() -> None:
    occupancy = OccupancyGrid(5, 5)
    occupancy.place("first", frozenset({(1, 1)}))
    occupancy.place("second", frozenset({(2, 1)}))

    with pytest.raises(OccupancyError, match="occupied by second"):
        occupancy.move("first", frozenset({(2, 1)}))

    assert occupancy.cells_for("first") == frozenset({(1, 1)})
    assert occupancy.occupants((2, 1)) == frozenset({"second"})


def test_unit_crossing_shares_mobile_cells_and_rejects_static_conflicts_atomically() -> None:
    grid = OccupancyGrid(4, 4)
    unit = Entity("a", EntityKind.SCOUT, "player", Point(0.5, 1.5), 1)
    for x, key in enumerate(("a", "b", "building")):
        grid.place(key, frozenset({(x, 1)}))
    other = Entity("b", EntityKind.SCOUT, "player", Point(1.5, 1.5), 1)
    building = Entity("building", EntityKind.FACTORY, "player", Point(2, 1), 1)
    live = {u.entity_id: u for u in (unit, other, building)}
    workspace = MovementWorkspace(live)
    bodies, _ = workspace.mobile_rows(list(live.values()), 0.1)

    def submit(x: float) -> None:
        _native.submit(
            bodies,
            np.array([[x, 1.5], [1.5, 1.5]]),
            np.array([0], dtype=np.int64),
            np.array([_CHANGED | _CELL_CHANGED], dtype=np.int64),
            grid,
            live,
            lambda *_: pytest.fail("no route effects"),
            8,
            12,
            set(),
            (_CHANGED, _CELL_CHANGED, 0, 0, 0, 0),
        )

    submit(1.25)
    assert unit.position == Point(1.25, 1.5)
    assert not grid.occupants((0, 1))
    assert grid.occupants((1, 1)) == {"a", "b"}
    with pytest.raises(OccupancyError, match="occupied by building"):
        submit(2.25)
    assert unit.position == Point(1.25, 1.5)
    assert grid.cells_for("a") == frozenset({(1, 1)})
    assert grid.occupants((1, 1)) == {"a", "b"}
    submit(0.5)
    assert grid.occupants((0, 1)) == {"a"}
    assert grid.occupants((1, 1)) == {"b"}


def test_local_query_clips_deduplicates_and_tracks_cell_changes() -> None:
    occupancy = OccupancyGrid(5, 5)
    occupancy.place("building", frozenset({(0, 0), (1, 0)}))
    occupancy.place("scout", frozenset({(1, 1)}))
    occupancy.place("far", frozenset({(2, 1)}))
    assert occupancy.occupants_in(-3, -2, 2, 2) == {"building", "scout"}
    occupancy.move("scout", frozenset({(4, 4)}))
    occupancy.remove("building")
    assert occupancy.occupants_in(0, 0, 2, 2) == set()
    assert occupancy.occupants_in(4, 4, 9, 9) == {"scout"}


def test_shared_cell_shrinks_back_to_one_unit_without_aliasing_other_rows() -> None:
    grid = OccupancyGrid(4, 3)
    ids = frozenset(("alpha", "bravo", "charlie"))
    shared = frozenset({(0, 1)})
    for key in sorted(ids):
        grid.place(key, shared, ids)
    assert grid.occupants((0, 1)) == ids
    assert not grid.occupants((4, 0))
    assert not grid.occupants((-4, 2))
    assert not grid.blocked_cells(ids)
    assert grid.blocked_cells(frozenset({"alpha", "bravo"})) == shared
    grid.remove("bravo")
    grid.move("alpha", frozenset({(0, 0), (1, 0)}))
    assert grid.occupants_in(0, 1, 4, 2) == {"charlie"}
    assert grid.snapshot() == {"alpha": [[0, 0], [1, 0]], "charlie": [[0, 1]]}
    grid.remove("charlie")
    assert not grid.occupants((0, 1))
