"""One deterministic local movement controller for every group size."""

from __future__ import annotations

from math import floor, hypot
from struct import Struct
from typing import TYPE_CHECKING

import numpy as np

import airts._native as _native
from airts.contracts.automations import (
    DefendParameters,
    PatrolArrival,
    PatrolParameters,
)
from airts.contracts.events import EventType
from airts.contracts.spatial import HalfPlane, Point, PolylineTarget
from airts.navigation.collision.geometry import collision_radius
from airts.navigation.collision.neighbor_cache import ContactNeighborWorkspace
from airts.navigation.collision.solver import ContactScratch, advance_positions
from airts.navigation.pathfinding import (
    LOOKAHEAD_WAYPOINT_LIMIT,
    PathfindingError,
    PathResult,
    RouteAllowance,
    passable_segment_cells,
)
from airts.systems import formations
from airts.systems.assignment_state import state_for_assignment
from airts.world._numeric import (
    DENSE_QUERY_MIN_ROWS,
    BoolArray,
    FloatArray,
    IntArray,
    compile_numeric,
    point_coordinates,
)
from airts.world.entities import Entity, OrderKind, UnitState
from airts.world.map import Cell
from airts.world.units.catalog import EntityKind

if TYPE_CHECKING:
    from airts.simulation import Simulation


# All bodies supply position, real waypoint, goal, routed/stalled/pressure and
# an override flag. Only Hold and arrived defenders supply the optional tail:
# steering, recovery steering, recovery goal, strong/pending/released/tolerance/has goal.
_MOTION_ROW = Struct("=10d")
_RETURN_ROW = Struct("=11d")
_MOVEMENT_RECORD_WIDTH = 21
_CHANGED = 1
_CELL_CHANGED = 2
_OUTSIDE_RECOVERY = 4
_PROGRESSED = 8
_AT_WAYPOINT = 16
_HAS_RECOVERY = 32
_PRESSED = 64
_PRESSURE_CHANGED = 128
_RECOVERY_FINISHED = 256
_RECOVERY_BLOCKED = 512


def move_origins(
    simulation: Simulation, entity_ids: tuple[str, ...], *, continuing: frozenset[str]
) -> dict[str, Point]:
    """Reuse a preceding move goal; target work stays in the current reachable component."""
    origins = {}
    for key in entity_ids:
        entity = simulation.entities[key]
        origins[key] = (
            entity.order_queue[-1].position
            if key in continuing
            and entity.order_queue
            and entity.order_queue[-1].kind is OrderKind.MOVE
            else entity.move_target
            if key in continuing and entity.move_target
            else entity.position
        )
    return origins


class MovementWorkspace:
    """Reusable contiguous inputs/scratch; never saved or fed back as world state."""

    def __init__(self, entities: dict[str, Entity]) -> None:
        self.capacity = 0
        self.floats: dict[str, FloatArray] = {}
        self.booleans: dict[str, BoolArray] = {}
        self.integers: dict[str, IntArray] = {}
        self.bodies: list[Entity] = []
        self.contact_neighbors = ContactNeighborWorkspace()
        self.contact_scratch = ContactScratch()
        self.profiles = {
            kind: (kind.profile.collision_radius, kind.movement_speed, kind.profile.mass)
            for kind in EntityKind
            if kind.profile.movable
        }
        self.records = np.empty((0, _MOVEMENT_RECORD_WIDTH), dtype=np.float64)
        self.tick: int | None = None
        self.ensure(len(entities))
        empty = np.empty((0, 2), dtype=np.float64)
        empty_flags = np.empty(0, dtype=np.bool_)
        _prepare_motion(
            self.records[:0],
            empty,
            empty,
            empty,
            empty,
            np.empty(0),
            empty_flags,
            empty_flags,
            empty_flags,
            empty_flags,
            empty_flags,
            empty_flags,
        )
        _movement_feedback(
            np.empty((0, _MOVEMENT_RECORD_WIDTH)),
            empty,
            np.empty(0, dtype=np.bool_),
            np.empty(0, dtype=np.int64),
            np.empty(0, dtype=np.int64),
            np.empty(0, dtype=np.int64),
            1,
            1,
            0.0,
        )

    def ensure(self, count: int) -> None:
        if count <= self.capacity:
            return
        self.capacity = max(count, 128, self.capacity * 2)
        self.records = np.empty((self.capacity, _MOVEMENT_RECORD_WIDTH), dtype=np.float64)
        self.lookahead = np.empty((self.capacity, 7), dtype=np.float64)
        self.waypoints = np.empty((self.capacity * LOOKAHEAD_WAYPOINT_LIMIT, 2), dtype=np.float64)
        self.floats = {
            key: np.empty(
                (self.capacity, 2)
                if key in {"positions", "targets", "goals", "recovery_targets"}
                else self.capacity,
                dtype=np.float64,
            )
            for key in (
                "positions",
                "targets",
                "goals",
                "radii",
                "speeds",
                "masses",
                "recovery_targets",
                "tolerances",
            )
        }
        self.booleans = {
            key: np.empty(self.capacity, dtype=np.bool_)
            for key in (
                "moving",
                "stationary",
                "routed",
                "stalled",
                "recovering",
                "released",
            )
        }
        self.integers = {
            key: np.empty(self.capacity, dtype=np.int64)
            for key in (
                "ticks",
                "status",
                "feedback",
                "feedback_indices",
                "contact_cohorts",
                "order",
            )
        }
        self.integers["work"] = np.empty(4, dtype=np.int64)

    def mobile_rows(
        self, ordered: list[Entity], tick_seconds: float
    ) -> tuple[list[Entity], list[Entity]]:
        """Collect members, physical limits and formation candidates in one pass."""
        n = len(ordered)
        if not n:
            self.bodies = []
            return self.bodies, []
        self.ensure(n)
        self.bodies, candidates = _native.mobile_rows(
            ordered,
            self.profiles,
            tick_seconds,
            self.floats["radii"][:n],
            self.floats["speeds"][:n],
            self.floats["masses"][:n],
        )
        return self.bodies, candidates


@compile_numeric
def _prepare_motion(
    records: FloatArray,
    positions: FloatArray,
    targets: FloatArray,
    goals: FloatArray,
    recovery_targets: FloatArray,
    tolerances: FloatArray,
    moving: BoolArray,
    stationary: BoolArray,
    routed: BoolArray,
    recovering: BoolArray,
    released: BoolArray,
    stalled: BoolArray,
) -> None:
    """Unpack one complete dynamic snapshot into persistent solver inputs in one native pass."""
    for i in range(len(records)):
        for axis in range(2):
            positions[i, axis] = records[i, axis]
            goals[i, axis] = records[i, axis + 4]
        routed[i] = bool(records[i, 6])
        stalled[i] = bool(records[i, 7])
        if records[i, 9]:
            targets[i, 0], targets[i, 1] = records[i, 10], records[i, 11]
            recovery_targets[i, 0], recovery_targets[i, 1] = records[i, 12], records[i, 13]
            moving[i] = bool(records[i, 16])
            recovering[i] = bool(records[i, 17])
            released[i] = bool(records[i, 18])
            tolerances[i] = records[i, 19]
        else:
            targets[i, 0] = recovery_targets[i, 0] = records[i, 2]
            targets[i, 1] = recovery_targets[i, 1] = records[i, 3]
            moving[i] = routed[i]
            recovering[i] = released[i] = False
            tolerances[i] = HOLD_TOLERANCE
        stationary[i] = not moving[i]


@compile_numeric
def _movement_feedback(
    records: FloatArray,
    updated: FloatArray,
    pressure: BoolArray,
    statuses: IntArray,
    feedback: IntArray,
    indices: IntArray,
    width: int,
    height: int,
    minimum_progress: float,
) -> int:
    """Batch numeric feedback; only bodies needing world submission enter the work list.

    All bodies have already participated in the collision solve. Quiet bodies can
    omit Python writeback, while previous pressure, route/recovery intent and solver
    status always retain a submission even when the body did not move. Masks
    and body indices share the compact writeback order.
    """
    count = 0
    for index in range(len(records)):
        x, y = records[index, 0], records[index, 1]
        nx, ny = updated[index, 0], updated[index, 1]
        changed = x != nx or y != ny
        routed = bool(records[index, 6])
        recovery = bool(records[index, 9]) and bool(records[index, 20])
        pressed = pressure[index]
        pressure_changed = records[index, 8] != pressed
        status = statuses[index]
        if not (changed or routed or recovery or pressed or pressure_changed or status):
            continue
        mask = _HAS_RECOVERY if recovery else 0
        if pressed:
            mask |= _PRESSED
        if pressure_changed:
            mask |= _PRESSURE_CHANGED
        if status == 1:
            mask |= _RECOVERY_FINISHED
        elif status == 2:
            mask |= _RECOVERY_BLOCKED
        if changed:
            if not (0 <= nx < width and 0 <= ny < height):
                raise ValueError("movement result outside map")
            mask |= _CHANGED
            if int(x) != int(nx) or int(y) != int(ny):
                mask |= _CELL_CHANGED
        if routed:
            # A weak return can temporarily steer at its current position during
            # contact waiting. Arrival/progress still refer to the actual route.
            tx, ty = records[index, 2], records[index, 3]
            distance = hypot(tx - nx, ty - ny)
            if hypot(tx - x, ty - y) - distance >= minimum_progress:
                mask |= _PROGRESSED
            if distance <= 1e-9:
                mask |= _AT_WAYPOINT
        if (
            recovery
            and hypot(records[index, 14] - nx, records[index, 15] - ny) > records[index, 19]
        ):
            mask |= _OUTSIDE_RECOVERY
        feedback[count] = mask
        indices[count] = index
        count += 1
    return count


def observed_velocity(simulation: Simulation, entity: Entity) -> tuple[float, float]:
    """Read this tick's certified displacement without keeping extra motion history."""

    workspace = simulation._movement_workspace
    if workspace.tick != simulation.tick:
        return 0.0, 0.0
    index = entity._motion_index
    if not 0 <= index < len(workspace.bodies) or workspace.bodies[index] is not entity:
        return 0.0, 0.0
    original = workspace.floats["positions"]
    return (
        (entity.position.x - float(original[index, 0])) / simulation.TICK_SECONDS,
        (entity.position.y - float(original[index, 1])) / simulation.TICK_SECONDS,
    )


def reset_movement_liveness(entity: Entity) -> None:
    entity.progress_target = None
    entity.progress_distance = None
    entity.no_progress_ticks = entity.route_ticks = entity.collision_pressure = 0


def start_path(
    simulation: Simulation,
    entity: Entity,
    target: Point,
    path: PathResult,
    source: str,
    state: UnitState,
) -> None:
    reset_movement_liveness(entity)
    entity.path[:] = path.waypoints
    entity.move_target = target if entity.path else None
    entity.path_cost = path.cost
    entity.state = state if entity.path else state_for_assignment(simulation, entity.entity_id)
    simulation._movement_blocked.discard(entity.entity_id)
    simulation.events.record_path(
        simulation.tick,
        entity.entity_id,
        source=source,
        cost=path.cost,
        cells=path.cells,
    )
    if entity.path:
        simulation.events.record(
            simulation.tick,
            EventType.MOVEMENT_STARTED,
            entity.entity_id,
            source=source,
            target=[target.x, target.y],
        )


def position_clear(
    point: Point,
    radius: float,
    width: int,
    height: int,
    blocked: frozenset[Cell],
    terrain: frozenset[Cell] = frozenset(),
) -> bool:
    if not radius <= point.x <= width - radius or not radius <= point.y <= height - radius:
        return False
    for y in range(floor(point.y - radius), floor(point.y + radius) + 1):
        for x in range(floor(point.x - radius), floor(point.x + radius) + 1):
            cell = x, y
            if cell in blocked or cell in terrain:
                dx = max(x - point.x, 0.0, point.x - x - 1)
                dy = max(y - point.y, 0.0, point.y - y - 1)
                if dx * dx + dy * dy < radius * radius - 1e-12:
                    return False
    return True


def _route_obstacles(
    simulation: Simulation, entity: Entity, blocked: frozenset[Cell]
) -> frozenset[Cell]:
    start = simulation.game_map.cell_for(entity.position)
    end = simulation.game_map.cell_for(entity.move_target or entity.path[-1])
    return blocked - {start, end} if start in blocked or end in blocked else blocked


def _patrol_lane_entry_pending(simulation: Simulation, entity: Entity) -> bool:
    job = simulation.automations.get(simulation.assignments.get(entity.entity_id, ""))
    if (
        job is None
        or not isinstance(job.parameters, PatrolParameters)
        or not isinstance(job.parameters.target, PolylineTarget)
        or job.parameters.uses_corner_quadrants
    ):
        return False
    parameters = job.parameters
    waypoint_index = (parameters.waypoint_indices[entity.entity_id] - 1) % len(parameters.waypoints)
    anchor, previous = (
        parameters.waypoints[waypoint_index],
        parameters.waypoints[waypoint_index - 1],
    )
    dx, dy = anchor.x - previous.x, anchor.y - previous.y

    def lateral(point: Point) -> float:
        return dx * (point.y - anchor.y) - dy * (point.x - anchor.x)

    # A shortcut at the center line cuts through the oncoming queue. Keep
    # the turn until most of the crossing is complete. The common scale
    # factor (leg length) cancels in this comparison.
    end = lateral(entity.path[-1])
    if end < 0:
        return False
    gate = 0.75 * end if parameters.uses_lanes(len(job.entity_ids)) else 0.0
    return lateral(entity.path[0]) >= gate > lateral(entity.position)


HOLD_TOLERANCE = 0.04
CONTACT_WAIT_TICKS = 8
RECOVERY_RETRY_TICKS = 20


def _hold_target(simulation: Simulation, entity: Entity) -> Point:
    anchor = entity.hold_anchor
    if anchor is None or entity.position.distance_to(anchor) <= HOLD_TOLERANCE:
        entity.recovery_path.clear()
        return entity.position
    buildings = simulation._building_cells()
    if (
        entity.recovery_path
        and passable_segment_cells(
            simulation.game_map, entity.position, entity.recovery_path[0], buildings
        )
        is None
    ):
        entity.recovery_path.clear()
    if simulation._routes.disc_segment(
        entity.position,
        anchor,
        buildings,
        collision_radius(entity.kind),
    ):
        entity.recovery_path.clear()
        entity.recovery_blocked_cells = None
        return anchor
    if entity.recovery_blocked_cells == buildings:
        return entity.position
    if not entity.recovery_path and simulation.tick >= entity.recovery_retry_tick:
        if simulation._routes.claim_combat_route():
            simulation._movement_replan_count += 1
            entity.recovery_retry_tick = simulation.tick + RECOVERY_RETRY_TICKS
            try:
                route = simulation._routes.shared_path(entity.position, anchor, buildings)
            except PathfindingError:
                entity.recovery_blocked_cells = buildings
                return entity.position
            entity.recovery_blocked_cells = None
            entity.recovery_path = _endpoint_waypoints(simulation, entity, anchor, route, buildings)
    while (
        entity.recovery_path
        and entity.position.distance_to(entity.recovery_path[0]) <= HOLD_TOLERANCE
    ):
        entity.recovery_path.pop(0)
    return entity.recovery_path[0] if entity.recovery_path else entity.position


def _recovery_goal(simulation: Simulation, entity: Entity) -> tuple[Point | None, float]:
    """Read the business-owned weak return intent without creating a player order."""
    if entity.hold_anchor is not None:
        return entity.hold_anchor, HOLD_TOLERANCE
    if not entity.defend_arrived or entity.state is not UnitState.DEFENDING:
        return None, HOLD_TOLERANCE
    automation = simulation.automations.get(simulation.assignments.get(entity.entity_id, ""))
    if automation is not None and isinstance(automation.parameters, DefendParameters):
        return (
            automation.parameters.stations.get(entity.entity_id),
            simulation.DEFEND_STATION_TOLERANCE,
        )
    return None, HOLD_TOLERANCE


def _advance_waypoints(
    simulation: Simulation, entities: list[Entity], obstacles: frozenset[Cell]
) -> None:
    """Pack starts and route offsets together, leaving endpoint checks to the grid."""
    workspace = simulation._movement_workspace
    count = len(entities)
    queries = workspace.lookahead[:count]
    points = workspace.waypoints[: count * LOOKAHEAD_WAYPOINT_LIMIT]
    eligible, used = _native.lookahead(
        entities,
        simulation._movement_blocked,
        simulation.NO_PROGRESS_YIELD_TICKS,
        UnitState.PATROLLING,
        lambda entity: _patrol_lane_entry_pending(simulation, entity),
        LOOKAHEAD_WAYPOINT_LIMIT,
        workspace.floats["radii"][:count],
        queries,
        points,
    )
    if not eligible:
        return
    visible = simulation._routes.visible_waypoint_rows(
        queries[: len(eligible)], points[:used], obstacles
    )
    _native.trim_waypoints(eligible, visible)


def move_entities(simulation: Simulation, ordered: list[Entity]) -> None:
    workspace = simulation._movement_workspace
    entities, candidates = workspace.mobile_rows(ordered, simulation.TICK_SECONDS)
    if not entities:
        return
    obstacles = simulation._building_cells()
    returning = [
        (entity, target)
        for entity in candidates
        if (target := formations.return_target(entity)) is not None
    ]
    if returning:
        offset = simulation.tick % len(returning)
        for entity, target in returning[offset:] + returning[:offset]:
            if not simulation._routes.claim_combat_route():
                break
            try:
                anchor = entity.formation_goal
                if (
                    anchor is None
                    or not simulation.game_map.is_passable(anchor)
                    or simulation.game_map.cell_for(anchor) in obstacles
                ):
                    anchor = target
                route = plan_group_paths(
                    simulation, (entity.entity_id,), {entity.entity_id: target}, shared_goal=anchor
                )[entity.entity_id]
            except PathfindingError as error:
                if entity.state is not UnitState.WAITING:
                    simulation.events.record(
                        simulation.tick,
                        EventType.PATHFINDING_FAILED,
                        entity.entity_id,
                        operation="formation_return",
                        reason=str(error),
                    )
                entity.state = UnitState.WAITING
                continue
            start_path(simulation, entity, target, route, "formation_return", UnitState.MOVING)
    count = len(entities)
    yield_ticks = simulation.NO_PROGRESS_YIELD_TICKS
    _advance_waypoints(simulation, entities, obstacles)
    data = workspace.records[:count]
    pack_motion, pack_return = _MOTION_ROW.pack_into, _RETURN_ROW.pack_into
    stride = data.strides[0]
    recovery_ticks = workspace.integers["ticks"][:count]
    recovery_ticks.fill(-1)

    def arrive(entity: Entity, reached: bool) -> None:
        if not reached:
            job = simulation.automations.get(simulation.assignments.get(entity.entity_id, ""))
            if job is None or not isinstance(job.parameters, DefendParameters):
                return
        entity.path.pop(0)
        if entity.path:
            entity.progress_target = entity.progress_distance = None
            entity.no_progress_ticks = 0
        else:
            finish_path(simulation, entity)

    def pack_hold(index: int, entity: Entity) -> Point | None:
        point = entity.position
        path = entity.path
        waypoint = path[0] if path else point
        stalled = entity.no_progress_ticks >= yield_ticks
        offset = index * stride
        target = waypoint if path else _hold_target(simulation, entity)
        recovery_goal, recovery_tolerance = _recovery_goal(simulation, entity)
        goal = entity.move_target or (entity.path[-1] if entity.path else recovery_goal or point)
        strong_intent = bool(entity.path) and not (
            entity.defend_arrived and entity.state is UnitState.DEFENDING
        )
        pending_recovery = (
            recovery_goal is not None
            and not strong_intent
            and point.distance_to(recovery_goal) > recovery_tolerance
        )
        if recovery_goal is None or strong_intent:
            entity.clear_recovery_request()
        elif pending_recovery and entity.recovery_request_tick is None:
            entity.recovery_request_tick = simulation.tick
        elif not pending_recovery and entity.recovery_request_tick is not None:
            entity.recovery_released = True
        recovery_target = target
        if (
            pending_recovery
            and entity.hold_anchor is None
            and not entity.path
            and recovery_goal is not None
            and simulation._routes.disc_segment(
                point,
                recovery_goal,
                obstacles,
                collision_radius(entity.kind),
            )
        ):
            # An arrived defender can await its business route allowance while
            # its station remains directly reachable. Dispatch/quiet waiting
            # must not turn that geometric return corridor into a wall.
            recovery_target = recovery_goal
        track = None
        if entity.hold_anchor is not None and not entity.path:
            if pending_recovery:
                track = entity.hold_anchor
            else:
                reset_movement_liveness(entity)
        if entity.recovery_request_tick is not None:
            recovery_ticks[index] = entity.recovery_request_tick
        if not strong_intent and entity.contact_wait_ticks:
            target = point
        pack_motion(
            data,
            offset,
            point.x,
            point.y,
            waypoint.x,
            waypoint.y,
            goal.x,
            goal.y,
            bool(path),
            (strong_intent or pending_recovery) and stalled,
            entity.collision_pressure,
            True,
        )
        pack_return(
            data,
            offset + _MOTION_ROW.size,
            target.x,
            target.y,
            recovery_target.x,
            recovery_target.y,
            recovery_goal.x if recovery_goal is not None else point.x,
            recovery_goal.y if recovery_goal is not None else point.y,
            strong_intent,
            pending_recovery,
            entity.recovery_released,
            recovery_tolerance,
            recovery_goal is not None,
        )
        return track

    has_formation = _native.motion(
        entities,
        data,
        yield_ticks,
        simulation.MIN_PROGRESS_DISTANCE,
        simulation.DEFEND_STATION_TOLERANCE,
        UnitState.DEFENDING,
        arrive,
        pack_hold,
        hypot,
    )
    floats = {key: value[:count] for key, value in workspace.floats.items()}
    booleans = {key: value[:count] for key, value in workspace.booleans.items()}
    integers = {key: value[:count] for key, value in workspace.integers.items()}
    positions, target_data, goals = floats["positions"], floats["targets"], floats["goals"]
    _prepare_motion(
        data,
        positions,
        target_data,
        goals,
        floats["recovery_targets"],
        floats["tolerances"],
        booleans["moving"],
        booleans["stationary"],
        booleans["routed"],
        booleans["recovering"],
        booleans["released"],
        booleans["stalled"],
    )
    radii, speeds = floats["radii"], floats["speeds"]
    # Sample original centers in one batch; the solver shares this cap for all motion.
    speeds /= simulation._routes.movement_costs_at(positions)
    contact_cohorts = integers["contact_cohorts"]
    contact_cohorts.fill(0)
    if has_formation:
        formations.coordinate(simulation, entities, target_data, speeds, contact_cohorts)
    masses = floats["masses"]
    moving, stationary = booleans["moving"], booleans["stationary"]
    order = integers["order"]
    axis, attempts = _native.movement_order(
        positions, target_data, goals, booleans["routed"], simulation.tick % 2, order
    )
    simulation._movement_step_attempt_count += attempts
    work = workspace.integers["work"]
    work.fill(0)
    recovery_status = integers["status"]
    recovery_status.fill(0)
    obstacle_mask = simulation._routes.obstacle_mask(obstacles)
    # With mostly settled defenders the serial full-envelope screen costs
    # more than on-demand queries. Large batches can still share that work.
    neighbor_rows = None
    if count >= DENSE_QUERY_MIN_ROWS or 2 * np.count_nonzero(moving) >= count:
        neighbor_rows = workspace.contact_neighbors.prepare(positions, radii, speeds, obstacle_mask)
    updated, pressure, checks = advance_positions(
        positions,
        target_data,
        goals,
        radii,
        speeds,
        masses,
        order,
        moving,
        stationary,
        obstacle_mask,
        axis,
        work,
        booleans["stalled"],
        recovering=booleans["recovering"],
        recovery_ticks=integers["ticks"],
        recovery_released=booleans["released"],
        recovery_targets=floats["recovery_targets"],
        recovery_tolerances=floats["tolerances"],
        recovery_status=recovery_status,
        contact_cohorts=contact_cohorts,
        neighbor_rows=neighbor_rows,
        workspace=workspace.contact_scratch,
    )
    simulation._collision_pair_check_count += checks
    simulation._contact_candidate_count += int(work[0])
    simulation._contact_component_count += int(work[1])
    simulation._contact_coordination_work += int(work[2])
    simulation._contact_blocked_component_count += int(work[3])
    feedback = integers["feedback"]
    feedback_indices = integers["feedback_indices"]
    submissions = _movement_feedback(
        data,
        updated,
        pressure,
        recovery_status,
        feedback,
        feedback_indices,
        simulation.game_map.width,
        simulation.game_map.height,
        simulation.MIN_PROGRESS_DISTANCE,
    )
    repairs: list[Entity] = []

    def apply_effects(entity: Entity, mask: int) -> None:
        key = entity.entity_id
        pressed = mask & _PRESSED
        if mask & _RECOVERY_FINISHED:
            entity.clear_recovery_request()
            if entity.hold_anchor is not None:
                reset_movement_liveness(entity)
        elif mask & _RECOVERY_BLOCKED:
            entity.recovery_released = False
        if mask & _HAS_RECOVERY:
            if mask & _OUTSIDE_RECOVERY:
                if entity.recovery_request_tick is None:
                    entity.recovery_request_tick = simulation.tick
            elif entity.recovery_request_tick is not None and not mask & _RECOVERY_BLOCKED:
                entity.recovery_released = True
                if entity.hold_anchor is not None:
                    reset_movement_liveness(entity)
        if not entity.path:
            return
        stalled = entity.no_progress_ticks >= yield_ticks
        if pressed and stalled:
            simulation._movement_blocked.add(key)
            if entity.no_progress_ticks == simulation.NO_PROGRESS_YIELD_TICKS:
                target = entity.path[0]
                simulation.events.record(
                    simulation.tick,
                    EventType.MOVEMENT_BLOCKED,
                    key,
                    reason="LOCAL_OBSTACLE",
                    target=[target.x, target.y],
                )
        elif mask & _PROGRESSED:
            simulation._movement_blocked.discard(key)
        if mask & _AT_WAYPOINT:
            entity.path.pop(0)
            # Progress was sampled against this waypoint before the solve; only
            # consuming it can change the target here. Equal repeated waypoints
            # retain the existing monotonic-progress semantics.
            if entity.progress_target != (entity.path[0] if entity.path else None):
                entity.progress_target = entity.progress_distance = None
                entity.no_progress_ticks = 0
                stalled = False
        if (
            stalled
            and entity.path
            and entity.route_ticks % yield_ticks == 0
            and entity.state is not UnitState.PATROLLING
            and simulation._routes.combat_route_count < simulation._routes.combat_budget
        ):
            # A clear current step is mobile congestion, handled by the solver.
            if entity.formation_leg is None and simulation._routes.disc_segment(
                entity.position, entity.path[0], obstacles, collision_radius(entity.kind)
            ):
                return
            if simulation._routes.claim_combat_route():
                repairs.append(entity)
        if not entity.path:
            finish_path(simulation, entity)

    effects = _AT_WAYPOINT | _HAS_RECOVERY | _RECOVERY_FINISHED | _RECOVERY_BLOCKED
    _native.submit(
        entities,
        updated,
        feedback_indices[:submissions],
        feedback[:submissions],
        simulation.occupancy,
        simulation.entities,
        apply_effects,
        CONTACT_WAIT_TICKS,
        yield_ticks,
        simulation._movement_blocked,
        (_CHANGED, _CELL_CHANGED, _PRESSED, _PRESSURE_CHANGED, _PROGRESSED, effects),
    )
    if repairs:
        _recover_paths(simulation, repairs, obstacles)
    workspace.tick = simulation.tick


def finish_path(simulation: Simulation, entity: Entity) -> None:
    if entity.path:
        return
    entity.move_target = None
    simulation._movement_blocked.discard(entity.entity_id)
    reset_movement_liveness(entity)
    entity.state = state_for_assignment(simulation, entity.entity_id)
    if entity.state is UnitState.DEFENDING:
        entity.defend_arrived = True
    simulation.events.record(
        simulation.tick,
        EventType.MOVEMENT_COMPLETED,
        entity.entity_id,
        position=[entity.position.x, entity.position.y],
    )


def _recover_paths(
    simulation: Simulation, repairs: list[Entity], obstacles: frozenset[Cell]
) -> None:
    requests = [
        (
            entity.position,
            entity.move_target or entity.path[-1],
            _route_obstacles(simulation, entity, obstacles),
        )
        for entity in repairs
    ]
    simulation._movement_replan_count += len(repairs)
    paths = simulation._routes.recovery_paths(requests)
    for entity, (_, target, blocked), route in zip(repairs, requests, paths, strict=True):
        if isinstance(route, PathfindingError):
            continue
        entity.path = _endpoint_waypoints(simulation, entity, target, route, blocked)
        if not entity.path:
            finish_path(simulation, entity)
            continue
        next_waypoint = entity.path[0]
        if next_waypoint != entity.progress_target:
            entity.progress_target = next_waypoint
            entity.progress_distance = entity.position.distance_to(next_waypoint)
            entity.no_progress_ticks = 0


def _endpoint_waypoints(
    simulation: Simulation,
    entity: Entity,
    target: Point,
    route: PathResult,
    blocked: frozenset[Cell],
) -> list[Point]:
    # Grid turns are safe for current mobile radii (< half a cell), but
    # continuous source/destination offsets may need their cell's center.
    points = list(route.waypoints)
    start = entity.position
    radius = collision_radius(entity.kind)
    if points and not simulation._routes.disc_segment(start, points[0], blocked, radius):
        x, y = simulation.game_map.cell_for(start)
        points.insert(0, Point(x + 0.5, y + 0.5))
    previous = points[-2] if len(points) > 1 else start
    if points and not simulation._routes.disc_segment(previous, target, blocked, radius):
        x, y = simulation.game_map.cell_for(target)
        points.insert(len(points) - 1, Point(x + 0.5, y + 0.5))
    return points


def plan_group_paths(
    simulation: Simulation,
    entity_ids: tuple[str, ...],
    destinations: dict[str, Point],
    *,
    shared_goal: Point | None = None,
    compact_approach: bool = False,
    allowance: RouteAllowance | None = None,
) -> dict[str, PathResult]:
    blocked = simulation._building_cells()
    center = Point(
        sum(p.x for p in destinations.values()) / len(destinations),
        sum(p.y for p in destinations.values()) / len(destinations),
    )
    anchor = shared_goal or min(
        destinations.values(), key=lambda p: (p.distance_to(center), p.y, p.x)
    )
    # March together along the weighted field, splitting only near the compact
    # arrival area. An early visible exit can otherwise cut across slow terrain
    # and discard almost the entire shared route.
    branch_distance = (
        max(point.distance_to(anchor) for point in destinations.values()) + 2.0
        if compact_approach
        else float("inf")
    )
    return {
        key: simulation._routes.group_path(
            simulation.entities[key].position,
            anchor,
            destinations[key],
            blocked,
            maximum_distance=branch_distance,
            compact_approach=compact_approach,
            allowance=allowance,
        )
        for key in entity_ids
    }


def validate_paths(
    simulation: Simulation, entity_ids: tuple[str, ...], targets: tuple[Point, ...]
) -> None:
    blocked = simulation._building_cells()
    # All members must reach the route; all route vertices must be connected.
    for key in entity_ids:
        simulation._routes.validate_connection(
            simulation.entities[key].position, targets[0], blocked
        )
    for point in targets[1:]:
        simulation._routes.validate_connection(point, targets[0], blocked)


def validate_patrol_paths(
    simulation: Simulation, entity_ids: tuple[str, ...], parameters: PatrolParameters
) -> None:
    """Every member must reach each arrival area, not its possibly obstructed center."""
    blocked = simulation._building_cells()
    radius = max(collision_radius(simulation.entities[key].kind) for key in entity_ids)
    waypoints = parameters.waypoints
    areas = parameters.arrival_areas(radius, len(entity_ids), simulation.game_map)
    starts = tuple(simulation.entities[key].position for key in entity_ids)
    coordinates = point_coordinates(starts) if len(starts) >= 32 else None
    for index, (anchor, area) in enumerate(zip(waypoints, areas, strict=True)):
        goals = simulation._routes.arrival_goals(
            anchor,
            area.radius,
            radius,
            blocked,
            approach=area.approach if parameters.follows_rectangle_corners else None,
        )
        if not goals:
            raise PathfindingError(f"NO_PATROL_APPROACH:{index}")
        reachable = (
            bool(simulation._routes.can_reach_many(coordinates, goals, blocked).all())
            if coordinates is not None
            else all(simulation._routes.can_reach_any(start, goals, blocked) for start in starts)
        )
        if not reachable:
            raise PathfindingError(f"NO_PATH_TO_PATROL_AREA:{index}")


def _patrol_lane(
    start: Point, parameters: PatrolParameters, index: int, area: PatrolArrival
) -> tuple[Point, HalfPlane | None]:
    """Extend the traveler's current lane through the turn, inside the arrival disk."""
    anchor, previous = parameters.waypoints[index], parameters.waypoints[index - 1]
    limit = area.radius * 0.70
    if isinstance(area.approach, HalfPlane):
        # Mirror the incoming lane on a shuttle. Wider lanes also turn farther out.
        normal = area.approach.normal
        dx, dy = normal.y, -normal.x
        offset = abs((start.x - anchor.x) * normal.x + (start.y - anchor.y) * normal.y)
        lane = min(limit, max(0.85, limit * 0.36, offset))
        end = Point(anchor.x + (dx + normal.x) * lane, anchor.y + (dy + normal.y) * lane)
        return end, HalfPlane(end, normal)
    opposite = parameters.waypoints[index - 2]
    sx, sy = (1 if anchor.x > opposite.x else -1), (1 if anchor.y > opposite.y else -1)
    offset = (start.y - anchor.y) * sy if previous.y == anchor.y else (start.x - anchor.x) * sx
    half = min(abs(anchor.x - opposite.x), abs(anchor.y - opposite.y)) * 0.5
    # Compensate for turning slightly before the apex. Keep inner lanes distinct.
    lane = min(limit, max(0.52 * limit, limit - half * 0.45, offset + 0.7))
    return Point(anchor.x + sx * lane, anchor.y + sy * lane), None


def patrol_leg_path(
    simulation: Simulation,
    entity: Entity,
    parameters: PatrolParameters,
    index: int,
    area: PatrolArrival,
    radius: float,
    blocked: frozenset[Cell],
    *,
    lanes: bool,
) -> tuple[Point, PathResult]:
    """Prefer the directional approach, using the whole disk if terrain closes that side."""
    routes = simulation._routes
    anchor = parameters.waypoints[index]
    start = entity.position
    if lanes and area.approach is not None:
        end, lane = _patrol_lane(start, parameters, index, area)
        if (
            lane is not None
            and start.distance_to(parameters.waypoints[index - 1]) <= 2 * area.radius
        ):
            via = _patrol_lane_path(simulation, start, end, lane, radius, blocked)
            if via is not None:
                return end, via
        direct = routes.segment_path(start, end, blocked, radius=radius)
        if direct is not None:
            return end, direct
    goals = routes.arrival_goals(anchor, area.radius, radius, blocked, approach=area.approach)
    if goals:
        target = min(goals, key=start.distance_to)
        if (
            isinstance(parameters.target, PolylineTarget)
            and isinstance(area.approach, HalfPlane)
            and start.distance_to(parameters.waypoints[index - 1]) <= area.radius + 1e-9
        ):
            via_lane = _patrol_lane_path(simulation, start, target, area.approach, radius, blocked)
            if via_lane is not None:
                return target, via_lane
        direct = routes.segment_path(start, target, blocked, radius=radius)
        if direct is not None:
            return target, direct
    if (
        area.approach is not None
        and not parameters.follows_rectangle_corners
        and (not goals or not routes.can_reach_any(start, goals, blocked))
    ):
        goals = routes.arrival_goals(anchor, area.radius, radius, blocked)
    if not goals:
        raise PathfindingError(f"NO_PATROL_APPROACH:{index}")
    target, path = routes.shared_path_to_any(start, goals, blocked)
    waypoints = tuple(_endpoint_waypoints(simulation, entity, target, path, blocked))
    return target, PathResult(path.cells, waypoints, path.cost, path.prefix_costs)


def _patrol_lane_path(
    simulation: Simulation,
    start: Point,
    target: Point,
    approach: HalfPlane,
    radius: float,
    blocked: frozenset[Cell],
) -> PathResult | None:
    # Change sides at the turning area so the two flows stay apart on the long leg.
    distance = -approach.signed_offset(start)
    if distance <= 1e-9:
        return None
    entry = Point(start.x + approach.normal.x * distance, start.y + approach.normal.y * distance)
    routes = simulation._routes
    to_entry = routes.segment_path(start, entry, blocked, radius=radius)
    if to_entry is None:
        return None
    along_lane = routes.segment_path(
        entry, target, blocked, initial_cost=to_entry.cost, radius=radius
    )
    if along_lane is None:
        return None
    return PathResult(
        to_entry.cells + along_lane.cells[1:],
        to_entry.waypoints + along_lane.waypoints,
        along_lane.cost,
    )
