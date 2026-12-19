"""Shared physical spawn certification for production and ambient arrivals."""

from __future__ import annotations

from functools import lru_cache
from math import floor
from typing import TYPE_CHECKING

from airts.contracts.spatial import Point
from airts.navigation.collision.geometry import collision_radius
from airts.world.entities import Entity
from airts.world.map import Cell
from airts.world.units.catalog import EntityKind

if TYPE_CHECKING:
    from airts.simulation import Simulation


_RADII = {kind: collision_radius(kind) for kind in EntityKind if kind.profile.movable}
_MAX_MOBILE_RADIUS = max(_RADII.values())


@lru_cache(maxsize=1024)
def _neighborhoods(
    cells: tuple[Cell, ...], reach: float
) -> tuple[tuple[Cell, tuple[Cell, ...]], ...]:
    # Only geometry is immutable. Out-of-map cells have no occupants.
    choices = []
    for cell in cells:
        x, y = cell[0] + 0.5, cell[1] + 0.5
        neighbors = tuple(
            (bx, by)
            for by in range(floor(y - reach), floor(y + reach) + 1)
            for bx in range(floor(x - reach), floor(x + reach) + 1)
        )
        choices.append((cell, neighbors))
    return tuple(choices)


def _check_exits(
    simulation: Simulation, cells: tuple[Cell, ...], kind: EntityKind, *, first_only: bool
) -> tuple[Cell | None, list[Entity]]:
    radius = collision_radius(kind)
    choices = _neighborhoods(cells, radius + _MAX_MOBILE_RADIUS)
    obstacles = simulation._routes.obstacle_mask(simulation._building_cells())
    selected, blockers, checks = simulation.occupancy.spawn_blockers(
        simulation.entities, _RADII, choices, obstacles, radius, first_only
    )
    simulation._collision_pair_check_count += checks
    return selected, blockers


def spawn_cell_available(simulation: Simulation, cell: Cell, kind: EntityKind) -> bool:
    selected, _ = _check_exits(simulation, (cell,), kind, first_only=True)
    return selected is not None


def spawn_cell_blockers(
    simulation: Simulation, cell: Cell, kind: EntityKind
) -> list[Entity] | None:
    """Return ID-ordered mobile blockers, or None for a static obstruction."""
    selected, blockers = _check_exits(simulation, (cell,), kind, first_only=False)
    return blockers if selected is not None else None


def factory_exit_cells(source: Entity) -> tuple[Cell, ...]:
    return _exit_cells(source.occupied_cells)


@lru_cache(maxsize=1024)
def _exit_cells(occupied: frozenset[Cell]) -> tuple[Cell, ...]:
    candidates: set[Cell] = set()
    for x, y in occupied:
        candidates.update({(x, y - 1), (x - 1, y), (x + 1, y), (x, y + 1)})
    return tuple(sorted(candidates - occupied, key=lambda item: (item[1], item[0])))


def find_spawn_point(simulation: Simulation, source: Entity, kind: EntityKind) -> Point | None:
    cell, _ = _check_exits(simulation, factory_exit_cells(source), kind, first_only=True)
    return Point(cell[0] + 0.5, cell[1] + 0.5) if cell is not None else None
