"""Deterministic command, automation, spatial-grounding, and simulation runtime."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from gc import collect as collect_garbage
from math import sqrt

import airts._native as _native
from airts.contracts.automations import (
    Automation,
    AutomationKind,
    AutomationStatus,
    ConstructionParameters,
    area_coverage_order,
    assign_formation_slots,
    target_center,
    target_contains,
    warm_formation_matching,
)
from airts.contracts.automations import (
    production_parameters as _production_parameters,
)
from airts.contracts.commands import (
    AttackCommand,
    CancelUpgradeCommand,
    Command,
    CommandResult,
    CreateConstructionCommand,
    CreateDefendCommand,
    CreateEconomyCommand,
    CreatePatrolCommand,
    CreateProductionBatchCommand,
    CreateProductionCommand,
    CreateReinforcementCommand,
    CreateRepairAndReturnCommand,
    CreateSpatialReferenceCommand,
    DeleteRegionCommand,
    DeleteSpatialReferenceCommand,
    EditSpatialReferenceCommand,
    HoldPositionCommand,
    ModifyAutomationCommand,
    MoveCommand,
    PauseAutomationCommand,
    ReclaimBuildingCommand,
    ReduceProductionCommand,
    RemoveEntityCommand,
    RenameRegionCommand,
    RepairBuildingCommand,
    ResumeAutomationCommand,
    SetAIIncomeMultiplierCommand,
    SetDeveloperModeCommand,
    SetFormationCommand,
    SetProductionDefenseCommand,
    SetSelectionCommand,
    StopCommand,
    UpgradeEntityCommand,
    ValidationFailure,
    ValidationPhase,
    command_to_dict,
)
from airts.contracts.events import EventLog, EventType
from airts.contracts.spatial import (
    GroundingSelection,
    Point,
    PointTarget,
    SpatialStore,
    SpatialTarget,
)
from airts.navigation.collision.geometry import collision_radius
from airts.navigation.collision.solver import warm_collision_kernel
from airts.navigation.pathfinding import PathfindingError, PathResult, RoutingService
from airts.navigation.spatial_index import GroupedSpatialIndex, SpatialIndex, warm_spatial_index
from airts.systems import (
    automation_assignments,
    automation_control,
    automation_execution,
    automation_lifecycle,
    automation_runtime,
    combat_geometry,
    command_handlers,
    opponent_ai,
    production_orders,
    spatial_commands,
    unit_orders,
)
from airts.systems import combat as combat_system
from airts.systems import construction as construction_system
from airts.systems import economy as economy_system
from airts.systems import movement as movement_system
from airts.systems import production as production_system
from airts.systems import reclamation as reclamation_system
from airts.systems import repair as repair_system
from airts.systems import skirmish as skirmish_system
from airts.systems import upgrades as upgrade_system
from airts.systems.assignment_state import state_for_assignment
from airts.systems.repair_positions import service_route
from airts.systems.spawning import factory_exit_cells
from airts.world._numeric import BoolArray
from airts.world.entities import (
    Entity,
    Projectile,
    ProjectileTrace,
    UnitState,
)
from airts.world.map import Cell, GameMap, OccupancyGrid, Terrain
from airts.world.opponents import OpponentState
from airts.world.units.catalog import EntityKind
from airts.world.units.schema import EntityCategory
from airts.world.visibility import VisibilitySystem


@dataclass(frozen=True, slots=True)
class _GatheringSlots:
    radius: float
    points: tuple[Point, ...]


def _production_order(job: Automation) -> tuple[bool, int, str]:
    return _production_parameters(job).continuous, job.created_tick, job.automation_id


class Simulation:
    LARGE_SCENE_GC_ENTITY_THRESHOLD = 512
    LARGE_SCENE_GC_CELL_THRESHOLD = 256 * 256
    TICKS_PER_SECOND = 10
    TICK_SECONDS = 1.0 / TICKS_PER_SECOND
    NO_PROGRESS_YIELD_TICKS = 30
    DESTINATION_REPATH_TICKS = 50
    MIN_PROGRESS_DISTANCE = 0.02
    DEFEND_RESPONSE_RADIUS = 4.0
    DEFEND_PURSUIT_RADIUS = 7.0
    PATROL_PURSUIT_RADIUS = 7.0
    COMBAT_SUPPORT_RADIUS = 8.0
    COMBAT_SUPPORT_MANUAL_COOLDOWN_TICKS = 5 * TICKS_PER_SECOND
    DEFEND_ATTACK_MEMORY_TICKS = 30
    DEFEND_STATION_TOLERANCE = 0.05
    DEFEND_FORMATION_TOLERANCE = 1.0
    DEFAULT_ENEMY_SPAWN_INTERVAL_TICKS = 10
    DEFAULT_ENEMY_SPAWN_CAP = 100
    AUTOMATION_ROUTE_BUDGET = 16
    TOTAL_AUTOMATION_ROUTE_BUDGET = 32
    GATHERING_PATH_BUDGET = TOTAL_AUTOMATION_ROUTE_BUDGET
    COMBAT_PATH_BUDGET = 16
    GATHERING_CACHE_TARGET_LIMIT = 16
    GATHERING_CACHE_SLOT_LIMIT = 16_384
    CONSTRUCTION_BUILD_TICKS = 20
    CONSTRUCTION_REQUIRED_VALUE = 100.0

    def __init__(
        self,
        game_map: GameMap,
        random_seed: int = 0,
        *,
        ambient_enemy_spawns: bool = False,
        enemy_spawn_interval_ticks: int = DEFAULT_ENEMY_SPAWN_INTERVAL_TICKS,
        enemy_spawn_cap: int = DEFAULT_ENEMY_SPAWN_CAP,
        record_history: bool = True,
    ) -> None:
        if enemy_spawn_interval_ticks <= 0:
            raise ValueError("enemy_spawn_interval_ticks must be positive")
        if enemy_spawn_cap < 0:
            raise ValueError("enemy_spawn_cap cannot be negative")
        self.game_map = game_map
        self._owner_teams = {slot.owner_id: slot.team for slot in game_map.match_slots}
        if game_map.match_slots and ambient_enemy_spawns:
            raise ValueError("ambient enemy spawning is unavailable in team matches")
        self.match_result: int | None = None
        self.opponents = {
            slot.owner_id: OpponentState()
            for slot in game_map.match_slots
            if slot.controller == "ai"
        }
        self._opponent_command_count = 0
        self._opponent_candidate_count = 0
        self._opponent_forecast_count = 0
        self._terrain_obstacles = frozenset(
            (x, y)
            for y, row in enumerate(game_map.terrain)
            for x, terrain in enumerate(row)
            if not terrain.passable
        )
        self.random_seed = random_seed
        self.ambient_enemy_spawns = ambient_enemy_spawns
        self.enemy_spawn_interval_ticks = enemy_spawn_interval_ticks
        self.enemy_spawn_cap = enemy_spawn_cap
        self.tick = 0
        self.developer_mode = False
        self.developer_income_ticks = 0
        self.ai_income_multiplier = 1
        self.entities = {
            spec.entity_id: Entity(
                entity_id=spec.entity_id,
                kind=spec.kind,
                owner_id=spec.owner_id,
                position=spec.position,
                health=spec.kind.profile.max_health,
            )
            for spec in game_map.entities
        }
        self.occupancy = OccupancyGrid(game_map.width, game_map.height)
        for entity in self.entities.values():
            self.occupancy.place(entity.entity_id, entity.occupied_cells)
        self.automations: dict[str, Automation] = {}
        self._live_automation_candidates: tuple[Automation, ...] = ()
        self._production_jobs: dict[str, tuple[Automation, ...]] = {}
        self.assignments: dict[str, str] = {}
        self.suspended_assignments: dict[str, str] = {}
        self.events = EventLog(enabled=record_history)
        self.visibility = VisibilitySystem(game_map)
        self.resources = {
            owner_id: (1000 if game_map.match_slots else 500)
            for owner_id in {entity.owner_id for entity in self.entities.values()}
        }
        self._income_per_second: dict[str, int] = {}
        economy_system.rebuild_income(self)
        self.spatial = SpatialStore()
        self.selection = GroundingSelection()
        self._next_automation_number = 1
        self._next_entity_number = 1
        self._next_projectile_number = 1
        self.projectiles: dict[str, Projectile] = {}
        self.projectile_traces: list[ProjectileTrace] = []
        self._command_history: list[dict[str, object]] = []
        self._command_count = 0
        self._removal_batch: dict[str, Point] | None = None
        self._removal_formations: dict[tuple[str, SpatialTarget], None] = {}
        self._removal_restart_construction = False
        self._movement_workspace = movement_system.MovementWorkspace(self.entities)
        self._movement_blocked: set[str] = set()
        self._movement_step_attempt_count = 0
        self._collision_pair_check_count = 0
        self._contact_candidate_count = 0
        self._contact_component_count = 0
        self._contact_coordination_work = 0
        self._contact_blocked_component_count = 0
        self._movement_replan_count = 0
        self._building_cells_cache: frozenset[Cell] | None = None
        self._blocked_exits: dict[
            str, tuple[EntityKind, tuple[tuple[str, EntityKind, Point], ...]]
        ] = {}
        self._service_areas: dict[str, tuple[Point, ...]] = {}
        self._routes = RoutingService(
            game_map,
            automation_budget=self.TOTAL_AUTOMATION_ROUTE_BUDGET,
            combat_budget=self.COMBAT_PATH_BUDGET,
        )
        self._world = _native.WorldState()
        self._opponent_coverage: dict[
            tuple[str, EntityKind], tuple[Point, list[Point], list[Point], list[Point]]
        ] = {}
        self._opponent_placement_terrain = opponent_ai.PlacementTerrain(game_map)
        self._combat_workspace = combat_system.CombatWorkspace()
        self._combat_index: GroupedSpatialIndex | None = None
        self._firing_approaches: OrderedDict[tuple[EntityKind, Point, float], tuple[Point, ...]] = (
            OrderedDict()
        )
        self._gathering_slot_cache: OrderedDict[
            tuple[SpatialTarget, float, bool], _GatheringSlots
        ] = OrderedDict()
        self._gathering_reachable_cache: OrderedDict[SpatialTarget, BoolArray] = OrderedDict()
        warm_formation_matching()
        warm_collision_kernel()
        warm_spatial_index()
        combat_geometry.warm_firing_geometry()
        opponent_ai.warm_opponent_queries()
        self._update_visibility()
        if (
            len(game_map.entities) >= self.LARGE_SCENE_GC_ENTITY_THRESHOLD
            or game_map.width * game_map.height >= self.LARGE_SCENE_GC_CELL_THRESHOLD
        ):
            # Drain previous-scene and JIT initialization cycles at the non-frame
            # startup boundary, including large maps with a small opening army.
            # Normal automatic collection remains enabled throughout the match.
            collect_garbage()

    @property
    def command_history(self) -> tuple[dict[str, object], ...]:
        return tuple(self._command_history)

    def set_history_recording(self, enabled: bool) -> None:
        """Set local diagnostic recording without changing the authoritative world."""
        self.events.enabled = enabled
        if not enabled:
            self.events.restore([])
            self._command_history.clear()

    @property
    def command_count(self) -> int:
        """Monotonic input revision for presentation and formation command identity."""

        return self._command_count

    @property
    def live_automations(self) -> tuple[Automation, ...]:
        """Automations that still own work and belong in the live management panel."""
        return self._live_jobs()

    def _live_jobs(self, kind: AutomationKind | None = None) -> tuple[Automation, ...]:
        return tuple(
            automation
            for automation in self._live_automation_candidates
            if (kind is None or automation.kind is kind)
            and not automation.status.terminal
            and (automation.entity_ids or automation.has_future_source)
        )

    def _rebuild_live_automations(self, automations: Iterable[Automation]) -> None:
        """Restore live work and per-factory FIFO order from a save."""
        self._live_automation_candidates = tuple(
            sorted(
                (automation for automation in automations if not automation.status.terminal),
                key=lambda automation: (automation.created_tick, automation.automation_id),
                reverse=True,
            )
        )
        jobs: dict[str, list[Automation]] = {}
        for automation in self._live_automation_candidates:
            if automation.kind is AutomationKind.PRODUCTION:
                jobs.setdefault(_production_parameters(automation).factory_id, []).append(
                    automation
                )
        self._production_jobs = {
            factory: tuple(sorted(items, key=_production_order)) for factory, items in jobs.items()
        }

    def _update_live_automation(self, job: Automation) -> None:
        # Keep snapshots immutable for callers iterating during a transition.
        # New jobs usually lead the newest-first panel. Same-tick IDs sort as
        # strings, including across a change in the number of digits.
        live = self._live_automation_candidates
        retiring = job.status.terminal
        if retiring:
            self._live_automation_candidates = tuple(item for item in live if item is not job)
        else:
            key = job.created_tick, job.automation_id
            index = 0
            while index < len(live) and (live[index].created_tick, live[index].automation_id) > key:
                index += 1
            self._live_automation_candidates = live[:index] + (job,) + live[index:]
        if job.kind is not AutomationKind.PRODUCTION:
            return
        factory = _production_parameters(job).factory_id
        queue = self._production_jobs.get(factory, ())
        if retiring:
            queue = tuple(item for item in queue if item is not job)
        else:
            queue = tuple(sorted((*queue, job), key=_production_order))
        if queue:
            self._production_jobs[factory] = queue
        else:
            self._production_jobs.pop(factory, None)

    def production_queue(self, factory_id: str) -> tuple[Automation, ...]:
        """Return one factory's unfinished production jobs in FIFO order."""

        return production_system.factory_production_jobs(self, factory_id)

    def continuous_production(self, factory_id: str) -> Automation | None:
        """Return the factory's current unfinished background production loop."""

        return next(
            (
                automation
                for automation in production_system.factory_production_jobs(self, factory_id)
                if _production_parameters(automation).continuous
            ),
            None,
        )

    @property
    def navigation_field_build_count(self) -> int:
        """Count new grid searches, including temporary single-unit repair fields."""

        return self._routes.field_build_count

    @property
    def navigation_expanded_cell_count(self) -> int:
        """Cells expanded by weighted grid searches since this world was created."""
        return self._routes.expanded_cell_count

    @property
    def automation_route_count(self) -> int:
        """Automation routes admitted by the shared scheduler this tick."""

        return self._routes.automation_route_count

    @property
    def movement_step_attempt_count(self) -> int:
        """Movement controllers evaluated during the most recent tick."""

        return self._movement_step_attempt_count

    @property
    def collision_pair_check_count(self) -> int:
        """Local contact/goal constraints evaluated, including repeated contact sweeps."""

        return self._collision_pair_check_count

    @property
    def contact_candidate_count(self) -> int:
        """Local broadphase candidates, including repeated visits this tick."""
        return self._contact_candidate_count

    @property
    def contact_component_count(self) -> int:
        """Compressed contact components admitted for coordinated release."""
        return self._contact_component_count

    @property
    def contact_coordination_work(self) -> int:
        """Prediction pairs, fringe queue visits and affine member evaluations."""
        return self._contact_coordination_work

    @property
    def contact_blocked_component_count(self) -> int:
        """Compressed components with no certified release seed this tick."""
        return self._contact_blocked_component_count

    @property
    def movement_replan_count(self) -> int:
        """Admitted stalled-path and internal anchor route attempts this tick."""
        return self._movement_replan_count

    def execute(self, command: Command) -> CommandResult:
        controlled_ids = command_handlers.player_controlled_entity_ids(self, command)
        result = self._execute_command(command, record=True)
        if result.accepted:
            for key in controlled_ids:
                self.entities[key].last_player_control_tick = self.tick
        return result

    def are_hostile(self, first_owner: str, second_owner: str) -> bool:
        if first_owner == second_owner:
            return False
        if not self.game_map.match_slots:
            return True
        teams = self._owner_teams
        return not (
            first_owner in teams
            and second_owner in teams
            and teams[first_owner] == teams[second_owner]
        )

    def _execute_command(self, command: Command, *, record: bool) -> CommandResult:
        if record:
            self._command_count += 1
            if self.events.enabled:
                self._command_history.append(
                    {"tick": self.tick, "command": command_to_dict(command)}
                )
        if isinstance(command, UpgradeEntityCommand):
            return upgrade_system.start_upgrade(self, command)
        if isinstance(command, CancelUpgradeCommand):
            return upgrade_system.cancel_upgrade(self, command)
        if isinstance(command, SetDeveloperModeCommand):
            return command_handlers.set_developer_mode(self, command)
        if isinstance(command, SetAIIncomeMultiplierCommand):
            return command_handlers.set_ai_income_multiplier(self, command)
        if isinstance(command, CreateSpatialReferenceCommand):
            return spatial_commands.create_spatial_reference(self, command)
        if isinstance(command, EditSpatialReferenceCommand):
            return spatial_commands.edit_spatial_reference(self, command)
        if isinstance(command, DeleteRegionCommand | DeleteSpatialReferenceCommand):
            return spatial_commands.delete_spatial_reference(self, command)
        if isinstance(command, RenameRegionCommand):
            return spatial_commands.rename_region(self, command)
        if isinstance(command, SetSelectionCommand):
            return spatial_commands.set_selection(self, command)
        if isinstance(command, ModifyAutomationCommand):
            return command_handlers.modify_automation(self, command)
        if isinstance(command, AttackCommand):
            return command_handlers.attack(self, command)
        if isinstance(command, ReclaimBuildingCommand):
            return reclamation_system.reclaim_building(self, command)
        if isinstance(command, RepairBuildingCommand):
            return repair_system.repair_building(self, command)
        if isinstance(command, MoveCommand):
            return command_handlers.move(self, command)
        if isinstance(command, SetFormationCommand):
            return command_handlers.set_formation(self, command)
        if isinstance(command, StopCommand):
            return command_handlers.stop(self, command, hold=False)
        if isinstance(command, HoldPositionCommand):
            return command_handlers.stop(self, command, hold=True)
        if isinstance(command, RemoveEntityCommand):
            return self._remove_entity(command)
        if isinstance(command, CreatePatrolCommand):
            return command_handlers.create_patrol(self, command)
        if isinstance(command, CreateDefendCommand):
            return command_handlers.create_defend(self, command)
        if isinstance(command, CreateProductionCommand):
            return production_system.create_production(self, command)
        if isinstance(command, SetProductionDefenseCommand):
            return production_orders.set_production_defense(self, command)
        if isinstance(command, CreateProductionBatchCommand):
            return production_system.create_production_batch(self, command)
        if isinstance(command, ReduceProductionCommand):
            return production_system.reduce_production(self, command)
        if isinstance(command, CreateConstructionCommand):
            return construction_system.create_construction(self, command)
        if isinstance(command, CreateReinforcementCommand):
            return command_handlers.create_reinforcement(self, command)
        if isinstance(command, CreateRepairAndReturnCommand):
            return command_handlers.create_repair(self, command)
        if isinstance(command, CreateEconomyCommand):
            return command_handlers.create_economy(self, command)
        if isinstance(command, PauseAutomationCommand):
            return automation_control.pause(self, command.automation_id, command.owner_id)
        if isinstance(command, ResumeAutomationCommand):
            return automation_control.resume(self, command.automation_id, command.owner_id)
        return automation_control.cancel(self, command.automation_id, command.owner_id)

    def advance(
        self, ticks: int = 1, *, battle_query: combat_system.BattleQuery | None = None
    ) -> None:
        _native.advance(
            self._world,
            ticks,
            self,
            self._begin_tick,
            movement_system.move_entities,
            combat_system.drive_projectiles,
            self._finish_tick,
            battle_query,
            EntityKind.REPAIR_HUB,
            repair_system.MAX_HEALTH,
        )

    def _begin_tick(self) -> dict[str, Entity] | None:
        if self.game_map.match_slots and self.match_result is not None:
            return None
        self.tick += 1
        self._routes.begin_tick()
        self._movement_step_attempt_count = 0
        self._collision_pair_check_count = 0
        self._contact_candidate_count = 0
        self._contact_component_count = 0
        self._contact_coordination_work = 0
        self._contact_blocked_component_count = 0
        self._movement_replan_count = 0
        self._opponent_command_count = 0
        self._opponent_candidate_count = 0
        self._opponent_forecast_count = 0
        upgrade_system.advance_upgrades(self)
        economy_system.generate_income(self)
        economy_system.generate_developer_income(self)
        economy_system.spawn_ambient_enemy(self)
        if self.game_map.match_slots:
            opponent_ai.drive_opponents(self)
        unit_orders.drive_order_queues(self)
        self._drive_automations()
        repair_system.drive_builders(self)
        reclamation_system.drive_reclamation(self)
        return self.entities

    def _finish_tick(
        self,
        ordered: list[Entity],
        owners: set[str],
        pursuers: list[Entity],
        hubs: list[Entity],
        damaged: list[Entity],
        reclaiming: set[str],
        battle_query: combat_system.BattleQuery | None,
    ) -> None:
        repair_system.drive_hubs(self, hubs, damaged, reclaiming)
        self._update_visibility(
            combat_system.drive_combat(self, ordered, owners, pursuers, battle_query)
        )
        if self.game_map.match_slots:
            self.match_result = skirmish_system.evaluate_result(self, owners)

    def _drive_automations(self) -> None:
        construction_system.start_next_construction(self)
        # Freeze eligibility and order, never the status of a job at dispatch.
        runnable = (AutomationStatus.ACTIVE, AutomationStatus.WAITING)
        jobs = [job for job in self._live_automation_candidates if job.status in runnable]
        if not jobs:
            return
        jobs.sort(key=lambda job: job.automation_id)
        offset = self.tick % len(jobs)
        production = AutomationKind.PRODUCTION
        # Positions and owners are fixed during this pass. Production/construction
        # can add entities between patrols/defenses, so discard snapshots on membership growth.
        queries = automation_execution.AutomationQueries()
        entity_count = len(self.entities)
        for automation in jobs[offset:] + jobs[:offset]:
            if automation.status not in runnable:
                continue
            if automation.kind is production:
                production_system.drive_production(self, automation)
                continue
            if automation.kind in (AutomationKind.PATROL, AutomationKind.DEFEND):
                automation_execution.drive_auto_repair(self, automation)
                if len(self.entities) != entity_count:
                    queries = automation_execution.AutomationQueries()
                    entity_count = len(self.entities)
            if automation.kind is AutomationKind.PATROL:
                automation_execution.drive_patrol(self, automation, queries)
            elif automation.kind is AutomationKind.DEFEND:
                automation_execution.drive_defend(self, automation, queries)
            elif automation.kind is AutomationKind.REINFORCEMENT:
                automation_execution.drive_reinforcement(self, automation)
            elif automation.kind is AutomationKind.ECONOMY:
                economy_system.drive_economy(self, automation)
            elif automation.kind is AutomationKind.CONSTRUCTION:
                construction_system.drive_construction(self, automation)
                # Enemy positions remain valid. Actual membership growth is
                # detected before the next patrol/defense; health/completion
                # changes alone only invalidate builder repair eligibility.
                queries.invalidate_repair_targets()
            else:
                automation_execution.drive_repair(self, automation)

    def remove_entity(self, entity_id: str, reason: str = "ENTITY_REMOVED") -> CommandResult:
        """Submit an authoritative, replayable entity-removal system command."""

        return self.execute(RemoveEntityCommand(entity_id, reason))

    def _remove_entity(self, command: RemoveEntityCommand) -> CommandResult:
        entity_id = command.entity_id
        if entity_id not in self.entities:
            return self._reject_validation(
                "remove_entity",
                ValidationFailure(
                    ValidationPhase.REFERENCE,
                    f"UNKNOWN_ENTITY:{entity_id}",
                    "entity_id",
                ),
            )
        removed_entity = self.entities[entity_id]
        current_id = self.assignments.pop(entity_id, None)
        suspended_id = self.suspended_assignments.pop(entity_id, None)
        if current_id is not None:
            current = self.automations[current_id]
            current.remove_entity(entity_id)
            automation_runtime.refresh_gathering_formation(self, current)
            if current.kind is AutomationKind.PRODUCTION and not current.status.terminal:
                automation_lifecycle.transition(
                    self, current, AutomationStatus.FAILED, "SOURCE_ENTITY_REMOVED"
                )
            else:
                automation_assignments.handle_automation_without_entities(self, current)
        if suspended_id is not None:
            suspended = self.automations[suspended_id]
            suspended.remove_entity(entity_id)
            automation_runtime.refresh_gathering_formation(self, suspended)
            automation_assignments.handle_automation_without_entities(self, suspended)
        # Only construction sites, builders and producers can be referenced
        # by these jobs after current and suspended assignments are detached.
        if (
            removed_entity.category is EntityCategory.BUILDING
            or removed_entity.profile.can_build
            or removed_entity.kind.production_kinds
        ):
            for automation in self._live_automation_candidates:
                if (
                    automation.kind is AutomationKind.CONSTRUCTION
                    and not automation.status.terminal
                    and isinstance(automation.parameters, ConstructionParameters)
                    and automation.parameters.site_entity_id == entity_id
                ):
                    automation_lifecycle.transition(
                        self, automation, AutomationStatus.FAILED, "CONSTRUCTION_DESTROYED"
                    )
                    automation_assignments.release_automation(self, automation)
                elif (
                    automation.kind is AutomationKind.PRODUCTION
                    and not automation.status.terminal
                    and _production_parameters(automation).factory_id == entity_id
                ):
                    automation_lifecycle.transition(
                        self, automation, AutomationStatus.FAILED, "SOURCE_ENTITY_REMOVED"
                    )
                elif (
                    automation.kind is AutomationKind.CONSTRUCTION
                    and not automation.status.terminal
                    and entity_id in automation.entity_ids
                ):
                    automation.remove_entity(entity_id)
                    if not automation.entity_ids:
                        automation_lifecycle.transition(
                            self, automation, AutomationStatus.FAILED, "BUILDER_UNAVAILABLE"
                        )
        self.occupancy.remove(entity_id)
        if removed_entity.is_complete:
            economy_system.change_income(
                self, removed_entity.owner_id, -removed_entity.profile.income_per_second
            )
        del self.entities[entity_id]
        if removed_entity.category is EntityCategory.BUILDING:
            self._invalidate_navigation_cache(removed=removed_entity.occupied_cells)
        if entity_id in self.selection.entity_ids:
            self.selection = GroundingSelection(
                tuple(item for item in self.selection.entity_ids if item != entity_id),
                self.selection.point_ids,
                self.selection.route_ids,
                self.selection.region_ids,
            )
        if self._removal_batch is None:
            self._clear_removed_references({entity_id: removed_entity.selection_position})
        else:
            self._removal_batch[entity_id] = removed_entity.selection_position
        self._movement_blocked.discard(entity_id)
        self.events.record(
            self.tick,
            EventType.ENTITY_REMOVED,
            entity_id,
            previous_automation_id=current_id,
            automation_id=None,
            reason=command.reason,
        )
        if removed_entity.profile.can_build or not removed_entity.is_complete:
            if self._removal_batch is None:
                construction_system.start_next_construction(self)
            else:
                self._removal_restart_construction = True
        return self._accept("remove_entity")

    @contextmanager
    def _batch_entity_removals(self) -> Iterator[None]:
        """Resolve deaths immediately; coordinate survivors once at the phase boundary."""
        assert self._removal_batch is None
        removed_ids: dict[str, Point] = {}
        self._removal_batch = removed_ids
        try:
            yield
        finally:
            self._removal_batch = None
            formations = tuple(self._removal_formations)
            self._removal_formations.clear()
            restart = self._removal_restart_construction
            self._removal_restart_construction = False
            if removed_ids:
                self._clear_removed_references(removed_ids)
            for owner, target in formations:
                automation_runtime.coordinate_shared_defend_stations(self, target, owner)
            if restart:
                construction_system.start_next_construction(self)

    def _clear_removed_references(self, positions: dict[str, Point]) -> None:
        removed_ids = set(positions)
        for opponent in self.opponents.values():
            opponent.remove_entities(removed_ids)
        released: list[Entity] = []
        affected = _native.dependents(self.entities, positions, self.assignments, UnitState.MOVING)
        for key in sorted(affected):
            entity = self.entities[key]
            if entity.order_queue:
                retained_orders = []
                for order in entity.order_queue:
                    if order.target_entity_id in removed_ids:
                        self.events.record(
                            self.tick,
                            EventType.ORDER_SKIPPED,
                            key,
                            kind=order.kind.value,
                            target_entity_id=order.target_entity_id,
                            reason="TARGET_REMOVED",
                        )
                    else:
                        retained_orders.append(order)
                entity.order_queue = retained_orders
            if entity.attack_target_id in removed_ids:
                if entity.formation_leg is not None and entity.order_queue:
                    entity.formation_goal = entity.formation_leg = None
                if (
                    entity.pursue_target
                    and entity.attack_gather_point is not None
                    and not entity.order_queue
                    and entity.formation_leg is None
                    and key not in self.assignments
                ):
                    # The last queued target disappeared in this same batch.
                    entity.attack_gather_point = positions[entity.attack_target_id]
                    entity.attack_target_id = None
                    entity.pursue_target = False
                    entity.state = UnitState.MOVING
                elif entity.pursue_target and key not in self.assignments:
                    released.append(entity)
                elif entity.pursue_target:
                    entity.path.clear()
                    entity.move_target = None
                    entity.state = state_for_assignment(self, entity.entity_id)
                    movement_system.reset_movement_liveness(entity)
                    entity.attack_target_id = None
                    entity.pursue_target = False
                else:
                    entity.attack_target_id = None
            if entity.repair_target_id in removed_ids:
                entity.repair_target_id = None
                if entity.profile.movable and entity.profile.can_repair:
                    entity.path.clear()
                    entity.move_target = None
                    entity.state = UnitState.IDLE
                    movement_system.reset_movement_liveness(entity)
            if entity.reclaim_target_id in removed_ids:
                entity.reclaim_target_id = None
                entity.path.clear()
                entity.move_target = None
                entity.state = UnitState.IDLE
                movement_system.reset_movement_liveness(entity)
            if entity.last_attacker_id in removed_ids:
                entity.last_attacker_id = None
                entity.last_attacked_tick = None
        if released:
            _native.set_attack(released, None, None, frozenset(), UnitState.IDLE)

    def snapshot(self) -> dict[str, object]:
        return self._domain_state() | {
            "map": {"id": self.game_map.map_id, "version": self.game_map.map_version},
            "occupancy": self.occupancy.snapshot(),
        }

    def _domain_state(self) -> dict[str, object]:
        """Serialize the authoritative fields shared by snapshots and complete saves."""

        return (
            {
                "match_result": self.match_result,
                "opponents": {
                    owner: opponent.to_dict() for owner, opponent in sorted(self.opponents.items())
                },
            }
            if self.game_map.match_slots
            else {}
        ) | {
            "tick": self.tick,
            "random_seed": self.random_seed,
            "ambient_enemy_spawns": self.ambient_enemy_spawns,
            "enemy_spawn_interval_ticks": self.enemy_spawn_interval_ticks,
            "enemy_spawn_cap": self.enemy_spawn_cap,
            "entities": {
                entity_id: entity.to_dict() for entity_id, entity in sorted(self.entities.items())
            },
            "assignments": dict(sorted(self.assignments.items())),
            "suspended_assignments": dict(sorted(self.suspended_assignments.items())),
            "automations": {
                automation_id: automation.to_dict()
                for automation_id, automation in sorted(self.automations.items())
            },
            "visibility": self.visibility.to_dict(),
            "resources": dict(sorted(self.resources.items())),
            "developer_mode": self.developer_mode,
            "developer_income_ticks": self.developer_income_ticks,
            "ai_income_multiplier": self.ai_income_multiplier,
            "spatial": self.spatial.to_dict(),
            "selection": self.selection.to_dict(),
            "projectiles": {
                projectile_id: projectile.to_dict()
                for projectile_id, projectile in sorted(self.projectiles.items())
            },
            "projectile_traces": [trace.to_dict() for trace in self.projectile_traces],
        }

    def export_state(self, *, include_events: bool = True) -> dict[str, object]:
        """Export state; adapters may capture immutable events separately for deferred encoding."""
        return self._domain_state() | {
            **(
                {"events": [event.to_dict() for event in self.events.events]}
                if include_events
                else {}
            ),
            "command_history": list(self._command_history),
            "command_count": self.command_count,
            "next_automation_number": self._next_automation_number,
            "next_entity_number": self._next_entity_number,
            "next_projectile_number": self._next_projectile_number,
            "movement_blocked": sorted(self._movement_blocked),
        }

    def _invalidate_navigation_cache(
        self, *, added: frozenset[Cell] = frozenset(), removed: frozenset[Cell] = frozenset()
    ) -> None:
        previous = self._building_cells_cache
        if previous is not None and (added or removed):
            current = previous.difference(removed).union(added)
            self._routes.update_buildings(previous, current)
            self._building_cells_cache = current
        else:
            self._building_cells_cache = None
            self._routes.clear()
        self._blocked_exits.clear()
        self._service_areas.clear()
        self._gathering_slot_cache.clear()
        self._gathering_reachable_cache.clear()

    def _allocate_destinations(
        self,
        entity_ids: tuple[str, ...],
        target: Point,
        *,
        preserve_formation: bool = False,
        origins: dict[str, Point] | None = None,
    ) -> dict[str, Point]:
        blocked = self._building_cells()
        members = [self.entities[key] for key in entity_ids]
        positions = origins if origins is not None else {e.entity_id: e.position for e in members}
        maximum_radius = max(collision_radius(entity.kind) for entity in members)
        if preserve_formation:
            center = Point(
                sum(point.x for point in positions.values()) / len(entity_ids),
                sum(point.y for point in positions.values()) / len(entity_ids),
            )
            # Fit the existing shape at a map edge instead of reshuffling every unit.
            dx = max(
                max(collision_radius(e.kind) - positions[e.entity_id].x for e in members),
                min(
                    target.x - center.x,
                    min(
                        self.game_map.width - collision_radius(e.kind) - positions[e.entity_id].x
                        for e in members
                    ),
                ),
            )
            dy = max(
                max(collision_radius(e.kind) - positions[e.entity_id].y for e in members),
                min(
                    target.y - center.y,
                    min(
                        self.game_map.height - collision_radius(e.kind) - positions[e.entity_id].y
                        for e in members
                    ),
                ),
            )
            translated = {
                key: Point(point.x + dx, point.y + dy) for key, point in positions.items()
            }
            index = SpatialIndex(translated)
            separated = True
            for entity in members:
                point = translated[entity.entity_id]
                radius = collision_radius(entity.kind)
                for neighbor_id in index.nearby(point, radius + maximum_radius):
                    if neighbor_id <= entity.entity_id:
                        continue
                    self._collision_pair_check_count += 1
                    contact = radius + collision_radius(self.entities[neighbor_id].kind)
                    if point.distance_to(translated[neighbor_id]) < contact - 1e-8:
                        separated = False
                        break
                if not separated:
                    break
            if separated and all(
                self.game_map.is_passable(point)
                and self.game_map.cell_for(point) not in blocked
                and movement_system.position_clear(
                    point,
                    collision_radius(self.entities[key].kind),
                    self.game_map.width,
                    self.game_map.height,
                    blocked,
                    self._terrain_obstacles,
                )
                for key, point in translated.items()
            ):
                return translated
            raise PathfindingError("FORMATION_DESTINATION_BLOCKED")
        if (
            len(entity_ids) == 1
            and self.game_map.is_passable(target)
            and movement_system.position_clear(
                target,
                maximum_radius,
                self.game_map.width,
                self.game_map.height,
                blocked,
                self._terrain_obstacles,
            )
        ):
            return {entity_ids[0]: target}
        available = self._gathering_slots(
            PointTarget(target),
            len(entity_ids),
            maximum_radius,
            require_count=False,
        )
        if len(available) != len(entity_ids):
            raise PathfindingError("INSUFFICIENT_DESTINATIONS")
        return assign_formation_slots(positions, available, target)

    def _gathering_slots(
        self,
        target: SpatialTarget,
        count: int,
        unit_radius: float,
        *,
        require_count: bool = True,
        spread: bool = False,
    ) -> tuple[Point, ...]:
        if count <= 0:
            return ()
        key = (target, unit_radius, spread)
        entry = self._gathering_slot_cache.get(key)
        if entry is not None:
            self._gathering_slot_cache.move_to_end(key)
        cached = entry.points if entry is not None else ()
        if len(cached) < count:
            center = target_center(target)
            blocked = self._building_cells()
            reachable = self._gathering_reachable(target)
            # Leave a unit-width aisle between settled neighbors.
            spacing = unit_radius * 4 + 0.12
            row_height = spacing * sqrt(3) / 2
            map_radius = max(
                center.distance_to(Point(x, y))
                for x in (0, self.game_map.width)
                for y in (0, self.game_map.height)
            )
            previous_radius = entry.radius if entry is not None else -1.0
            search_radius = min(map_radius, max(spacing * sqrt(count), previous_radius * 2))
            if spread:
                extent = (
                    target.radius
                    if isinstance(target, PointTarget)
                    else max(p.distance_to(center) for p in target.points)
                )
                search_radius = min(map_radius, max(search_radius, extent))
            # Each disk is complete within its radius. Expanding only the missing
            # annulus preserves the full-map nearest prefix and established slots.
            while True:
                candidates = self._routes.gathering_candidates(
                    center, spacing, row_height, search_radius, unit_radius, reachable, blocked
                )
                cached = _native.gathering_slots(
                    cached, candidates, center, previous_radius, search_radius
                )
                if len(cached) >= count or search_radius == map_radius:
                    break
                previous_radius = search_radius
                search_radius = min(map_radius, search_radius * 2)
            if spread:
                interior = tuple(p for p in cached if target_contains(target, p))
                outside = tuple(p for p in cached if not target_contains(target, p))
                cached = area_coverage_order(interior) + outside
            if len(cached) <= self.GATHERING_CACHE_SLOT_LIMIT:
                self._gathering_slot_cache[key] = _GatheringSlots(search_radius, cached)
                self._gathering_slot_cache.move_to_end(key)
                while (
                    len(self._gathering_slot_cache) > self.GATHERING_CACHE_TARGET_LIMIT
                    or sum(len(item.points) for item in self._gathering_slot_cache.values())
                    > self.GATHERING_CACHE_SLOT_LIMIT
                ):
                    self._gathering_slot_cache.popitem(last=False)
            else:
                self._gathering_slot_cache.pop(key, None)
        if require_count and count > len(cached):
            raise ValueError("gathering point has insufficient map space")
        return cached[:count]

    def _gathering_reachable(self, target: SpatialTarget) -> BoolArray:
        reachable = self._gathering_reachable_cache.get(target)
        if reachable is None:
            blocked = self._building_cells()
            anchor = self._routes.nearest_cell(target_center(target), blocked)
            reachable = next(
                (
                    region
                    for region in self._gathering_reachable_cache.values()
                    if region[anchor[1], anchor[0]]
                ),
                None,
            )
            if reachable is None:
                reachable = self._routes.reachable_cells(anchor, blocked)
            self._gathering_reachable_cache[target] = reachable
            if len(self._gathering_reachable_cache) > self.GATHERING_CACHE_TARGET_LIMIT:
                self._gathering_reachable_cache.popitem(last=False)
        self._gathering_reachable_cache.move_to_end(target)
        return reachable

    def _nearest_repair_destination(
        self, entity: Entity, required_id: str | None = None
    ) -> tuple[str, Point, PathResult]:
        order = {
            EntityKind.REPAIR_HUB: 0,
            EntityKind.FACTORY: 1,
            EntityKind.COMMAND_CENTER: 2,
        }
        candidates: list[tuple[int, float, str, Entity]] = []
        minimum_cost = min(terrain.movement_cost for terrain in Terrain)
        buildings = (
            tuple(self.entities[key] for key in (required_id,) if key in self.entities)
            if required_id is not None
            else self.entities.values()
        )
        for building in buildings:
            if (
                building.owner_id != entity.owner_id
                or not building.is_complete
                or building.kind not in order
            ):
                continue
            width, height = building.kind.profile.footprint
            extent_x, extent_y = width / 2 + 1, height / 2 + 1
            if building.kind is EntityKind.REPAIR_HUB:
                extent_x = extent_y = building.profile.repair_range
            center = building.selection_position
            # Cell routing can omit sub-cell endpoint distances. Subtract one
            # extra cell per axis so this remains a lower bound, even on roads.
            lower_bound = minimum_cost * (
                max(0.0, abs(entity.position.x - center.x) - extent_x - 1)
                + max(0.0, abs(entity.position.y - center.y) - extent_y - 1)
            )
            candidates.append((order[building.kind], lower_bound, building.entity_id, building))
        best: tuple[int, float, str, Point, PathResult] | None = None
        for priority, lower_bound, _, building in sorted(candidates):
            if best is not None and (priority > best[0] or lower_bound > best[1] + 1e-9):
                break
            try:
                point, path = service_route(self, entity, building)
            except PathfindingError:
                continue
            candidate = (priority, path.cost, building.entity_id, point, path)
            if best is None or candidate[:3] < best[:3]:
                best = candidate
        if best is None:
            raise PathfindingError("NO_REPAIR_DESTINATION")
        _, _, building_id, point, path = best
        return building_id, point, path

    def _interaction_points(self, building: Entity) -> tuple[Point, ...]:
        return tuple(
            Point(x + 0.5, y + 0.5)
            for x, y in factory_exit_cells(building)
            if self.game_map.is_cell_passable((x, y))
        )

    def _building_cells(self) -> frozenset[Cell]:
        if self._building_cells_cache is None:
            self._building_cells_cache = frozenset(
                cell
                for entity in self.entities.values()
                if entity.category is EntityCategory.BUILDING
                for cell in entity.occupied_cells
            )
        return self._building_cells_cache

    def _update_visibility(self, masks: dict[str, list[int]] | None = None) -> None:
        for player_id, (newly_visible, newly_explored, no_longer_visible) in self.visibility.update(
            self.entities, self.tick, masks=masks
        ).items():
            if newly_visible or newly_explored or no_longer_visible:
                self.events.record(
                    self.tick,
                    EventType.VISIBILITY_CHANGED,
                    player_id,
                    newly_visible=newly_visible,
                    newly_explored=newly_explored,
                    no_longer_visible=no_longer_visible,
                )

    def _accept(
        self, command: str, automation_id: str | None = None, reference_id: str | None = None
    ) -> CommandResult:
        self.events.record(
            self.tick,
            EventType.COMMAND_ACCEPTED,
            automation_id,
            command=command,
        )
        return CommandResult(True, "ACCEPTED", automation_id, reference_id)

    def _reject_validation(self, command: str, failure: ValidationFailure) -> CommandResult:
        if failure.phase is ValidationPhase.PATH:
            self.events.record(
                self.tick,
                EventType.PATHFINDING_FAILED,
                None,
                command=command,
                reason=failure.code,
                evidence=failure.evidence or {},
            )
        self.events.record(
            self.tick,
            EventType.VALIDATION_FAILED,
            None,
            command=command,
            **failure.to_dict(),
        )
        self.events.record(
            self.tick,
            EventType.COMMAND_REJECTED,
            None,
            command=command,
            reason=failure.code,
            validation_phase=failure.phase.value,
        )
        return CommandResult(False, failure.code)
