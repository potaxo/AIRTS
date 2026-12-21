"""Serializable runtime entities, projectiles, and trajectory traces."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import NamedTuple

from airts._native import EntityState
from airts.contracts.spatial import Point, PolygonRegion, PolylineTarget, target_to_dict
from airts.world.map import Cell, footprint_cells
from airts.world.units.catalog import EntityKind
from airts.world.units.schema import EntityCategory, EntityProfile, UpgradeDefinition

SHELL_BLAST_TICKS = 3
_UNIT_KINDS = frozenset(kind for kind in EntityKind if kind.profile.category is EntityCategory.UNIT)


class UnitState(StrEnum):
    IDLE = "idle"
    MOVING = "moving"
    STANDBY = "standby"
    HOLDING = "holding"
    PATROLLING = "patrolling"
    DEFENDING = "defending"
    WAITING = "waiting"
    RETURNING = "returning"
    REPAIRING = "repairing"
    RECLAIMING = "reclaiming"
    PRODUCING = "producing"
    BUILDING = "building"
    ATTACKING = "attacking"
    RETREATING = "retreating"


@dataclass(slots=True)
class UpgradeState:
    """Per-entity upgrade progress; running and queued transitions are already paid."""

    tier: int = 1
    remaining_ticks: int = 0
    queued_count: int = 0


@dataclass(slots=True)
class ProductionDeployment:
    """Factory intent for subsequent production, independent of its current queue."""

    target: PolygonRegion | PolylineTarget
    auto_repair: bool = False
    defend_automation_id: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "target": target_to_dict(self.target),
            "auto_repair": self.auto_repair,
            "defend_automation_id": self.defend_automation_id,
        }


class OrderKind(StrEnum):
    MOVE = "move"
    ATTACK = "attack"
    REPAIR = "repair"


class UnitOrder(NamedTuple):
    """One pending direct order, with a position for route geometry and display."""

    kind: OrderKind
    position: Point
    target_entity_id: str | None = None
    group_goal: Point | None = None
    formation_goal: Point | None = None
    formation_leg: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind.value,
            "formation_goal": (
                None
                if self.formation_goal is None
                else [self.formation_goal.x, self.formation_goal.y]
            ),
            "formation_leg": self.formation_leg,
            "position": [self.position.x, self.position.y],
            "target_entity_id": self.target_entity_id,
            "group_goal": (
                None if self.group_goal is None else [self.group_goal.x, self.group_goal.y]
            ),
        }


@dataclass(slots=True)
class Entity(EntityState):
    entity_id: str
    kind: EntityKind
    owner_id: str
    position: Point
    health: int = field()
    state: UnitState = UnitState.IDLE
    move_target: Point | None = None
    path: list[Point] = field(default_factory=list)
    path_cost: float = 0.0
    order_queue: list[UnitOrder] = field(default_factory=list)
    formation_group: str | None = None
    formation_offset: Point | None = None
    formation_goal: Point | None = None
    formation_leg: str | None = None
    attack_gather_point: Point | None = None
    last_player_control_tick: int | None = None
    attack_target_id: str | None = None
    pursue_target: bool = False
    repair_target_id: str | None = None
    reclaim_target_id: str | None = None
    attack_cooldown: int = 0
    last_attacker_id: str | None = None
    last_attacked_tick: int | None = None
    progress_target: Point | None = None
    progress_distance: float | None = None
    no_progress_ticks: int = 0
    collision_pressure: int = 0
    route_ticks: int = 0
    hold_anchor: Point | None = None
    recovery_path: list[Point] = field(default_factory=list)
    recovery_retry_tick: int = 0
    contact_wait_ticks: int = 0
    defend_arrived: bool = False
    recovery_blocked_cells: frozenset[Cell] | None = None
    recovery_request_tick: int | None = None
    recovery_released: bool = False
    construction_progress: float | None = None
    upgrade: UpgradeState = field(default_factory=UpgradeState)
    production_deployment: ProductionDeployment | None = None
    _selection_kind: EntityKind | None = field(default=None, init=False, repr=False, compare=False)
    _selection_origin: Point | None = field(default=None, init=False, repr=False, compare=False)
    _selection_center: Point | None = field(default=None, init=False, repr=False, compare=False)

    @property
    def profile(self) -> EntityProfile:
        return (
            self.kind.profile
            if self.upgrade.tier == 1
            else self.kind.upgrades[self.upgrade.tier - 2].profile
        )

    @property
    def next_upgrade(self) -> UpgradeDefinition | None:
        index = self.upgrade.tier - 1
        return self.kind.upgrades[index] if index < len(self.kind.upgrades) else None

    @property
    def next_upgrade_to_queue(self) -> UpgradeDefinition | None:
        index = (
            self.upgrade.tier - 1 + bool(self.upgrade.remaining_ticks) + self.upgrade.queued_count
        )
        return self.kind.upgrades[index] if index < len(self.kind.upgrades) else None

    @property
    def is_complete(self) -> bool:
        return self.construction_progress is None

    def clear_recovery_request(self) -> None:
        """End the return phase when its owning intent is replaced or settled."""
        self.recovery_request_tick = None
        self.recovery_released = False

    @property
    def category(self) -> EntityCategory:
        return self.kind.profile.category

    @property
    def is_movable(self) -> bool:
        return self.kind.profile.movable

    @property
    def speed(self) -> float:
        return self.kind.movement_speed

    @property
    def vision_range(self) -> float:
        return self.kind.profile.vision_range

    @property
    def occupied_cells(self) -> frozenset[Cell]:
        return footprint_cells(self.kind, self.position)

    @property
    def selection_position(self) -> Point:
        position, kind = self.position, self.kind
        if kind in _UNIT_KINDS:
            return position
        cached = self._selection_center
        if (
            cached is not None
            and self._selection_origin is position
            and self._selection_kind is kind
        ):
            return cached
        width, height = kind.profile.footprint
        center = Point(position.x + width / 2, position.y + height / 2)
        self._selection_kind, self._selection_origin, self._selection_center = (
            kind,
            position,
            center,
        )
        return center

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.entity_id,
            "kind": self.kind.value,
            "owner": self.owner_id,
            "position": [self.position.x, self.position.y],
            "health": self.health,
            "construction_progress": self.construction_progress,
            "production_deployment": (
                None if self.production_deployment is None else self.production_deployment.to_dict()
            ),
            "upgrade": {
                "tier": self.upgrade.tier,
                "remaining_ticks": self.upgrade.remaining_ticks,
                "queued_count": self.upgrade.queued_count,
            },
            "state": self.state.value,
            "move_target": (
                None if self.move_target is None else [self.move_target.x, self.move_target.y]
            ),
            "path": [[point.x, point.y] for point in self.path],
            "path_cost": self.path_cost,
            "order_queue": [order.to_dict() for order in self.order_queue],
            "formation_group": self.formation_group,
            "formation_offset": (
                None
                if self.formation_offset is None
                else [self.formation_offset.x, self.formation_offset.y]
            ),
            "formation_goal": (
                None
                if self.formation_goal is None
                else [self.formation_goal.x, self.formation_goal.y]
            ),
            "formation_leg": self.formation_leg,
            "attack_gather_point": (
                None
                if self.attack_gather_point is None
                else [self.attack_gather_point.x, self.attack_gather_point.y]
            ),
            "attack_target_id": self.attack_target_id,
            "last_player_control_tick": self.last_player_control_tick,
            "pursue_target": self.pursue_target,
            "repair_target_id": self.repair_target_id,
            "reclaim_target_id": self.reclaim_target_id,
            "attack_cooldown": self.attack_cooldown,
            "last_attacker_id": self.last_attacker_id,
            "last_attacked_tick": self.last_attacked_tick,
            "progress_target": (
                None
                if self.progress_target is None
                else [self.progress_target.x, self.progress_target.y]
            ),
            "progress_distance": self.progress_distance,
            "no_progress_ticks": self.no_progress_ticks,
            "collision_pressure": self.collision_pressure,
            "route_ticks": self.route_ticks,
            "hold_anchor": (
                None if self.hold_anchor is None else [self.hold_anchor.x, self.hold_anchor.y]
            ),
            "recovery_path": [[p.x, p.y] for p in self.recovery_path],
            "recovery_retry_tick": self.recovery_retry_tick,
            "contact_wait_ticks": self.contact_wait_ticks,
            "defend_arrived": self.defend_arrived,
            "recovery_request_tick": self.recovery_request_tick,
            "recovery_released": self.recovery_released,
            "recovery_blocked_cells": (
                None
                if self.recovery_blocked_cells is None
                else [list(cell) for cell in sorted(self.recovery_blocked_cells)]
            ),
        }


@dataclass(slots=True)
class Projectile:
    projectile_id: str
    source_entity_id: str
    target_entity_id: str
    owner_id: str
    weapon_kind: EntityKind
    position: Point
    destination: Point
    damage: int
    speed: float
    trajectory: list[Point] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.trajectory:
            self.trajectory.append(self.position)

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.projectile_id,
            "source_entity_id": self.source_entity_id,
            "target_entity_id": self.target_entity_id,
            "owner_id": self.owner_id,
            "weapon_kind": self.weapon_kind.value,
            "position": [self.position.x, self.position.y],
            "destination": [self.destination.x, self.destination.y],
            "damage": self.damage,
            "speed": self.speed,
            "trajectory": [[point.x, point.y] for point in self.trajectory],
        }


@dataclass(frozen=True, slots=True)
class ProjectileTrace:
    projectile_id: str
    weapon_kind: EntityKind
    points: tuple[Point, ...]
    expires_tick: int

    def to_dict(self) -> dict[str, object]:
        return {
            "projectile_id": self.projectile_id,
            "weapon_kind": self.weapon_kind.value,
            "points": [[point.x, point.y] for point in self.points],
            "expires_tick": self.expires_tick,
        }
