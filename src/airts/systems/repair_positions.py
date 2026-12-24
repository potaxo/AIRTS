"""Repair service geometry and local free-space checks, independent of controllers."""

from __future__ import annotations

from collections.abc import Callable
from functools import lru_cache
from math import ceil, floor, inf
from typing import TYPE_CHECKING

from airts.contracts.automations import AutomationKind, RepairParameters, RepairPhase
from airts.contracts.spatial import Point
from airts.navigation.collision.geometry import collision_radius
from airts.navigation.pathfinding import PathfindingError, PathResult
from airts.systems.spawning import factory_exit_cells
from airts.world.entities import Entity
from airts.world.units.catalog import EntityKind

if TYPE_CHECKING:
    from airts.simulation import Simulation

_MAX_MOBILE_RADIUS = max(collision_radius(kind) for kind in EntityKind if kind.profile.movable)


def in_service_range(simulation: Simulation, entity: Entity, building: Entity) -> bool:
    if building.kind is EntityKind.REPAIR_HUB:
        return (
            entity.position.distance_to(building.selection_position)
            <= building.profile.repair_range
        )
    cell = simulation.game_map.cell_for(entity.position)
    return cell in factory_exit_cells(building) and simulation.game_map.is_cell_passable(cell)


def repair_position_clear(simulation: Simulation, entity: Entity, point: Point) -> bool:
    """Use local occupancy as broadphase; never scan every unit for each candidate."""
    radius = collision_radius(entity.kind)
    reach = radius + _MAX_MOBILE_RADIUS
    nearby = simulation.occupancy.occupants_in(
        floor(point.x - reach),
        floor(point.y - reach),
        floor(point.x + reach) + 1,
        floor(point.y + reach) + 1,
    )
    for key in sorted(nearby):
        other = simulation.entities[key]
        if key == entity.entity_id or not other.is_movable:
            continue
        simulation._collision_pair_check_count += 1
        if point.distance_to(other.position) < radius + collision_radius(other.kind) - 1e-6:
            return False
    return True


@lru_cache(maxsize=128)
def _hub_slots(center: Point, radius: float) -> tuple[tuple[int, int, Point], ...]:
    """Only immutable geometry is shared. Occupancy and terrain belong to the live map."""
    return tuple(
        (x, y, point)
        for y in range(floor(center.y - radius), ceil(center.y + radius))
        for x in range(floor(center.x - radius), ceil(center.x + radius))
        if (point := Point(x + 0.5, y + 0.5)).distance_to(center) <= radius
    )


def service_area(simulation: Simulation, building: Entity) -> tuple[Point, ...]:
    """Share static goals until a building changes. Never cache mobile occupancy."""
    cached = simulation._service_areas.get(building.entity_id)
    if cached is None:
        cached = _service_area(simulation, building)
        simulation._service_areas[building.entity_id] = cached
    return cached


def _service_area(simulation: Simulation, building: Entity) -> tuple[Point, ...]:
    blocked = simulation._building_cells()
    if building.kind is EntityKind.REPAIR_HUB:
        mask = simulation._routes.obstacle_mask(blocked)
        height, width = mask.shape
        return tuple(
            point
            for x, y, point in _hub_slots(
                building.selection_position, building.profile.repair_range
            )
            if 0 <= x < width and 0 <= y < height and not mask[y, x]
        )
    return tuple(
        point
        for point in simulation._interaction_points(building)
        if simulation.game_map.is_passable(point)
        and simulation.game_map.cell_for(point) not in blocked
    )


def select_repair_destinations(
    simulation: Simulation, entity_ids: tuple[str, ...]
) -> dict[str, str]:
    """Enroll a repair group without computing paths that dispatch would discard.

    Prefer the nearest reachable hub, then factory/command center. Share source
    geometry and connectivity across the whole command; space and actual routes
    are handled by the ordinary budgeted travel phase, including full-source waits.
    """
    priorities = {EntityKind.REPAIR_HUB: 0, EntityKind.FACTORY: 1, EntityKind.COMMAND_CENTER: 2}
    sources: dict[str, list[Entity]] = {}
    for building in simulation.entities.values():
        if building.is_complete and building.kind in priorities:
            sources.setdefault(building.owner_id, []).append(building)
    blocked = simulation._building_cells()
    result: dict[str, str] = {}
    for key in entity_ids:
        entity = simulation.entities[key]
        ranked = sorted(
            sources.get(entity.owner_id, ()),
            key=lambda building: (
                priorities[building.kind],
                entity.position.distance_to(building.selection_position),
                building.entity_id,
            ),
        )
        for building in ranked:
            if simulation._routes.can_reach_any(
                entity.position, service_area(simulation, building), blocked
            ):
                result[key] = building.entity_id
                break
        else:
            raise PathfindingError("NO_REPAIR_DESTINATION")
    return result


def _slot_available(simulation: Simulation, entity: Entity) -> Callable[[Point], bool]:
    """Check transient reservations and live bodies only for requested slots."""
    own_radius = collision_radius(entity.kind)
    reserved = [
        (other.move_target, collision_radius(other.kind))
        for automation in simulation._live_jobs(AutomationKind.REPAIR_AND_RETURN)
        if isinstance(automation.parameters, RepairParameters)
        for key, phase in automation.parameters.phases.items()
        if phase is RepairPhase.TRAVELING
        and key != entity.entity_id
        and (other := simulation.entities.get(key)) is not None
        and other.move_target is not None
        and simulation.assignments.get(key) == automation.automation_id
    ]

    def available(point: Point) -> bool:
        return repair_position_clear(simulation, entity, point) and all(
            point.distance_to(target) >= own_radius + radius for target, radius in reserved
        )

    return available


def service_points(simulation: Simulation, entity: Entity, building: Entity) -> tuple[Point, ...]:
    """Current and available service positions in deterministic order."""
    points = tuple(filter(_slot_available(simulation, entity), service_area(simulation, building)))
    if in_service_range(simulation, entity, building) and repair_position_clear(
        simulation, entity, entity.position
    ):
        return (entity.position, *points)
    return points


def service_route(
    simulation: Simulation, entity: Entity, building: Entity
) -> tuple[Point, PathResult]:
    if in_service_range(simulation, entity, building) and repair_position_clear(
        simulation, entity, entity.position
    ):
        return entity.position, PathResult((simulation.game_map.cell_for(entity.position),), (), 0)
    area = service_area(simulation, building)
    # Search the same static service area for every traveler. Do not certify
    # hundreds of unrelated cells once the preferred approach is available.
    available = _slot_available(simulation, entity)
    first = next((i for i, point in enumerate(area) if available(point)), None)
    if first is None:
        raise PathfindingError("NO_REPAIR_SPACE")
    goal, path = simulation._routes.shared_path_to_any(
        entity.position, area, simulation._building_cells()
    )
    if goal == area[first] or available(goal):
        return goal, path
    ordered = sorted(area[first:], key=lambda point: (point.distance_to(goal), point.y, point.x))
    for point in ordered:
        if point == goal or (point != area[first] and not available(point)):
            continue
        extension = simulation._routes.segment_path(
            goal, point, simulation._building_cells(), maximum_cost=inf
        )
        if extension is not None:
            return point, PathResult(
                path.cells + extension.cells[1:],
                path.waypoints + extension.waypoints,
                path.cost + extension.cost,
            )
    raise PathfindingError("NO_REPAIR_SPACE")
