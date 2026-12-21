"""Serializable automation schemas, lifecycle, and geometry planning."""

from __future__ import annotations

from bisect import bisect_left
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from functools import lru_cache
from itertools import accumulate, pairwise
from math import sqrt

import numpy as np

from airts.contracts.spatial import (
    HalfPlane,
    Point,
    PointTarget,
    PolygonRegion,
    PolylineTarget,
    Quadrant,
    SpatialTarget,
    target_to_dict,
)
from airts.world._numeric import FloatArray, IntArray, compile_numeric, point_coordinates
from airts.world.map import GameMap
from airts.world.units.catalog import EntityKind

PRODUCTION_HISTORY_LIMIT = 128

AUTO_REPAIR_HEALTH_THRESHOLD = 0.5


class AutomationStatus(StrEnum):
    PROPOSED = "proposed"
    VALIDATING = "validating"
    AWAITING_CONFIRMATION = "awaiting_confirmation"
    ACTIVE = "active"
    WAITING = "waiting"
    PAUSED = "paused"
    BLOCKED = "blocked"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELED = "canceled"

    @property
    def terminal(self) -> bool:
        return self in {
            AutomationStatus.COMPLETED,
            AutomationStatus.FAILED,
            AutomationStatus.CANCELED,
        }


class AutomationKind(StrEnum):
    PATROL = "patrol"
    DEFEND = "defend"
    PRODUCTION = "production"
    REINFORCEMENT = "reinforcement"
    REPAIR_AND_RETURN = "repair_and_return"
    ECONOMY = "economy"
    CONSTRUCTION = "construction"


class RepairPhase(StrEnum):
    TRAVELING = "traveling"
    REPAIRING = "repairing"
    RETURNING = "returning"
    DONE = "done"


@dataclass(frozen=True, slots=True)
class AutomationTransition:
    tick: int
    previous: AutomationStatus | None
    current: AutomationStatus
    reason_code: str

    def to_dict(self) -> dict[str, object]:
        return {
            "tick": self.tick,
            "previous": None if self.previous is None else self.previous.value,
            "current": self.current.value,
            "reason_code": self.reason_code,
        }


class AutomationTransitionError(ValueError):
    """Raised when an automation lifecycle transition is illegal."""


@dataclass(slots=True)
class PatrolParameters:
    target: SpatialTarget
    waypoints: tuple[Point, ...]
    waypoint_indices: dict[str, int] = field(default_factory=dict)
    auto_repair: bool = False
    follows_rectangle_corners: bool = field(init=False, repr=False, compare=False)
    uses_corner_quadrants: bool = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        self.follows_rectangle_corners = len(
            self.waypoints
        ) == 4 and self.waypoints == _rectangle_patrol_corners(self.target)
        self.uses_corner_quadrants = (
            self.follows_rectangle_corners
            or (
                isinstance(self.target, PointTarget)
                and self.waypoints == _point_patrol_corners(self.target)
            )
            or (
                isinstance(self.target, PolylineTarget)
                and self.target.points[0] == self.target.points[-1]
                and _rectangle_corners(self.waypoints) is not None
            )
        )

    def uses_lanes(self, count: int) -> bool:
        return count >= 16 and (
            (
                self.uses_corner_quadrants
                and all(
                    point.x == self.waypoints[i - 1].x or point.y == self.waypoints[i - 1].y
                    for i, point in enumerate(self.waypoints)
                )
            )
            or (isinstance(self.target, PolylineTarget) and len(self.waypoints) == 2)
        )

    def arrival_areas(
        self, body_radius: float, member_count: int, game_map: GameMap
    ) -> tuple[PatrolArrival, ...]:
        return _patrol_arrival_areas(
            self.waypoints,
            body_radius,
            member_count,
            game_map.width,
            game_map.height,
            self.uses_corner_quadrants,
            isinstance(self.target, PointTarget),
            isinstance(self.target, PolylineTarget),
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "target": target_to_dict(self.target),
            "waypoints": [[point.x, point.y] for point in self.waypoints],
            "waypoint_indices": dict(sorted(self.waypoint_indices.items())),
            "auto_repair": self.auto_repair,
        }


@dataclass(slots=True)
class DefendParameters:
    target: SpatialTarget
    stations: dict[str, Point]
    gathering_point: bool = False
    deployment_slots: tuple[Point, ...] = ()
    assembly_radius: float = 0.0
    auto_repair: bool = False
    production_defense: bool = False

    def to_dict(self) -> dict[str, object]:
        return {
            "target": target_to_dict(self.target),
            "stations": {
                entity_id: [point.x, point.y] for entity_id, point in sorted(self.stations.items())
            },
            "gathering_point": self.gathering_point,
            "deployment_slots": [[point.x, point.y] for point in self.deployment_slots],
            "assembly_radius": self.assembly_radius,
            "auto_repair": self.auto_repair,
            "production_defense": self.production_defense,
        }


@dataclass(slots=True)
class ProductionParameters:
    factory_id: str
    unit_kind: EntityKind
    target_count: int
    build_ticks: int
    rally_point: Point | None
    produced_count: int = 0
    progress_ticks: int = 0
    produced_entity_ids: list[str] = field(default_factory=list)
    cost_paid: bool = False
    continuous: bool = False
    defend_target: SpatialTarget | None = None
    defend_automation_id: str | None = None
    patrol_target: SpatialTarget | None = None
    patrol_automation_id: str | None = None
    sequence: tuple[tuple[EntityKind, int], ...] = ()
    sequence_index: int = 0
    sequence_produced: int = 0
    auto_repair: bool = False

    def to_dict(self) -> dict[str, object]:
        return {
            "factory_id": self.factory_id,
            "unit_kind": self.unit_kind.value,
            "target_count": self.target_count,
            "build_ticks": self.build_ticks,
            "rally_point": (
                None if self.rally_point is None else [self.rally_point.x, self.rally_point.y]
            ),
            "produced_count": self.produced_count,
            "progress_ticks": self.progress_ticks,
            "produced_entity_ids": list(self.produced_entity_ids),
            "cost_paid": self.cost_paid,
            "continuous": self.continuous,
            "defend_target": (
                None if self.defend_target is None else target_to_dict(self.defend_target)
            ),
            "defend_automation_id": self.defend_automation_id,
            "patrol_target": (
                None if self.patrol_target is None else target_to_dict(self.patrol_target)
            ),
            "patrol_automation_id": self.patrol_automation_id,
            "sequence": [[kind.value, quantity] for kind, quantity in self.sequence],
            "sequence_index": self.sequence_index,
            "sequence_produced": self.sequence_produced,
            "auto_repair": self.auto_repair,
        }

    @property
    def current_unit_kind(self) -> EntityKind:
        return self.sequence[self.sequence_index][0] if self.sequence else self.unit_kind

    def remaining_count(self, kind: EntityKind) -> int:
        if self.sequence:
            return sum(
                quantity - (self.sequence_produced if index == self.sequence_index else 0)
                for index, (unit_kind, quantity) in enumerate(self.sequence)
                if index >= self.sequence_index and unit_kind is kind
            )
        return self.target_count - self.produced_count if self.unit_kind is kind else 0

    def record_produced_entity(self, entity_id: str) -> None:
        """Retain bounded recent production evidence; events own the complete history."""

        self.produced_entity_ids.append(entity_id)
        overflow = len(self.produced_entity_ids) - PRODUCTION_HISTORY_LIMIT
        if overflow > 0:
            del self.produced_entity_ids[:overflow]


@dataclass(slots=True)
class ConstructionParameters:
    builder_id: str
    building_kind: EntityKind
    position: Point
    required_value: float
    construction_value: float = 0.0
    cost_paid: bool = False
    constructed_entity_id: str | None = None
    builder_ids: list[str] = field(default_factory=list)
    site_entity_id: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "builder_id": self.builder_id,
            "building_kind": self.building_kind.value,
            "position": [self.position.x, self.position.y],
            "required_value": self.required_value,
            "construction_value": self.construction_value,
            "cost_paid": self.cost_paid,
            "constructed_entity_id": self.constructed_entity_id,
            "site_entity_id": self.site_entity_id,
            "builder_ids": list(self.builder_ids),
        }


@dataclass(slots=True)
class ReinforcementParameters:
    target_automation_id: str
    candidate_entity_ids: list[str]
    minimum_units: int
    transferred_entity_ids: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return {
            "target_automation_id": self.target_automation_id,
            "candidate_entity_ids": list(self.candidate_entity_ids),
            "minimum_units": self.minimum_units,
            "transferred_entity_ids": list(self.transferred_entity_ids),
        }


@dataclass(slots=True)
class RepairParameters:
    health_threshold: float
    repair_rate: int
    destinations: dict[str, str]
    resume_automation_ids: dict[str, str | None]
    phases: dict[str, RepairPhase]
    return_positions: dict[str, Point] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        return {
            "health_threshold": self.health_threshold,
            "repair_rate": self.repair_rate,
            "destinations": dict(sorted(self.destinations.items())),
            "resume_automation_ids": dict(sorted(self.resume_automation_ids.items())),
            "phases": {entity_id: phase.value for entity_id, phase in sorted(self.phases.items())},
            "return_positions": {
                entity_id: [point.x, point.y]
                for entity_id, point in sorted(self.return_positions.items())
            },
        }


@dataclass(slots=True)
class EconomyParameters:
    generator_ids: list[str]
    target_resources: int
    income_per_cycle: int = 1000
    income_cycle_ticks: int = 10
    collected: int = 0
    starting_resources: int = 0

    def to_dict(self) -> dict[str, object]:
        return {
            "generator_ids": list(self.generator_ids),
            "target_resources": self.target_resources,
            "income_per_cycle": self.income_per_cycle,
            "income_cycle_ticks": self.income_cycle_ticks,
            "collected": self.collected,
            "starting_resources": self.starting_resources,
        }


AutomationParameters = (
    PatrolParameters
    | DefendParameters
    | ProductionParameters
    | ReinforcementParameters
    | RepairParameters
    | EconomyParameters
    | ConstructionParameters
)


@dataclass(slots=True)
class Automation:
    automation_id: str
    title: str
    kind: AutomationKind
    owner_id: str
    priority: int
    created_tick: int
    modified_tick: int
    original_instruction: str
    entity_ids: list[str]
    parameters: AutomationParameters
    creation_source: str = "manual"
    model_provider: str | None = None
    status: AutomationStatus = AutomationStatus.PROPOSED
    reason_code: str = "CREATED"
    transition_history: list[AutomationTransition] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.transition_history:
            self.transition_history.append(
                AutomationTransition(self.created_tick, None, self.status, self.reason_code)
            )
        if isinstance(self.parameters, PatrolParameters):
            for entity_id in self.entity_ids:
                self.parameters.waypoint_indices.setdefault(entity_id, 0)

    @property
    def template(self) -> str:
        return self.kind.value

    @property
    def has_future_source(self) -> bool:
        return self.kind in {AutomationKind.PRODUCTION, AutomationKind.REINFORCEMENT}

    def transition(self, status: AutomationStatus, tick: int, reason_code: str) -> None:
        if status is self.status:
            if reason_code == self.reason_code:
                return
            raise AutomationTransitionError("same-state transitions cannot change the reason")
        if status not in _ALLOWED_TRANSITIONS[self.status]:
            raise AutomationTransitionError(
                f"illegal transition: {self.status.value} -> {status.value}"
            )
        previous = self.status
        self.status = status
        self.reason_code = reason_code
        self.modified_tick = tick
        self.transition_history.append(AutomationTransition(tick, previous, status, reason_code))

    def remove_entity(self, entity_id: str) -> None:
        self.remove_entities(frozenset({entity_id}))

    def remove_entities(self, entity_ids: frozenset[str]) -> None:
        """Detach a group without repeated linear scans of the assignment list."""

        self.entity_ids[:] = [
            entity_id for entity_id in self.entity_ids if entity_id not in entity_ids
        ]
        if isinstance(self.parameters, PatrolParameters):
            for entity_id in entity_ids:
                self.parameters.waypoint_indices.pop(entity_id, None)
        elif isinstance(self.parameters, DefendParameters):
            for entity_id in entity_ids:
                self.parameters.stations.pop(entity_id, None)
        elif isinstance(self.parameters, RepairParameters):
            for entity_id in entity_ids:
                self.parameters.destinations.pop(entity_id, None)
                self.parameters.resume_automation_ids.pop(entity_id, None)
                self.parameters.phases.pop(entity_id, None)
                self.parameters.return_positions.pop(entity_id, None)
        elif isinstance(self.parameters, EconomyParameters):
            self.parameters.generator_ids[:] = [
                entity_id
                for entity_id in self.parameters.generator_ids
                if entity_id not in entity_ids
            ]
        elif isinstance(self.parameters, ConstructionParameters):
            self.parameters.builder_ids[:] = [
                entity_id
                for entity_id in self.parameters.builder_ids
                if entity_id not in entity_ids
            ]

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.automation_id,
            "title": self.title,
            "template": self.kind.value,
            "owner_id": self.owner_id,
            "priority": self.priority,
            "created_tick": self.created_tick,
            "modified_tick": self.modified_tick,
            "original_instruction": self.original_instruction,
            "creation_source": self.creation_source,
            "model_provider": self.model_provider,
            "entity_ids": list(self.entity_ids),
            "parameters": self.parameters.to_dict(),
            "status": self.status.value,
            "reason_code": self.reason_code,
            "transition_history": [item.to_dict() for item in self.transition_history],
        }


PatrolAutomation = Automation


_ALLOWED_TRANSITIONS: dict[AutomationStatus, frozenset[AutomationStatus]] = {
    AutomationStatus.PROPOSED: frozenset(
        {AutomationStatus.VALIDATING, AutomationStatus.CANCELED, AutomationStatus.FAILED}
    ),
    AutomationStatus.VALIDATING: frozenset(
        {
            AutomationStatus.ACTIVE,
            AutomationStatus.AWAITING_CONFIRMATION,
            AutomationStatus.FAILED,
            AutomationStatus.CANCELED,
        }
    ),
    AutomationStatus.AWAITING_CONFIRMATION: frozenset(
        {AutomationStatus.ACTIVE, AutomationStatus.CANCELED, AutomationStatus.FAILED}
    ),
    AutomationStatus.ACTIVE: frozenset(
        {
            AutomationStatus.WAITING,
            AutomationStatus.PAUSED,
            AutomationStatus.BLOCKED,
            AutomationStatus.COMPLETED,
            AutomationStatus.FAILED,
            AutomationStatus.CANCELED,
        }
    ),
    AutomationStatus.WAITING: frozenset(
        {
            AutomationStatus.ACTIVE,
            AutomationStatus.PAUSED,
            AutomationStatus.BLOCKED,
            AutomationStatus.COMPLETED,
            AutomationStatus.FAILED,
            AutomationStatus.CANCELED,
        }
    ),
    AutomationStatus.PAUSED: frozenset(
        {
            AutomationStatus.ACTIVE,
            AutomationStatus.WAITING,
            AutomationStatus.CANCELED,
            AutomationStatus.FAILED,
        }
    ),
    AutomationStatus.BLOCKED: frozenset(
        {
            AutomationStatus.ACTIVE,
            AutomationStatus.PAUSED,
            AutomationStatus.FAILED,
            AutomationStatus.CANCELED,
        }
    ),
    AutomationStatus.COMPLETED: frozenset(),
    AutomationStatus.FAILED: frozenset(),
    AutomationStatus.CANCELED: frozenset(),
}


def transition_is_allowed(previous: AutomationStatus, current: AutomationStatus) -> bool:
    return current in _ALLOWED_TRANSITIONS[previous]


def build_patrol_waypoints(target: SpatialTarget, game_map: GameMap) -> tuple[Point, ...]:
    """Build in-map arrival anchors; movement validates their reachable approach areas."""
    candidates: tuple[Point, ...]
    if isinstance(target, PointTarget):
        center = target.point
        if not game_map.contains(center):
            raise ValueError("patrol point lies outside the map")
        candidates = tuple(
            point for point in _point_patrol_corners(target) if game_map.contains(point)
        )
        return candidates or (center,)
    elif isinstance(target, PolylineTarget):
        if any(not game_map.contains(point) for point in target.points):
            raise ValueError("patrol line contains an invalid waypoint")
        points = (
            target.points[0],
            *(end for start, end in pairwise(target.points) if start != end),
        )
        candidates = points[:-1] if points[0] == points[-1] else points + points[-2:0:-1]
    else:
        if any(not game_map.contains(point) for point in target.points):
            raise ValueError("patrol area extends outside the map")
        candidates = _rectangle_patrol_corners(target) or _area_waypoints(target)
    waypoints = tuple(point for point in candidates if game_map.contains(point))
    if not waypoints:
        raise ValueError("patrol target contains no in-map waypoints")
    return waypoints


def patrol_arrival_radius(
    waypoints: tuple[Point, ...], index: int, unit_radius: float, unit_count: int = 1
) -> float:
    """Short legs use smaller areas, but never a sub-unit bottleneck."""
    anchor = waypoints[index]
    separations = [
        anchor.distance_to(waypoints[neighbor % len(waypoints)])
        for neighbor in (index - 1, index + 1)
        if anchor != waypoints[neighbor % len(waypoints)]
    ]
    minimum = max(0.75, unit_radius * 2 + 0.12, unit_radius * sqrt(unit_count) * 1.5)
    ordinary = max(2.0, minimum)
    return min(ordinary, max(minimum, min(separations) * 0.35)) if separations else ordinary


def _patrol_corner_quadrants(
    waypoints: tuple[Point, ...],
    arrival_radius: float,
    width: int,
    height: int,
    *,
    point_loop: bool,
) -> tuple[Quadrant, ...]:
    """Give tightly spaced corners room to turn away from the center of the crowd."""
    first, _, opposite, _ = waypoints
    half_width = (opposite.x - first.x) / 2
    half_height = (opposite.y - first.y) / 2
    center_x, center_y = first.x + half_width, first.y + half_height
    spacing = 0.75 if point_loop else 0.65
    gap_x = max(0.0, arrival_radius - half_width) * spacing
    gap_y = max(0.0, arrival_radius - half_height) * spacing
    west = max(0.51, center_x - gap_x)
    east = min(width - 0.5, center_x + gap_x)
    north = max(0.51, center_y - gap_y)
    south = min(height - 0.5, center_y + gap_y)
    return (
        Quadrant(Point(west, north), west=True, north=True),
        Quadrant(Point(east, north), west=False, north=True),
        Quadrant(Point(east, south), west=False, north=False),
        Quadrant(Point(west, south), west=True, north=False),
    )


@dataclass(frozen=True, slots=True)
class PatrolArrival:
    radius: float
    approach: Quadrant | HalfPlane | None = None


@lru_cache(maxsize=128)
def _patrol_arrival_areas(
    waypoints: tuple[Point, ...],
    body_radius: float,
    member_count: int,
    width: int,
    height: int,
    corner_quadrants: bool,
    point_loop: bool,
    line: bool,
) -> tuple[PatrolArrival, ...]:
    if corner_quadrants:
        corners = _rectangle_corners(waypoints)
        assert corners is not None
        radius = patrol_arrival_radius(waypoints, 0, body_radius, member_count)
        quadrants = dict(
            zip(
                corners,
                _patrol_corner_quadrants(corners, radius, width, height, point_loop=point_loop),
                strict=True,
            )
        )
        return tuple(PatrolArrival(radius, quadrants[anchor]) for anchor in waypoints)
    areas = []
    for index, anchor in enumerate(waypoints):
        radius = patrol_arrival_radius(waypoints, index, body_radius, member_count)
        previous = waypoints[index - 1]
        distance = previous.distance_to(anchor)
        approach = None
        if distance > 0:
            dx, dy = (anchor.x - previous.x) / distance, (anchor.y - previous.y) / distance
            if line:
                # Map y increases downwards. Travel in either direction keeps to the right.
                offset = min(radius * 0.5, max(0.8, body_radius * 2))
                approach = HalfPlane(
                    Point(anchor.x - dy * offset, anchor.y + dx * offset), Point(-dy, dx)
                )
            elif distance < 2 * radius:
                # Overlapping areas still require passing the midpoint of each leg.
                approach = HalfPlane(
                    Point((anchor.x + previous.x) / 2, (anchor.y + previous.y) / 2), Point(dx, dy)
                )
        areas.append(PatrolArrival(radius, approach))
    return tuple(areas)


def target_center(target: SpatialTarget) -> Point:
    if isinstance(target, PointTarget):
        return target.point
    if isinstance(target, PolygonRegion):
        return target.centroid
    return Point(
        sum(point.x for point in target.points) / len(target.points),
        sum(point.y for point in target.points) / len(target.points),
    )


def line_formation_points(
    target: PolylineTarget, count: int, *, offset: float = 0.0, span: float = 0.0
) -> tuple[Point, ...]:
    """Uniform arc-length samples, optionally extended at both ends and offset sideways."""
    segments = tuple(
        (a, b, a.distance_to(b))
        for a, b in zip(target.points, target.points[1:], strict=False)
        if a != b
    )
    length = sum(segment[2] for segment in segments)
    extension = max(0.0, span - length) / 2
    result = []
    for index in range(count):
        distance = (length + 2 * extension) * (
            index / (count - 1) if count > 1 else 0.5
        ) - extension
        chosen = segments[-1]
        for segment_index, segment in enumerate(segments):
            chosen = segment
            if distance <= segment[2]:
                break
            if segment_index < len(segments) - 1:
                distance -= segment[2]
        a, b, segment_length = chosen
        dx, dy = (b.x - a.x) / segment_length, (b.y - a.y) / segment_length
        result.append(Point(a.x + dx * distance - dy * offset, a.y + dy * distance + dx * offset))
    return tuple(result)


@compile_numeric
def _match_halves(slots: FloatArray, order: IntArray) -> None:
    """Partition both populations in place, preserving the order on each axis.

    Rows 0/1 are unit indices by x/y and rows 2/3 are slot indices by x/y.
    At each split the selected axis is already sorted. Partition only the other
    axis, keeping the same left/right membership in both rows.
    """
    count = len(slots)
    left = np.empty(count, dtype=np.bool_)
    scratch = np.empty(count, dtype=np.int64)
    pending = [(0, count)]
    while pending:
        lo, hi = pending.pop()
        if hi - lo < 2:
            continue
        mid = (lo + hi) // 2
        span_x = slots[order[2, hi - 1], 0] - slots[order[2, lo], 0]
        span_y = slots[order[3, hi - 1], 1] - slots[order[3, lo], 1]
        axis = 0 if span_x >= span_y else 1
        for base in (0, 2):
            primary = order[base + axis]
            other = order[base + 1 - axis]
            for i in range(lo, hi):
                left[primary[i]] = i < mid
            first, second = lo, mid
            for i in range(lo, hi):
                item = other[i]
                if left[item]:
                    scratch[first] = item
                    first += 1
                else:
                    scratch[second] = item
                    second += 1
            for i in range(lo, hi):
                other[i] = scratch[i]
        pending.append((mid, hi))
        pending.append((lo, mid))


def warm_formation_matching() -> None:
    _match_halves(np.empty((0, 2)), np.empty((4, 0), dtype=np.int64))


def assign_formation_slots(
    positions: Mapping[str, Point],
    slots: tuple[Point, ...],
    center: Point,
    previous: Mapping[str, Point] | None = None,
) -> dict[str, Point]:
    """Retain stations, then recursively match nearby spatial halves."""
    free = set(slots)
    if len(positions) != len(slots) or len(free) != len(slots):
        raise ValueError("formation requires one unique slot per unit")
    assigned: dict[str, Point] = {}
    if previous:
        for entity_id in sorted(positions):
            point = previous.get(entity_id)
            if point in free:
                assert point is not None
                assigned[entity_id] = point
                free.remove(point)
    if center in free:
        nearest = min(
            (key for key in positions if key not in assigned),
            key=lambda key: (positions[key].distance_to(center), key),
        )
        assigned[nearest] = center
        free.remove(center)

    # Stable coordinate sorts use ID order to resolve coincident unit origins.
    ids = sorted(key for key in positions if key not in assigned)
    if len(ids) == 1:
        assigned[ids[0]] = free.pop()
    elif ids:
        points = list(free)
        origins = point_coordinates([positions[key] for key in ids])
        targets = point_coordinates(points)
        order = np.empty((4, len(ids)), dtype=np.int64)
        for row, coordinates in ((0, origins), (2, targets)):
            x, y = coordinates.T
            order[row] = np.lexsort((y, x))
            order[row + 1] = np.lexsort((x, y))
        _match_halves(targets, order)
        for unit, slot in zip(order[0].tolist(), order[2].tolist(), strict=True):
            assigned[ids[unit]] = points[slot]
    return assigned


def area_coverage_order(points: tuple[Point, ...]) -> tuple[Point, ...]:
    """Stable prefixes cover spatial halves before filling their finer subdivisions."""
    pending = deque([list(points)])
    ordered: list[Point] = []
    origin = Point(
        sum(p.x for p in points) / max(1, len(points)),
        sum(p.y for p in points) / max(1, len(points)),
    )
    while pending:
        group = pending.popleft()
        if not group:
            continue
        minimum_x, maximum_x = min(p.x for p in group), max(p.x for p in group)
        minimum_y, maximum_y = min(p.y for p in group), max(p.y for p in group)
        center = Point((minimum_x + maximum_x) / 2, (minimum_y + maximum_y) / 2)
        point = (
            max(group, key=lambda p: (p.distance_to(origin), -p.y, -p.x))
            if 0 < len(ordered) < 3
            else min(group, key=lambda p: (p.distance_to(center), p.y, p.x))
        )
        ordered.append(point)
        group.remove(point)
        group.sort(
            key=(lambda p: (p.x, p.y))
            if maximum_x - minimum_x >= maximum_y - minimum_y
            else (lambda p: (p.y, p.x))
        )
        middle = len(group) // 2
        if middle:
            pending.append(group[:middle])
        if group[middle:]:
            pending.append(group[middle:])
    return tuple(ordered)


def target_contains(target: SpatialTarget, point: Point) -> bool:
    if isinstance(target, PointTarget):
        return target.point.distance_to(point) <= target.radius
    if isinstance(target, PolygonRegion):
        return target.contains(point)
    return any(point.distance_to(candidate) <= 0.75 for candidate in target.points)


def _rectangle_patrol_corners(target: SpatialTarget) -> tuple[Point, ...] | None:
    return _rectangle_corners(target.points) if isinstance(target, PolygonRegion) else None


def _rectangle_corners(points: tuple[Point, ...]) -> tuple[Point, ...] | None:
    if len(points) != 4:
        return None
    first, _, opposite, _ = points
    if first.x == opposite.x or first.y == opposite.y:
        return None
    left, right = sorted((first.x, opposite.x))
    top, bottom = sorted((first.y, opposite.y))
    corners = (Point(left, top), Point(right, top), Point(right, bottom), Point(left, bottom))
    return corners if set(points) == set(corners) else None


def _point_patrol_corners(target: PointTarget) -> tuple[Point, ...]:
    x, y = target.point.x, target.point.y
    offset = target.radius / sqrt(2)
    return (
        Point(x - offset, y - offset),
        Point(x + offset, y - offset),
        Point(x + offset, y + offset),
        Point(x - offset, y + offset),
    )


def _area_waypoints(region: PolygonRegion, maximum: int = 24) -> tuple[Point, ...]:
    points = region.points if region.signed_area > 0 else region.points[::-1]
    first = min(range(len(points)), key=lambda index: (points[index].y, points[index].x))
    points = points[first:] + points[:first]
    if len(points) <= maximum:
        return points
    distances = (
        0.0,
        *accumulate(start.distance_to(end) for start, end in pairwise((*points, points[0]))),
    )
    # Reserve a vertex per sample, even when one long edge spans several samples.
    indices = [0]
    for sample in range(1, maximum):
        index = bisect_left(distances, distances[-1] * sample / maximum)
        indices.append(max(indices[-1] + 1, min(index, len(points) - maximum + sample)))
    return tuple(points[index] for index in indices)


def patrol_parameters(automation: Automation) -> PatrolParameters:
    if not isinstance(automation.parameters, PatrolParameters):
        raise TypeError("automation does not have patrol parameters")
    return automation.parameters


def defend_parameters(automation: Automation) -> DefendParameters:
    if not isinstance(automation.parameters, DefendParameters):
        raise TypeError("automation does not have defend parameters")
    return automation.parameters


def production_parameters(automation: Automation) -> ProductionParameters:
    if not isinstance(automation.parameters, ProductionParameters):
        raise TypeError("automation does not have production parameters")
    return automation.parameters


def reinforcement_parameters(automation: Automation) -> ReinforcementParameters:
    if not isinstance(automation.parameters, ReinforcementParameters):
        raise TypeError("automation does not have reinforcement parameters")
    return automation.parameters


def repair_parameters(automation: Automation) -> RepairParameters:
    if not isinstance(automation.parameters, RepairParameters):
        raise TypeError("automation does not have repair parameters")
    return automation.parameters


def economy_parameters(automation: Automation) -> EconomyParameters:
    """Narrow a generic automation to its economy parameters."""

    if not isinstance(automation.parameters, EconomyParameters):
        raise TypeError("automation does not have economy parameters")
    return automation.parameters
