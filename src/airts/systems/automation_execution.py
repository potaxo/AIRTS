"""Deterministic patrol, defense, reinforcement, and repair execution."""

from __future__ import annotations

from dataclasses import dataclass, field
from math import floor, hypot
from typing import TYPE_CHECKING

import airts._native as _native
from airts.contracts.automations import (
    AUTO_REPAIR_HEALTH_THRESHOLD,
    Automation,
    AutomationKind,
    AutomationStatus,
    DefendParameters,
    PatrolParameters,
    RepairPhase,
    reinforcement_parameters,
    repair_parameters,
    target_center,
)
from airts.contracts.automations import defend_parameters as _defend_parameters
from airts.contracts.automations import patrol_parameters as _patrol_parameters
from airts.contracts.commands import CreateRepairAndReturnCommand
from airts.contracts.events import EventType
from airts.contracts.spatial import (
    Point,
    PointTarget,
    SpatialTarget,
    distance_to_target,
)
from airts.navigation.collision.geometry import collision_radius
from airts.navigation.pathfinding import PathfindingError
from airts.navigation.spatial_index import SpatialIndex
from airts.systems import automation_assignments, automation_lifecycle, automation_runtime, movement
from airts.systems.repair_positions import in_service_range, repair_position_clear
from airts.world.entities import Entity, UnitState
from airts.world.units.catalog import EntityKind
from airts.world.units.schema import EntityCategory

if TYPE_CHECKING:
    from airts.simulation import Simulation


PATROL_STALL_TICKS = 12


@dataclass(slots=True)
class AutomationQueries:
    """Derived queries shared only within one position-stable automation pass."""

    enemy_indexes: dict[str, SpatialIndex | None] = field(default_factory=dict)
    patrol_enemies: dict[str, dict[str, Point]] = field(default_factory=dict)
    damaged_buildings: dict[str, dict[str, Point]] = field(default_factory=dict)
    source_indexes: dict[tuple[str, bool], SpatialIndex] = field(default_factory=dict)
    patrol_indexes: dict[tuple[str, SpatialTarget, bool], tuple[dict[str, Point], SpatialIndex]] = (
        field(default_factory=dict)
    )

    def invalidate_repair_targets(self) -> None:
        """Construction can complete/heal a building without changing membership."""
        self.damaged_buildings.clear()
        for key in tuple(self.source_indexes):
            if key[1]:
                del self.source_indexes[key]
        for patrol_key in tuple(self.patrol_indexes):
            if patrol_key[2]:
                del self.patrol_indexes[patrol_key]

    def patrol_index(
        self, simulation: Simulation, owner: str, target: SpatialTarget, *, repair: bool = False
    ) -> tuple[dict[str, Point], SpatialIndex]:
        key = owner, target, repair
        cached = self.patrol_indexes.get(key)
        if cached is not None:
            return cached
        if isinstance(target, PointTarget):
            center = target.point
            radius = target.radius
            left, right = center.x - radius, center.x + radius
            top, bottom = center.y - radius, center.y + radius
        else:
            left = min(point.x for point in target.points)
            right = max(point.x for point in target.points)
            top = min(point.y for point in target.points)
            bottom = max(point.y for point in target.points)
            center = Point((left + right) / 2, (top + bottom) / 2)
            radius = hypot(right - left, bottom - top) / 2
        margin = simulation.PATROL_PURSUIT_RADIUS + 1e-9
        snapshots = self.damaged_buildings if repair else self.patrol_enemies
        points = snapshots.get(owner)
        if points is None:
            # The center of a building is in its occupied footprint. A narrow
            # route should not require indexing the entire opposing army.
            bounds = (
                floor(left - margin),
                floor(top - margin),
                floor(right + margin) + 1,
                floor(bottom + margin) + 1,
            )
            local = (bounds[2] - bounds[0]) * (bounds[3] - bounds[1]) < len(simulation.entities)
            keys = (
                simulation.occupancy.occupants_in(*bounds) if local else simulation.entities.keys()
            )
            points = {}
            for unit_id in keys:
                entity = simulation.entities[unit_id]
                if (
                    entity.owner_id == owner
                    and entity.category is EntityCategory.BUILDING
                    and entity.is_complete
                    and entity.health < entity.kind.profile.max_health
                    if repair
                    else simulation.are_hostile(entity.owner_id, owner)
                ):
                    points[unit_id] = entity.selection_position
            if not local:
                snapshots[owner] = points
                self.source_indexes[owner, repair] = SpatialIndex(points)
        source = self.source_indexes.get((owner, repair))
        candidates = source.nearby(center, radius + margin) if source is not None else points.keys()
        eligible = {
            key: points[key]
            for key in candidates
            if distance_to_target(points[key], target) <= simulation.PATROL_PURSUIT_RADIUS
        }
        cached = eligible, SpatialIndex(eligible)
        self.patrol_indexes[key] = cached
        return cached


def scheduled_entity_ids(simulation: Simulation, automation: Automation) -> tuple[str, ...]:
    """Rotate deterministic work order so deferred large groups make fair progress."""

    entity_ids = automation.entity_ids
    if not entity_ids:
        return ()
    stable_offset = sum(ord(character) for character in automation.automation_id)
    turn = simulation.tick
    if (
        automation.kind is AutomationKind.PATROL
        and len(entity_ids) > simulation.AUTOMATION_ROUTE_BUDGET
    ):
        # Advance a dispatch batch per tick, shifting by one after each rotation.
        stride = simulation.AUTOMATION_ROUTE_BUDGET
        turn = turn * stride + turn * stride // len(entity_ids)
    offset = (turn + stable_offset) % len(entity_ids)
    return tuple(entity_ids[offset:] + entity_ids[:offset])


def drive_auto_repair(simulation: Simulation, automation: Automation) -> None:
    parameters = automation.parameters
    assert isinstance(parameters, PatrolParameters | DefendParameters)
    if not parameters.auto_repair or simulation.tick % simulation.TICKS_PER_SECOND != 1:
        return
    allowance = simulation._routes.automation_allowance(simulation.AUTOMATION_ROUTE_BUDGET)
    for entity_id in scheduled_entity_ids(simulation, automation):
        if simulation.assignments.get(entity_id) != automation.automation_id:
            continue
        entity = simulation.entities[entity_id]
        if entity.health >= entity.kind.profile.max_health * AUTO_REPAIR_HEALTH_THRESHOLD:
            continue
        if not allowance.claim():
            break
        simulation._execute_command(
            CreateRepairAndReturnCommand(
                (entity_id,),
                health_threshold=AUTO_REPAIR_HEALTH_THRESHOLD,
                owner_id=automation.owner_id,
                original_instruction=f"Auto repair for {automation.automation_id}",
            ),
            record=False,
        )


def drive_reinforcement(simulation: Simulation, automation: Automation) -> None:
    parameters = reinforcement_parameters(automation)
    target = simulation.automations.get(parameters.target_automation_id)
    if target is None or target.status.terminal:
        automation_lifecycle.transition(
            simulation, automation, AutomationStatus.FAILED, "TARGET_AUTOMATION_UNAVAILABLE"
        )
        return
    if len(target.entity_ids) >= parameters.minimum_units:
        automation_lifecycle.transition(
            simulation, automation, AutomationStatus.COMPLETED, "MINIMUM_FORCE_REACHED"
        )
        return
    transferred: list[str] = []
    for entity_id in parameters.candidate_entity_ids:
        if entity_id in target.entity_ids or entity_id not in simulation.entities:
            continue
        if not automation_lifecycle.claim_wins(simulation, target, entity_id):
            continue
        automation_assignments.assign(simulation, entity_id, target)
        target.entity_ids.append(entity_id)
        automation_runtime.initialize_runtime_entity(simulation, target, entity_id)
        parameters.transferred_entity_ids.append(entity_id)
        transferred.append(entity_id)
        if len(target.entity_ids) >= parameters.minimum_units:
            break
    if transferred and isinstance(target.parameters, PatrolParameters):
        target.parameters.waypoint_indices.update(
            automation_runtime.initial_patrol_indices(
                simulation, target.parameters, tuple(transferred), group_size=len(target.entity_ids)
            )
        )
    if len(target.entity_ids) >= parameters.minimum_units:
        if target.status is AutomationStatus.WAITING:
            automation_lifecycle.transition(
                simulation, target, AutomationStatus.ACTIVE, "REINFORCED"
            )
        automation_lifecycle.transition(
            simulation, automation, AutomationStatus.COMPLETED, "MINIMUM_FORCE_REACHED"
        )
    elif not transferred and automation.status is AutomationStatus.ACTIVE:
        automation_lifecycle.transition(
            simulation, automation, AutomationStatus.WAITING, "NO_ELIGIBLE_UNITS"
        )
    elif transferred and automation.status is AutomationStatus.WAITING:
        automation_lifecycle.transition(
            simulation, automation, AutomationStatus.ACTIVE, "UNITS_AVAILABLE"
        )


def drive_repair(simulation: Simulation, automation: Automation) -> None:
    parameters = repair_parameters(automation)
    allowance = simulation._routes.automation_allowance(simulation.AUTOMATION_ROUTE_BUDGET)
    for entity_id in scheduled_entity_ids(simulation, automation):
        if simulation.assignments.get(entity_id) != automation.automation_id:
            continue
        phase = parameters.phases[entity_id]
        entity = simulation.entities[entity_id]
        if phase is RepairPhase.TRAVELING:
            building = simulation.entities.get(parameters.destinations[entity_id])
            if building is None:
                automation_lifecycle.transition(
                    simulation, automation, AutomationStatus.FAILED, "REPAIR_SOURCE_REMOVED"
                )
                automation_assignments.release_automation(
                    simulation, automation, clear_suspended=True
                )
                return
            if entity.health >= entity.kind.profile.max_health:
                entity.path.clear()
                entity.move_target = None
                movement.reset_movement_liveness(entity)
                parameters.phases[entity_id] = RepairPhase.RETURNING
                continue
            in_range = in_service_range(simulation, entity, building)
            clear = (
                repair_position_clear(simulation, entity, entity.position) if in_range else False
            )
            if in_range and clear:
                entity.path.clear()
                entity.move_target = None
                movement.reset_movement_liveness(entity)
                parameters.phases[entity_id] = RepairPhase.REPAIRING
                entity.state = UnitState.REPAIRING
                if automation.status is AutomationStatus.WAITING:
                    automation_lifecycle.transition(
                        simulation, automation, AutomationStatus.ACTIVE, "REPAIR_SPACE_AVAILABLE"
                    )
                continue
            if (
                entity.path
                and not in_range
                and entity.no_progress_ticks < simulation.TICKS_PER_SECOND
            ):
                continue
            if not allowance.claim():
                continue
            entity.path.clear()
            entity.move_target = None
            movement.reset_movement_liveness(entity)
            try:
                destination, point, path = simulation._nearest_repair_destination(
                    entity, building.entity_id
                )
            except PathfindingError:
                try:
                    destination, point, path = simulation._nearest_repair_destination(entity)
                except PathfindingError:
                    entity.state = UnitState.WAITING
                    if automation.status is AutomationStatus.ACTIVE:
                        automation_lifecycle.transition(
                            simulation, automation, AutomationStatus.WAITING, "NO_REPAIR_SPACE"
                        )
                    continue
            parameters.destinations[entity_id] = destination
            if automation.status is AutomationStatus.WAITING:
                automation_lifecycle.transition(
                    simulation, automation, AutomationStatus.ACTIVE, "REPAIR_SPACE_AVAILABLE"
                )
            movement.start_path(
                simulation, entity, point, path, automation.automation_id, UnitState.RETURNING
            )
        elif phase is RepairPhase.REPAIRING:
            if entity.path:
                continue
            building = simulation.entities.get(parameters.destinations[entity_id])
            if building is None:
                automation_lifecycle.transition(
                    simulation, automation, AutomationStatus.FAILED, "REPAIR_SOURCE_REMOVED"
                )
                automation_assignments.release_automation(
                    simulation, automation, clear_suspended=True
                )
                return
            if not in_service_range(simulation, entity, building) or not repair_position_clear(
                simulation, entity, entity.position
            ):
                parameters.phases[entity_id] = RepairPhase.TRAVELING
                continue
            if entity.health < entity.kind.profile.max_health:
                if entity.state is not UnitState.REPAIRING:
                    entity.state = UnitState.REPAIRING
                    simulation.events.record(
                        simulation.tick,
                        EventType.REPAIR_STARTED,
                        entity_id,
                        automation_id=automation.automation_id,
                        destination_id=parameters.destinations[entity_id],
                    )
                if building.kind is not EntityKind.REPAIR_HUB:
                    entity.health = min(
                        entity.kind.profile.max_health,
                        entity.health + parameters.repair_rate,
                    )
            if entity.health >= entity.kind.profile.max_health:
                parameters.phases[entity_id] = RepairPhase.RETURNING
                simulation.events.record(
                    simulation.tick,
                    EventType.REPAIR_COMPLETED,
                    entity_id,
                    automation_id=automation.automation_id,
                )
        elif phase is RepairPhase.RETURNING:
            resume_id = simulation.suspended_assignments.get(
                entity_id
            ) or parameters.resume_automation_ids.get(entity_id)
            if resume_id is not None:
                automation_assignments.resume_suspended_assignment(
                    simulation, automation, entity_id
                )
                parameters.phases[entity_id] = RepairPhase.DONE
                continue
            return_position = parameters.return_positions[entity_id]
            if entity.path or entity.move_target is not None:
                continue
            if entity.position.distance_to(return_position) <= 0.05:
                automation_assignments.resume_suspended_assignment(
                    simulation, automation, entity_id
                )
                parameters.phases[entity_id] = RepairPhase.DONE
                continue
            if not allowance.claim():
                continue
            try:
                path = simulation._routes.shared_path(
                    entity.position,
                    return_position,
                    simulation._building_cells(),
                )
            except PathfindingError as error:
                automation_lifecycle.transition(
                    simulation, automation, AutomationStatus.BLOCKED, str(error)
                )
                return
            movement.start_path(
                simulation,
                entity,
                return_position,
                path,
                automation.automation_id,
                UnitState.RETURNING,
            )
    if all(phase is RepairPhase.DONE for phase in parameters.phases.values()):
        automation_lifecycle.transition(
            simulation, automation, AutomationStatus.COMPLETED, "ALL_UNITS_REPAIRED"
        )


def interrupt_patrol(entity: Entity, parameters: PatrolParameters) -> None:
    # Dispatch advances the cursor. Rewind once to resume the interrupted leg.
    if entity.path or entity.move_target is not None:
        parameters.waypoint_indices[entity.entity_id] = (
            parameters.waypoint_indices[entity.entity_id] - 1
        ) % len(parameters.waypoints)
    entity.clear_recovery_request()
    entity.path.clear()
    entity.move_target = None
    entity.attack_target_id = None
    movement.reset_movement_liveness(entity)


def _patrol_approach_is_crowded(simulation: Simulation, entity: Entity) -> bool:
    if entity.contact_wait_ticks:
        return True
    # A unit can drift sideways in a crowd without reporting a fully blocked step.
    if entity.no_progress_ticks < 2 * PATROL_STALL_TICKS:
        return False
    x, y = simulation.game_map.cell_for(entity.position)
    return any(
        key != entity.entity_id
        and simulation.entities[key].is_movable
        and entity.position.distance_to(simulation.entities[key].position) <= 1.5
        for key in simulation.occupancy.occupants_in(x - 2, y - 2, x + 3, y + 3)
    )


def drive_patrol(
    simulation: Simulation,
    automation: Automation,
    queries: AutomationQueries,
) -> None:
    parameters = _patrol_parameters(automation)
    eligible, enemy_index = queries.patrol_index(simulation, automation.owner_id, parameters.target)
    radius, ordered = _native.patrol_roster(
        simulation.entities,
        automation.entity_ids,
        {kind: collision_radius(kind) for kind in EntityKind},
        frozenset(kind for kind in EntityKind if kind.profile.can_repair),
        UnitState.PATROLLING,
        bool(eligible),
    )
    responding = (
        tuple(
            key
            for key in ordered
            if simulation.entities[key].kind.profile.attack_damage > 0
            and not simulation.entities[key].pursue_target
        )
        if eligible
        else ()
    )
    targets = dict(
        zip(
            responding,
            enemy_index.nearest_many(
                tuple(
                    (simulation.entities[key].position, simulation.entities[key].vision_range)
                    for key in responding
                )
            ),
            strict=True,
        )
    )
    builders = tuple(
        key
        for key in ordered
        if simulation.entities[key].profile.movable and simulation.entities[key].profile.can_repair
    )
    if builders:
        damaged, repair_index = queries.patrol_index(
            simulation, automation.owner_id, parameters.target, repair=True
        )
    else:
        damaged, repair_index = {}, None
    repair_targets = (
        dict(
            zip(
                builders,
                repair_index.nearest_many(
                    tuple(
                        (simulation.entities[key].position, simulation.entities[key].vision_range)
                        for key in builders
                    )
                ),
                strict=True,
            )
        )
        if repair_index is not None
        else {}
    )
    # Responses must run for every member, even after the routing budget is exhausted.
    for key in ordered:
        if simulation.assignments.get(key) != automation.automation_id:
            continue
        entity = simulation.entities[key]
        if entity.profile.movable and entity.profile.can_repair:
            current = simulation.entities.get(entity.repair_target_id or "")
            if current is not None and current.entity_id in damaged:
                continue
            if entity.repair_target_id is not None:
                entity.repair_target_id = None
                entity.path.clear()
                entity.move_target = None
                movement.reset_movement_liveness(entity)
            target_id = repair_targets.get(key)
            if target_id is not None:
                interrupt_patrol(entity, parameters)
                entity.repair_target_id = target_id
                entity.state = UnitState.REPAIRING
                simulation.events.record(
                    simulation.tick,
                    EventType.REPAIR_STARTED,
                    target_id,
                    automation_id=automation.automation_id,
                    destination_id=key,
                )
                continue
        elif entity.kind.profile.attack_damage > 0:
            current = simulation.entities.get(entity.attack_target_id or "")
            if entity.pursue_target:
                if current is not None and current.entity_id in eligible:
                    continue
                entity.pursue_target = False
                entity.attack_target_id = None
                entity.path.clear()
                entity.move_target = None
                movement.reset_movement_liveness(entity)
                simulation.events.record(
                    simulation.tick,
                    EventType.PATROL_RETURNED,
                    key,
                    automation_id=automation.automation_id,
                )
                # Resume the route before considering another engagement.
                entity.state = UnitState.PATROLLING
                continue
            target_id = targets.get(key)
            if target_id is not None:
                interrupt_patrol(entity, parameters)
                entity.attack_target_id = target_id
                entity.pursue_target = True
                entity.state = UnitState.ATTACKING
                simulation.events.record(
                    simulation.tick,
                    EventType.PATROL_ENGAGED,
                    key,
                    automation_id=automation.automation_id,
                    target_id=target_id,
                )
                continue
        entity.state = UnitState.PATROLLING
    waypoints = parameters.waypoints
    areas = parameters.arrival_areas(radius, len(automation.entity_ids), simulation.game_map)
    waypoint_count = len(waypoints)
    lanes = parameters.uses_lanes(len(automation.entity_ids))
    blocked = simulation._building_cells()
    allowance = simulation._routes.automation_allowance(simulation.AUTOMATION_ROUTE_BUDGET)
    scheduled = scheduled_entity_ids(simulation, automation)
    pending: list[str] | tuple[str, ...] = scheduled
    arrivals: set[str] = set()
    if lanes:
        pending, arrivals = _native.patrol_turns(
            simulation.entities,
            scheduled,
            waypoints,
            parameters.waypoint_indices,
            areas[0].radius,
            PATROL_STALL_TICKS,
        )
    for key in pending:
        if simulation.assignments.get(key) != automation.automation_id:
            continue
        entity = simulation.entities[key]
        if entity.pursue_target or entity.repair_target_id is not None:
            continue
        waypoint_index = parameters.waypoint_indices[key]
        skipped_index = None
        recovering = False
        if entity.path:
            previous_index = (waypoint_index - 1) % waypoint_count
            area = areas[previous_index]
            distance = entity.position.distance_to(waypoints[previous_index])
            approach = area.approach
            if key in arrivals or (
                not lanes
                and distance <= area.radius + 1e-9
                and (
                    approach is None
                    or approach.contains(entity.position)
                    or (
                        not parameters.follows_rectangle_corners
                        and entity.move_target is not None
                        and not approach.contains(entity.move_target)
                    )
                )
            ):
                entity.path.clear()
                entity.move_target = None
                movement.reset_movement_liveness(entity)
                simulation._movement_blocked.discard(key)
                simulation.events.record(
                    simulation.tick,
                    EventType.MOVEMENT_COMPLETED,
                    key,
                    position=[entity.position.x, entity.position.y],
                )
            elif entity.no_progress_ticks >= PATROL_STALL_TICKS:
                # Overlapping corner disks can cover the whole loop. Skip only
                # near the assigned lane end, or a queue can rotate in place.
                crowded = (
                    waypoint_count > 1
                    and distance <= 2 * area.radius
                    and (
                        not lanes
                        or entity.move_target is None
                        or entity.position.distance_to(entity.move_target) <= area.radius * 0.9
                    )
                    and _patrol_approach_is_crowded(simulation, entity)
                )
                recovery_due = (
                    entity.no_progress_ticks >= simulation.NO_PROGRESS_YIELD_TICKS
                    and entity.route_ticks % simulation.NO_PROGRESS_YIELD_TICKS == 0
                )
                if not crowded and not recovery_due:
                    continue
                body_radius = collision_radius(entity.kind)
                if crowded and simulation._routes.disc_segment(
                    entity.position, entity.move_target or entity.path[-1], blocked, body_radius
                ):
                    skipped_index = previous_index
                elif recovery_due and not simulation._routes.disc_segment(
                    entity.position, entity.path[0], blocked, body_radius
                ):
                    # Rejoin the same approach through its shared field, under patrol admission.
                    waypoint_index = previous_index
                    recovering = True
                else:
                    continue
            else:
                continue
        if waypoint_count == 1 and entity.position.distance_to(waypoints[0]) <= areas[0].radius:
            continue
        if not allowance.claim():
            break
        if recovering:
            simulation._movement_replan_count += 1
        try:
            target, path = movement.patrol_leg_path(
                simulation,
                entity,
                parameters,
                waypoint_index,
                areas[waypoint_index],
                radius,
                blocked,
                lanes=lanes,
            )
        except PathfindingError as error:
            automation_lifecycle.transition(
                simulation, automation, AutomationStatus.BLOCKED, str(error)
            )
            return
        if recovering and entity.move_target == target and tuple(entity.path) == path.waypoints:
            continue
        if skipped_index is not None:
            simulation.events.record(
                simulation.tick,
                EventType.MOVEMENT_BLOCKED,
                key,
                reason=(
                    "PATROL_CORNER_CONGESTED"
                    if parameters.follows_rectangle_corners
                    else "PATROL_WAYPOINT_CONGESTED"
                ),
                automation_id=automation.automation_id,
                waypoint_index=skipped_index,
                position=[entity.position.x, entity.position.y],
            )
        parameters.waypoint_indices[key] = (waypoint_index + 1) % waypoint_count
        movement.start_path(
            simulation, entity, target, path, automation.automation_id, UnitState.PATROLLING
        )


def drive_defend(
    simulation: Simulation,
    automation: Automation,
    queries: AutomationQueries,
) -> None:
    parameters = _defend_parameters(automation)
    allowance = simulation._routes.automation_allowance(
        simulation.GATHERING_PATH_BUDGET
        if parameters.gathering_point
        else simulation.AUTOMATION_ROUTE_BUDGET
    )
    responding, hits, pending = _native.defense_rows(
        simulation.entities,
        simulation.assignments,
        automation.entity_ids,
        automation.automation_id,
        parameters.stations,
        UnitState.DEFENDING,
        simulation.DEFEND_RESPONSE_RADIUS,
        simulation.DEFEND_STATION_TOLERANCE,
    )
    enemy_ids: dict[str, str | None] = {}
    if responding:
        # A small defensive perimeter only needs occupants of cells touching its
        # query disks. Wide fronts share the full index for this automation pass.
        owner = automation.owner_id
        radius = simulation.DEFEND_RESPONSE_RADIUS
        stations = [parameters.stations[key] for key in responding]
        enemy_index = queries.enemy_indexes.get(owner)
        if owner not in queries.enemy_indexes:
            left = floor(min(p.x for p in stations) - radius)
            right = floor(max(p.x for p in stations) + radius) + 1
            top = floor(min(p.y for p in stations) - radius)
            bottom = floor(max(p.y for p in stations) + radius) + 1
            local = (right - left) * (bottom - top) < len(simulation.entities)
            candidates = (
                simulation.occupancy.occupants_in(left, top, right, bottom)
                if local
                else simulation.entities.keys()
            )
            enemies = {
                key: e.position
                for key in candidates
                if simulation.are_hostile((e := simulation.entities[key]).owner_id, owner)
            }
            enemy_index = SpatialIndex(enemies) if enemies else None
            if not local:
                queries.enemy_indexes[owner] = enemy_index
        if enemy_index is not None:
            enemy_ids.update(
                zip(
                    responding,
                    enemy_index.nearest_many(tuple((p, radius) for p in stations)),
                    strict=True,
                )
            )
        attacked = {
            e.entity_id: e.position
            for key in hits
            if (e := simulation.entities[key]).last_attacker_id is not None
            and (attacker := simulation.entities.get(e.last_attacker_id)) is not None
            and simulation.are_hostile(attacker.owner_id, owner)
            and e.last_attacked_tick is not None
            and simulation.tick - e.last_attacked_tick <= simulation.DEFEND_ATTACK_MEMORY_TICKS
        }
        if attacked:
            victims = SpatialIndex(attacked).nearest_many(
                tuple(
                    (simulation.entities[key].position, simulation.DEFEND_RESPONSE_RADIUS * 2)
                    for key in responding
                )
            )
            for key, victim in zip(responding, victims, strict=True):
                if victim is not None:
                    enemy_ids[key] = simulation.entities[victim].last_attacker_id
        else:
            for key, enemy in enemy_ids.items():
                entity = simulation.entities[key]
                if (
                    enemy is not None
                    and entity.position.distance_to(simulation.entities[enemy].position)
                    <= entity.kind.profile.attack_range
                ):
                    enemy_ids[key] = None
    # Dispatch front ranks first so early arrivals do not seal off deeper stations.
    pending.update(key for key, enemy in enemy_ids.items() if enemy is not None)
    station_distances = {
        key: simulation.entities[key].position.distance_to(parameters.stations[key])
        for key in pending
    }
    ordered = sorted(pending, key=lambda key: (station_distances[key], key))
    destinations: dict[str, Point] = {}
    for key in ordered:
        entity = simulation.entities[key]
        station = parameters.stations[key]
        station_distance = station_distances[key]
        enemy_id = enemy_ids.get(key)
        current = simulation.entities.get(entity.attack_target_id or "")
        if (
            entity.pursue_target
            and current is not None
            and current.position.distance_to(station) <= simulation.DEFEND_PURSUIT_RADIUS
        ):
            continue
        if enemy_id is not None:
            if not entity.pursue_target or entity.attack_target_id != enemy_id:
                entity.clear_recovery_request()
                entity.path.clear()
                entity.move_target = None
                entity.attack_target_id = enemy_id
                entity.pursue_target = True
                entity.state = UnitState.ATTACKING
                simulation.events.record(
                    simulation.tick,
                    EventType.DEFEND_ENGAGED,
                    key,
                    automation_id=automation.automation_id,
                    target_id=enemy_id,
                )
            continue
        if entity.pursue_target:
            entity.pursue_target = False
            entity.attack_target_id = None
            entity.path.clear()
            entity.move_target = None
            simulation.events.record(
                simulation.tick,
                EventType.DEFEND_RETURNED,
                key,
                automation_id=automation.automation_id,
            )
        if entity.path:
            continue
        entity.state = UnitState.DEFENDING
        tolerance = simulation.DEFEND_STATION_TOLERANCE
        if station_distance <= tolerance:
            entity.defend_arrived = True
            continue
        if not allowance.claim():
            continue
        destinations[key] = station
    if destinations:
        buildings = simulation._building_cells()
        if parameters.deployment_slots:
            anchor = next(
                (
                    p
                    for p in parameters.deployment_slots
                    if simulation.game_map.cell_for(p) not in buildings
                ),
                None,
            )
        else:
            center = target_center(parameters.target)
            anchor = min(
                (
                    p
                    for p in parameters.stations.values()
                    if simulation.game_map.cell_for(p) not in buildings
                ),
                key=lambda p: (p.distance_to(center), p.y, p.x),
                default=None,
            )
        try:
            paths = movement.plan_group_paths(
                simulation, tuple(destinations), destinations, shared_goal=anchor
            )
        except PathfindingError as error:
            automation_lifecycle.transition(
                simulation, automation, AutomationStatus.BLOCKED, str(error)
            )
            return
        for key, station in destinations.items():
            movement.start_path(
                simulation,
                simulation.entities[key],
                station,
                paths[key],
                automation.automation_id,
                UnitState.DEFENDING,
            )
