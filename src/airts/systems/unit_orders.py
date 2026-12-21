"""FIFO execution of direct movement, attack and builder repair orders."""

from __future__ import annotations

from typing import TYPE_CHECKING

import airts._native as _native
from airts.contracts.commands import AttackCommand, RepairBuildingCommand
from airts.contracts.events import EventType
from airts.navigation.pathfinding import PathfindingError, RouteDeferred
from airts.systems import automation_assignments, formations, movement
from airts.world.entities import OrderKind, UnitOrder, UnitState

if TYPE_CHECKING:
    from airts.simulation import Simulation


QUEUED_SEARCH_CELL_BUDGET = 8_192


def continuing_ids(simulation: Simulation, entity_ids: tuple[str, ...]) -> frozenset[str]:
    """Finite direct work may finish before an appended order starts."""
    return frozenset(
        key
        for key in entity_ids
        if key not in simulation.assignments
        and (
            simulation.entities[key].path
            or simulation.entities[key].order_queue
            or simulation.entities[key].pursue_target
            or simulation.entities[key].attack_gather_point is not None
            or simulation.entities[key].repair_target_id is not None
            or simulation.entities[key].reclaim_target_id is not None
        )
    )


def append_target_order(
    simulation: Simulation, entity_ids: tuple[str, ...], order: UnitOrder
) -> None:
    continuing = continuing_ids(simulation, entity_ids)
    replacing = tuple(key for key in entity_ids if key not in continuing)
    automation_assignments.manual_override_many(simulation, replacing)
    for key in replacing:
        entity = simulation.entities[key]
        entity.path.clear()
        entity.move_target = None
        entity.state = UnitState.IDLE
        movement.reset_movement_liveness(entity)
    for key in entity_ids:
        simulation.entities[key].order_queue.append(order)


def drive_order_queues(simulation: Simulation) -> None:
    pending = sorted(
        entity.entity_id
        for entity in _native.queued_units(simulation.entities)
        if not entity.path
        and not entity.pursue_target
        and entity.attack_gather_point is None
        and entity.repair_target_id is None
        and entity.reclaim_target_id is None
        and entity.entity_id not in simulation.assignments
    )
    if not pending:
        return
    if any(simulation.entities[key].formation_leg is not None for key in pending):
        waiting = formations.waiting_members(simulation)
        pending = [key for key in pending if key not in waiting]
        if not pending:
            return
    offset = simulation.tick % len(pending)
    allowance = simulation._routes.automation_allowance(
        simulation.GATHERING_PATH_BUDGET, search_limit=QUEUED_SEARCH_CELL_BUDGET
    )
    ordered = pending[offset:] + pending[:offset]
    attacks: dict[tuple[str, str | None], list[str]] = {}
    batches: list[list[str]] = []
    for key in ordered:
        full = len(batches) >= simulation.GATHERING_PATH_BUDGET
        if full and not attacks:
            break
        entity = simulation.entities[key]
        order = entity.order_queue[0]
        if order.kind is OrderKind.ATTACK:
            group = (entity.owner_id, order.target_entity_id)
            if group not in attacks:
                if full:
                    continue
                attacks[group] = []
                batches.append(attacks[group])
            attacks[group].append(key)
        elif not full:
            batches.append([key])
    for batch in batches:
        key = batch[0]
        entity = simulation.entities[key]
        order = entity.order_queue[0]
        if order.kind is OrderKind.MOVE:
            if not allowance.available:
                continue
            try:
                route = movement.plan_group_paths(
                    simulation,
                    (key,),
                    {key: order.position},
                    shared_goal=order.group_goal,
                    compact_approach=order.group_goal is not None and order.formation_goal is None,
                    allowance=allowance,
                )[key]
            except RouteDeferred:
                continue
            except PathfindingError as error:
                if entity.state is not UnitState.WAITING:
                    simulation.events.record(
                        simulation.tick,
                        EventType.PATHFINDING_FAILED,
                        key,
                        operation="queued_move",
                        reason=str(error),
                        target=[order.position.x, order.position.y],
                    )
                entity.state = UnitState.WAITING
                continue
            # Planning does not claim routes. Charge only completed plans so a
            # deferred search cannot consume another controller's route capacity.
            allowance.claim()
            entity.order_queue.pop(0)
            movement.start_path(
                simulation, entity, order.position, route, "human_queue", UnitState.MOVING
            )
            entity.formation_goal = order.formation_goal
            entity.formation_leg = order.formation_leg
            continue
        assert order.target_entity_id is not None
        command: AttackCommand | RepairBuildingCommand = (
            AttackCommand(tuple(batch), order.target_entity_id, entity.owner_id)
            if order.kind is OrderKind.ATTACK
            else RepairBuildingCommand((key,), order.target_entity_id, entity.owner_id)
        )
        # Give the canonical command boundary only the active order. Its ordinary
        # replacement cleanup must not cancel the pending FIFO tail.
        tails = {member: simulation.entities[member].order_queue[1:] for member in batch}
        for member in batch:
            simulation.entities[member].order_queue = []
        result = simulation._execute_command(command, record=False)
        for member in batch:
            simulation.entities[member].order_queue = tails[member]
            if not result.accepted:
                simulation.events.record(
                    simulation.tick,
                    EventType.ORDER_SKIPPED,
                    member,
                    kind=order.kind.value,
                    target_entity_id=order.target_entity_id,
                    reason=result.reason,
                )
