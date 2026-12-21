"""Deterministic combat targeting and projectile resolution."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from math import ceil, floor, isclose
from typing import TYPE_CHECKING

import numpy as np

import airts._native as _native
from airts.contracts.automations import (
    AutomationKind,
    AutomationStatus,
    defend_parameters,
    patrol_parameters,
)
from airts.contracts.commands import RemoveEntityCommand
from airts.contracts.events import EventType
from airts.contracts.spatial import Point, distance_to_target
from airts.navigation.pathfinding import PathfindingError, PathResult, RouteAllowance, RouteDeferred
from airts.navigation.spatial_index import GroupedSpatialIndex, SpatialIndex
from airts.systems import automation_execution, combat_geometry, formations, movement, opponent_ai
from airts.world._numeric import FloatArray, IntArray, WordArray
from airts.world.entities import (
    SHELL_BLAST_TICKS,
    Entity,
    OrderKind,
    Projectile,
    ProjectileTrace,
    UnitState,
)
from airts.world.units.catalog import EntityKind
from airts.world.visibility import unpack_masks

if TYPE_CHECKING:
    from airts.simulation import Simulation


type BattleQuery = Callable[
    [int, int, FloatArray, IntArray, FloatArray, list[list[bool]]], tuple[IntArray, WordArray]
]


class CombatWorkspace:
    """Derived per-tick scratch. The projectile pass rebuilds incoming damage."""

    def __init__(self) -> None:
        self.incoming: dict[str, dict[str, int]] = defaultdict(dict)
        self.rows = np.empty((0, 3), dtype=np.float64)
        self.groups = np.empty(0, dtype=np.int64)
        self.radii = np.empty(0, dtype=np.float64)

    def prepare(self, count: int) -> tuple[FloatArray, IntArray, FloatArray]:
        if count > len(self.rows):
            capacity = max(128, count, 2 * len(self.rows))
            self.rows = np.empty((capacity, 3), dtype=np.float64)
            self.groups = np.empty(capacity, dtype=np.int64)
            self.radii = np.empty(capacity, dtype=np.float64)
        return self.rows[:count], self.groups[:count], self.radii[:count]


@dataclass(slots=True)
class _AttackRouteBudget:
    """One bounded search/materialization allowance for all pursuit groups this tick."""

    search: RouteAllowance
    attempts: int = 256
    cells: int = 32_768

    def admit(self) -> bool:
        if self.attempts <= 0 or self.cells <= 0:
            return False
        self.attempts -= 1
        return True

    def account(self, path: PathResult) -> None:
        self.cells -= len(path.cells)


# Adjacent cells extend by at most one tile from either edge of the
# footprint. This conservative bound includes fractional unit origins.
_INTERACTION_LIMIT_SQUARED = {
    kind: 2.0 * (max(kind.profile.footprint) + 1) ** 2 for kind in EntityKind
}


def _stop_approach(entity: Entity) -> None:
    if entity.path or entity.move_target is not None:
        entity.path.clear()
        entity.move_target = None
        movement.reset_movement_liveness(entity)
    entity.state = UnitState.ATTACKING if entity.pursue_target else UnitState.MOVING


def drive_combat(
    simulation: Simulation,
    ordered_entities: list[Entity],
    owners: set[str],
    pursuers: list[Entity],
    query: BattleQuery | None = None,
) -> dict[str, list[int]] | None:
    """Resolve combat and pass the same post-casualty numeric centers to visibility."""
    entities = simulation.entities
    formation_attacks: dict[tuple[str, str], list[Entity]] = {}
    recent = simulation.tick - 2
    fresh_control = False
    # The survivor scan provides only pursuers with control history or a formation leg.
    for entity in pursuers:
        if not fresh_control:
            stamp = entity.last_player_control_tick
            fresh_control = stamp is not None and stamp >= recent
        if entity.formation_leg is not None:
            assert entity.formation_group is not None and entity.attack_target_id is not None
            formation_attacks.setdefault(
                (entity.formation_group, entity.attack_target_id), []
            ).append(entity)
    budget = _AttackRouteBudget(
        simulation._routes.automation_allowance(simulation.COMBAT_PATH_BUDGET, search_limit=8_192),
        attempts=1_024 if fresh_control else 256,
    )
    turn = simulation.tick if fresh_control else opponent_ai.pursuit_turn(simulation)
    if turn is None:
        # Keep direct segments, settled paths and firing available on tactical turns.
        budget.search.search_remaining = 0
        turn = simulation.tick
    if formation_attacks:
        _drive_formation_attacks(simulation, budget, formation_attacks, turn)
    if len(owners) <= 1 and not any(
        unit.attack_gather_point is not None and not unit.pursue_target for unit in ordered_entities
    ):
        for entity in simulation.entities.values():
            if entity.attack_cooldown > 0:
                entity.attack_cooldown -= 1
        return None
    supporters: dict[str, list[Entity]] = defaultdict(list)
    nearest_enemies: dict[str, str] = {}
    firing_targets: dict[str, Entity] = {}
    route_groups: dict[tuple[str | Point, float], list[int]] = defaultdict(list)
    pending_groups: dict[tuple[str | Point, float], tuple[IntArray, tuple[Point, ...]]] = {}
    blocked_routes: set[str] = set()
    interaction_cache: dict[str, frozenset[tuple[int, int]]] = {}
    fired: dict[str, str] = {}
    groups = tuple(sorted(owners))
    labels = {owner: i for i, owner in enumerate(groups)}
    hostiles = {
        owner: tuple(other for other in groups if simulation.are_hostile(other, owner))
        for owner in groups
    }
    locks: dict[str, dict[str, tuple[Entity, Point, float]]] = defaultdict(dict)
    keys: list[str] = []
    workspace = simulation._combat_workspace
    rows, group_numbers, radii = workspace.prepare(len(ordered_entities))

    def resolve(entity: Entity) -> tuple[Entity, Point, float] | None:
        target_id = entity.attack_target_id
        assert target_id is not None
        candidate = entities.get(target_id)
        if candidate is not None and candidate.owner_id in hostiles[entity.owner_id]:
            lock = locks[entity.owner_id][target_id] = (
                candidate,
                candidate.selection_position,
                _INTERACTION_LIMIT_SQUARED[candidate.kind],
            )
            return lock
        entity.attack_target_id = None
        if entity.pursue_target:
            entity.attack_gather_point = None
        return None

    def arrive(entity: Entity) -> None:
        entity.attack_gather_point = None
        if entity.path:
            entity.path.clear()
            movement.finish_path(simulation, entity)
        entity.state = UnitState.STANDBY

    queries_pending = _native.combat(
        ordered_entities,
        {kind: kind.profile for kind in EntityKind},
        labels,
        rows,
        simulation.TICKS_PER_SECOND,
        locks,
        resolve,
        _stop_approach,
        OrderKind.ATTACK,
        lambda target: _interaction_cells(simulation, target, interaction_cache),
        supporters,
        firing_targets,
        route_groups,
        keys,
        radii,
        group_numbers,
        simulation.assignments,
        simulation.tick - simulation.COMBAT_SUPPORT_MANUAL_COOLDOWN_TICKS,
        UnitState.STANDBY,
        arrive,
    )
    masks = None
    width, height = simulation.game_map.width, simulation.game_map.height
    # Bound dispatch and storage for the dense compute grid. Unbounded/sparse
    # maps retain the general spatial index and small batches avoid GPU sync.
    if (
        query is not None
        and queries_pending
        and len(owners) > 1
        and 4096 <= len(keys) <= 1_000_000
        and len(groups) <= 16
        and max(64, width) * height * len(groups) <= 16_777_216
    ):
        targets, words = query(
            width,
            height,
            rows,
            group_numbers,
            radii,
            [[other in hostiles[owner] for other in groups] for owner in groups],
        )
        for row in np.flatnonzero(targets >= 0).tolist():
            nearest_enemies[keys[row]] = keys[targets[row]]
        masks = {owner: unpack_masks(words[label]) for owner, label in labels.items()}
    elif queries_pending and len(owners) > 1:
        owner_index = simulation._combat_index
        if owner_index is None:
            owner_index = GroupedSpatialIndex()
            simulation._combat_index = owner_index
        owner_index.refresh(keys, groups, rows, group_numbers)
        for owner, label in labels.items():
            if not hostiles[owner]:
                continue
            selected = np.flatnonzero((group_numbers == label) & (radii >= 0))
            if not len(selected):
                continue
            queries = rows[selected]
            queries[:, 2] = radii[selected]
            for row, candidate in owner_index.nearest_matches(queries, hostiles[owner]):
                nearest_enemies[keys[selected[row]]] = candidate
    obstacles = simulation._building_cells() if route_groups else frozenset()
    for group, seekers in route_groups.items():
        destination, radius = group
        goals = (
            combat_geometry.arrival_points(simulation, destination, radius, obstacles)
            if isinstance(destination, Point)
            else combat_geometry.firing_approach_points(
                simulation, ordered_entities[seekers[0]], entities[destination]
            )
        )
        members = np.asarray(seekers, dtype=np.int64)
        reachable = simulation._routes.can_reach_many(rows[members, :2], goals, obstacles)
        if not reachable.all():
            blocked_routes.update(map(keys.__getitem__, members[~reachable].tolist()))
            members = members[reachable]
        if len(members):
            pending_groups[group] = members, goals
    # A route claim admits a shared target/range group, not a single follower.
    # Rotate groups for fairness; a newly issued player order gets first response.
    ordered = sorted(
        pending_groups,
        key=lambda item: (
            (0, item[0], item[1])
            if isinstance(item[0], str)
            else (1, item[0].y, item[0].x, item[1])
        ),
    )
    if ordered:
        offset = turn % len(ordered)
        ordered = ordered[offset:] + ordered[:offset]
    if fresh_control and len(ordered) > 1:
        ordered.sort(
            key=lambda group: (
                not any(
                    (stamp := ordered_entities[i].last_player_control_tick) is not None
                    and stamp >= simulation.tick - 1
                    for i in pending_groups[group][0]
                )
            )
        )
    for group in ordered:
        if budget.attempts <= 0 or budget.cells <= 0 or not simulation._routes.claim_combat_route():
            break
        destination, _ = group
        members, goals = pending_groups[group]
        # Members are in stable ID order. Let the rotating leader search first,
        # then prefer closer followers that can use the settled reverse field.
        center = (
            destination
            if isinstance(destination, Point)
            else entities[destination].selection_position
        )
        starts = rows[members, :2]
        offsets_x, offsets_y = starts[:, 0] - center.x, starts[:, 1] - center.y
        distances = offsets_x * offsets_x + offsets_y * offsets_y
        distances[turn % len(members)] = -1.0
        order = np.argsort(distances, kind="stable")
        # All members contribute to the approach center, but only the admitted
        # prefix needs Python objects for route submission.
        x, y = starts[order].T
        origin = Point(sum(x.tolist()) / len(x), sum(y.tolist()) / len(y))
        admitted = members[order[: budget.attempts]].tolist()
        _route_attack_group(
            simulation, [ordered_entities[i] for i in admitted], origin, goals, budget
        )
    incoming = workspace.incoming
    # Only candidates and failed routes need the firing pass. Stable ID order
    # retains projectile IDs and diagnostic/event order across save restoration.
    for entity_id in sorted(firing_targets.keys() | nearest_enemies.keys() | blocked_routes):
        attacker = simulation.entities[entity_id]
        attacker_position = attacker.selection_position
        if entity_id in blocked_routes:
            if attacker.state is not UnitState.WAITING:
                simulation.events.record(
                    simulation.tick,
                    EventType.PATHFINDING_FAILED,
                    entity_id,
                    operation="combat",
                    reason="NO_REACHABLE_FIRING_POSITION",
                    target_id=attacker.attack_target_id,
                )
            attacker.state = UnitState.WAITING
            attacker.path.clear()
            attacker.move_target = None
            movement.reset_movement_liveness(attacker)
        firing_target = firing_targets.get(entity_id)
        if firing_target is None:
            firing_target = simulation.entities.get(nearest_enemies.get(entity_id, ""))
        if firing_target is None:
            continue
        if not attacker.pursue_target:
            attacker.attack_target_id = firing_target.entity_id
        profile = attacker.kind.profile
        speed = profile.projectile_speed
        if attacker.attack_cooldown or speed <= 0:
            continue
        if not profile.splash_radius:
            # Explicit human focus wins. An AI can fire past a covered target
            # without releasing its strategic lock or changing its route.
            damage = incoming[attacker.owner_id]
            if damage.get(firing_target.entity_id, 0) >= firing_target.health:
                # Support and patrol pursuit have no commanded gather point.
                # Stationary weapons instead retain an in-range attack lock.
                focused = (
                    attacker.owner_id not in simulation.opponents
                    and (
                        attacker.pursue_target
                        and attacker.attack_gather_point is not None
                        or not profile.movable
                        and attacker.state is UnitState.ATTACKING
                    )
                    and entity_id in firing_targets
                )
                if not focused:
                    alternative = _open_target(
                        simulation, attacker, damage, hostiles[attacker.owner_id]
                    )
                    if alternative is None:
                        continue
                    firing_target = alternative
                    if not attacker.pursue_target:
                        attacker.attack_target_id = firing_target.entity_id
            key = firing_target.entity_id
            damage[key] = damage.get(key, 0) + profile.attack_damage
        destination = firing_target.selection_position
        if profile.splash_radius > 0:
            destination = combat_geometry.predicted_impact_point(
                attacker_position,
                destination,
                movement.observed_velocity(simulation, firing_target),
                speed,
                simulation.game_map.width,
                simulation.game_map.height,
            )
        projectile_id = f"projectile_{simulation._next_projectile_number:06d}"
        simulation._next_projectile_number += 1
        projectile = Projectile(
            projectile_id=projectile_id,
            source_entity_id=attacker.entity_id,
            target_entity_id=firing_target.entity_id,
            owner_id=attacker.owner_id,
            weapon_kind=attacker.kind,
            position=attacker_position,
            destination=destination,
            damage=profile.attack_damage,
            speed=speed,
        )
        simulation.projectiles[projectile_id] = projectile
        fired[entity_id] = firing_target.entity_id
        attacker.attack_cooldown = profile.attack_interval_ticks
        simulation.events.record(
            simulation.tick,
            EventType.PROJECTILE_LAUNCHED,
            attacker.entity_id,
            projectile_id=projectile_id,
            target_id=firing_target.entity_id,
            damage=projectile.damage,
            position=[projectile.position.x, projectile.position.y],
        )
    _join_nearby_combat(simulation, supporters, fired)
    if masks is not None:
        return masks
    return {
        owner: simulation.visibility.source_masks(owner, rows[group_numbers == label])
        for owner, label in labels.items()
    }


def _open_target(
    simulation: Simulation, attacker: Entity, incoming: dict[str, int], hostiles: tuple[str, ...]
) -> Entity | None:
    """Search locally only when the normal CPU/GPU choice has lethal fire incoming."""
    center = attacker.selection_position
    reach = attacker.kind.profile.attack_range
    candidates = simulation.occupancy.occupants_in(
        floor(center.x - reach),
        floor(center.y - reach),
        floor(center.x + reach) + 1,
        floor(center.y + reach) + 1,
    )
    best: Entity | None = None
    limit = reach * reach
    for key in candidates:
        unit = simulation.entities[key]
        if unit.owner_id not in hostiles or incoming.get(key, 0) >= unit.health:
            continue
        point = unit.selection_position
        dx, dy = point.x - center.x, point.y - center.y
        distance = dx * dx + dy * dy
        if distance < limit or distance == limit and (best is None or key < best.entity_id):
            limit, best = distance, unit
    return best


def _drive_formation_attacks(
    simulation: Simulation,
    budget: _AttackRouteBudget,
    groups: dict[tuple[str, str], list[Entity]],
    turn: int,
) -> None:
    ordered = sorted(groups.items())
    offset = turn % len(ordered)
    for (_, target_id), members in ordered[offset:] + ordered[:offset]:
        if budget.attempts <= 0 or budget.cells <= 0:
            break
        target = simulation.entities.get(target_id)
        if target is None:
            continue
        goal = members[0].formation_goal
        assert goal is not None
        # Keep a valid firing station until the target leaves its weapon envelope.
        # Refresh moving-target routes no more often than ordinary pursuit does.
        can_fire = any(
            formations.slot(e).distance_to(target.selection_position) <= e.profile.attack_range
            for e in members
        )
        claimed = False
        if not can_fire and (
            not any(e.path for e in members)
            or max(e.route_ticks for e in members) >= simulation.TICKS_PER_SECOND
        ):
            if not simulation._routes.claim_combat_route():
                break
            claimed = True
            try:
                goal = formations.attack_goal(simulation, members, target)
            except PathfindingError as error:
                for entity in members:
                    if entity.state is not UnitState.WAITING:
                        simulation.events.record(
                            simulation.tick,
                            EventType.PATHFINDING_FAILED,
                            entity.entity_id,
                            operation="formation_attack",
                            reason=str(error),
                            target_id=target_id,
                        )
                    entity.path.clear()
                    entity.move_target = None
                    movement.reset_movement_liveness(entity)
                    entity.state = UnitState.WAITING
                continue
            if goal != members[0].formation_goal:
                for entity in members:
                    entity.formation_goal = goal
                    entity.path.clear()
                    entity.move_target = None
                    movement.reset_movement_liveness(entity)
        pending = []
        for entity in members:
            if not entity.path:
                if entity.position.distance_to(formations.slot(entity)) > 0.04:
                    pending.append(entity)
                else:
                    entity.state = UnitState.ATTACKING
        if pending:
            offset = turn % len(pending)
            pending = pending[offset:] + pending[:offset]
        if pending and not claimed and not simulation._routes.claim_combat_route():
            break
        for entity in pending:
            if not budget.admit():
                break
            assert entity.formation_offset is not None
            destination = Point(
                goal.x + entity.formation_offset.x, goal.y + entity.formation_offset.y
            )
            try:
                route = movement.plan_group_paths(
                    simulation,
                    (entity.entity_id,),
                    {entity.entity_id: destination},
                    shared_goal=goal,
                    compact_approach=False,
                    allowance=budget.search,
                )[entity.entity_id]
            except RouteDeferred:
                continue
            except PathfindingError as error:
                if entity.state is not UnitState.WAITING:
                    simulation.events.record(
                        simulation.tick,
                        EventType.PATHFINDING_FAILED,
                        entity.entity_id,
                        operation="formation_attack",
                        reason=str(error),
                        target_id=target_id,
                    )
                entity.state = UnitState.WAITING
                continue
            budget.account(route)
            movement.start_path(
                simulation, entity, destination, route, "formation_attack", UnitState.ATTACKING
            )


def _join_nearby_combat(
    simulation: Simulation,
    supporters: dict[str, list[Entity]],
    fired: dict[str, str],
) -> None:
    if not fired:
        return
    sources_by_owner: dict[str, dict[str, Point]] = {}
    incoming = simulation._combat_workspace.incoming
    for key, target_id in fired.items():
        source_owner = simulation.entities[key].owner_id
        if incoming[source_owner].get(target_id, 0) >= simulation.entities[target_id].health:
            continue
        sources_by_owner.setdefault(source_owner, {})[key] = simulation.entities[
            key
        ].selection_position
    for owner in sorted(supporters):
        if not supporters[owner]:
            continue
        sources = {
            key: point
            for source_owner, shots in sources_by_owner.items()
            if not simulation.are_hostile(source_owner, owner)
            for key, point in shots.items()
        }
        if not sources:
            continue
        # The native scan keeps the original ID order and excludes protected
        # manual orders. Assigned units still require live controller checks.
        ids = []
        for entity in supporters[owner]:
            key = entity.entity_id
            if key in fired:
                continue
            assigned = simulation.assignments.get(key)
            if assigned is not None:
                automation = simulation.automations[assigned]
                if automation.status is not AutomationStatus.ACTIVE or automation.kind not in {
                    AutomationKind.PATROL,
                    AutomationKind.DEFEND,
                }:
                    continue
            ids.append(key)
        if not ids:
            continue
        nearby = SpatialIndex(sources).nearest_many(
            tuple(
                (simulation.entities[key].selection_position, simulation.COMBAT_SUPPORT_RADIUS)
                for key in ids
            )
        )
        for key, source in zip(ids, nearby, strict=True):
            if source is None:
                continue
            entity = simulation.entities[key]
            target = simulation.entities[fired[source]]
            if not simulation.are_hostile(target.owner_id, owner):
                continue
            assigned = simulation.assignments.get(key)
            if assigned is not None:
                automation = simulation.automations[assigned]
                if automation.status is not AutomationStatus.ACTIVE:
                    continue
                if automation.kind is AutomationKind.PATROL:
                    parameters = patrol_parameters(automation)
                    if (
                        distance_to_target(target.selection_position, parameters.target)
                        > simulation.PATROL_PURSUIT_RADIUS
                    ):
                        continue
                    automation_execution.interrupt_patrol(entity, parameters)
                elif automation.kind is AutomationKind.DEFEND:
                    station = defend_parameters(automation).stations[key]
                    if (
                        target.selection_position.distance_to(station)
                        > simulation.DEFEND_PURSUIT_RADIUS
                    ):
                        continue
                    entity.clear_recovery_request()
                else:
                    continue
            entity.path.clear()
            entity.move_target = None
            entity.attack_target_id = target.entity_id
            entity.pursue_target = True
            entity.state = UnitState.ATTACKING
            movement.reset_movement_liveness(entity)
            simulation.events.record(
                simulation.tick,
                EventType.COMBAT_SUPPORT_JOINED,
                key,
                source_id=source,
                target_id=target.entity_id,
            )


def drive_projectiles(simulation: Simulation) -> None:
    """Advance live projectiles and retain bounded visual traces."""

    incoming = simulation._combat_workspace.incoming
    incoming.clear()
    with simulation._batch_entity_removals():
        simulation.projectile_traces = [
            trace for trace in simulation.projectile_traces if trace.expires_tick > simulation.tick
        ]
        for projectile_id in sorted(simulation.projectiles):
            projectile = simulation.projectiles.get(projectile_id)
            if projectile is None:
                continue
            splash_radius = projectile.weapon_kind.profile.splash_radius
            target = (
                simulation.entities.get(projectile.target_entity_id) if splash_radius == 0 else None
            )
            if (
                splash_radius == 0
                and target is not None
                and simulation.are_hostile(target.owner_id, projectile.owner_id)
            ):
                projectile.destination = target.selection_position
            destination = projectile.destination
            distance = projectile.position.distance_to(destination)
            maximum_step = projectile.speed * simulation.TICK_SECONDS
            if distance <= maximum_step or isclose(distance, maximum_step):
                projectile.position = destination
                projectile.trajectory.append(destination)
                if splash_radius > 0:
                    impact_shell(simulation, projectile)
                elif target is None or not simulation.are_hostile(
                    target.owner_id, projectile.owner_id
                ):
                    finish_projectile(simulation, projectile)
                else:
                    impact_projectile(simulation, projectile, target)
                continue
            if target is not None:
                damage = incoming[projectile.owner_id]
                key = target.entity_id
                damage[key] = damage.get(key, 0) + projectile.damage
            fraction = maximum_step / distance
            projectile.position = Point(
                projectile.position.x + (destination.x - projectile.position.x) * fraction,
                projectile.position.y + (destination.y - projectile.position.y) * fraction,
            )
            projectile.trajectory.append(projectile.position)


def impact_projectile(simulation: Simulation, projectile: Projectile, target: Entity) -> None:
    """Apply one authoritative impact and remove a destroyed target."""

    simulation.events.record(
        simulation.tick,
        EventType.PROJECTILE_IMPACT,
        projectile.projectile_id,
        source_id=projectile.source_entity_id,
        target_id=target.entity_id,
        damage=projectile.damage,
        target_health=max(0, target.health - projectile.damage),
        position=[projectile.position.x, projectile.position.y],
    )
    damage_projectile_target(simulation, projectile, target, projectile.damage)
    finish_projectile(simulation, projectile)


def impact_shell(simulation: Simulation, projectile: Projectile) -> None:
    """Explode at the launch-time destination, even if the original target is gone."""

    radius = projectile.weapon_kind.profile.splash_radius
    simulation.events.record(
        simulation.tick,
        EventType.PROJECTILE_IMPACT,
        projectile.projectile_id,
        source_id=projectile.source_entity_id,
        damage=projectile.damage,
        splash_radius=radius,
        position=[projectile.position.x, projectile.position.y],
    )
    center = projectile.destination
    candidates = simulation.occupancy.occupants_in(
        floor(center.x - radius),
        floor(center.y - radius),
        floor(center.x + radius) + 1,
        floor(center.y + radius) + 1,
    )
    for entity_id in sorted(candidates):
        target = simulation.entities.get(entity_id)
        if target is None or not simulation.are_hostile(target.owner_id, projectile.owner_id):
            continue
        distance = target.selection_position.distance_to(projectile.destination)
        if distance >= radius:
            continue
        damage = ceil(projectile.damage * (1 - distance / radius))
        damage_projectile_target(simulation, projectile, target, damage)
    finish_projectile(simulation, projectile)


def damage_projectile_target(
    simulation: Simulation, projectile: Projectile, target: Entity, damage: int
) -> None:
    """Share damage attribution, casualty removal and control cleanup for every victim."""

    target.health = max(0, target.health - damage)
    source_alive = projectile.source_entity_id in simulation.entities
    target.last_attacker_id = projectile.source_entity_id if source_alive else None
    target.last_attacked_tick = simulation.tick if source_alive else None
    simulation.events.record(
        simulation.tick,
        EventType.COMBAT_ATTACK,
        projectile.source_entity_id,
        projectile_id=projectile.projectile_id,
        target_id=target.entity_id,
        damage=damage,
        target_health=target.health,
    )
    if target.health == 0:
        simulation.events.record(
            simulation.tick,
            EventType.ENTITY_DESTROYED,
            target.entity_id,
            attacker_id=projectile.source_entity_id,
            projectile_id=projectile.projectile_id,
        )
        simulation._remove_entity(RemoveEntityCommand(target.entity_id, "COMBAT_DESTROYED"))


def finish_projectile(simulation: Simulation, projectile: Projectile) -> None:
    """Retire a projectile and publish its deterministic trace."""

    simulation.projectiles.pop(projectile.projectile_id, None)
    simulation.projectile_traces.append(
        ProjectileTrace(
            projectile.projectile_id,
            projectile.weapon_kind,
            tuple(projectile.trajectory),
            simulation.tick
            + (
                SHELL_BLAST_TICKS
                if projectile.weapon_kind.profile.splash_radius > 0
                else simulation.TICKS_PER_SECOND
            ),
        )
    )


def _route_attack_group(
    simulation: Simulation,
    members: list[Entity],
    center: Point,
    goals: tuple[Point, ...],
    budget: _AttackRouteBudget,
) -> None:
    """Start cheap followers together; expensive field expansion stays bounded and shared."""
    if not goals:
        return
    approach = min(goals, key=lambda p: (p.distance_to(center), p.y, p.x))
    blocked = simulation._building_cells()
    for attacker in members:
        if not budget.admit():
            break
        key = attacker.entity_id
        path = simulation._routes.segment_path(attacker.position, approach, blocked)
        point = approach
        if path is None:
            try:
                point, path = simulation._routes.shared_path_to_any(
                    attacker.position, goals, blocked, allowance=budget.search
                )
            except RouteDeferred:
                continue
            except PathfindingError as error:
                if attacker.state is not UnitState.WAITING:
                    simulation.events.record(
                        simulation.tick,
                        EventType.PATHFINDING_FAILED,
                        key,
                        operation="combat",
                        reason=str(error),
                        target_id=attacker.attack_target_id,
                    )
                attacker.state = UnitState.WAITING
                continue
        budget.account(path)
        movement.start_path(
            simulation,
            attacker,
            point,
            path,
            "combat",
            UnitState.ATTACKING if attacker.pursue_target else UnitState.MOVING,
        )


def _interaction_cells(
    simulation: Simulation,
    target: Entity,
    cache: dict[str, frozenset[tuple[int, int]]],
) -> frozenset[tuple[int, int]]:
    cells = cache.get(target.entity_id)
    if cells is None:
        cells = frozenset(
            simulation.game_map.cell_for(point) for point in simulation._interaction_points(target)
        )
        cache[target.entity_id] = cells
    return cells
