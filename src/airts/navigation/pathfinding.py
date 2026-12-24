"""Shared reverse Dijkstra routes on the static weighted grid."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
from itertools import chain
from math import ceil, floor, inf

import numpy as np

import airts._native as _native
from airts.contracts.spatial import HalfPlane, Point, Quadrant
from airts.world._numeric import (
    NUMERIC_QUERY_CHUNKS,
    BoolArray,
    FloatArray,
    IntArray,
    compile_numeric,
    compile_parallel_numeric,
    point_coordinates,
    run_numeric_chunks,
)
from airts.world.map import Cell, GameMap

LOOKAHEAD_WAYPOINT_LIMIT = 16


class PathfindingError(ValueError):
    """A requested endpoint or route is unavailable."""


class RouteDeferred(Exception):
    """Keep a queued order pending until more search work can be admitted."""


@dataclass(frozen=True, slots=True)
class PathResult:
    cells: tuple[Cell, ...]
    waypoints: tuple[Point, ...]
    cost: float
    prefix_costs: FloatArray | None = field(default=None, repr=False, compare=False)


@dataclass(slots=True)
class _SearchField:
    costs: FloatArray
    following: IntArray
    heap: IntArray
    positions: IntArray
    size: int


@dataclass(slots=True)
class _PreparedGoals:
    goals: tuple[Point, ...]
    blocked: frozenset[Cell]
    points: dict[int, Point]
    key: tuple[tuple[int, ...], frozenset[Cell]]
    search_field: _SearchField | None = None


@dataclass(slots=True)
class RouteAllowance:
    service: RoutingService
    limit: int
    used: int = 0
    search_remaining: int | None = None

    @property
    def available(self) -> bool:
        return (
            self.used < self.limit
            and self.service.automation_route_count < self.service.automation_budget
        )

    def claim(self) -> bool:
        if not self.available:
            return False
        self.used += 1
        self.service.automation_route_count += 1
        return True


@dataclass(slots=True, eq=False)
class _RepairScratch:
    costs: FloatArray
    ranks: FloatArray
    positions: IntArray
    heap: IntArray
    following: IntArray
    goal: int = -1
    mask: BoolArray | None = None
    size: int = 0
    settled: int = 0

    def begin(self, goal: int, mask: BoolArray) -> bool:
        if self.goal == goal and self.mask is mask:
            return False
        # The open prefix and settled suffix cover exactly the touched cells.
        for cells in (self.heap[: self.size], self.heap[len(self.heap) - self.settled :]):
            self.positions[cells] = -1
            self.costs[cells] = inf
        self.goal, self.mask = goal, mask
        self.size, self.settled = 1, 0
        self.costs[goal], self.positions[goal] = 0.0, 0
        self.heap[0], self.following[goal] = goal, -1
        return True

    @classmethod
    def allocate(cls, size: int) -> _RepairScratch:
        return cls(
            np.full(size, inf),
            np.empty(size),
            np.full(size, -1, dtype=np.int64),
            np.empty(size, dtype=np.int64),
            np.empty(size, dtype=np.int64),
        )


class RoutingService:
    """Build once per destination set; extract paths in O(path length) per unit.

    Moving units never enter the field cache key. Local collision belongs to movement.
    Fields are disposable: their eviction or rebuilding cannot change a chosen route.
    """

    def __init__(
        self,
        game_map: GameMap,
        *,
        automation_budget: int = 32,
        combat_budget: int = 16,
        maximum_fields: int = 32,
    ) -> None:
        if min(automation_budget, combat_budget, maximum_fields) <= 0:
            raise ValueError("routing budgets and cache capacity must be positive")
        self.game_map = game_map
        self.automation_budget = automation_budget
        self.combat_budget = combat_budget
        self.maximum_fields = maximum_fields
        self.automation_route_count = 0
        self.combat_route_count = 0
        self.field_build_count = 0
        self.expanded_cell_count = 0
        self._cost_grid = np.fromiter(
            (t.movement_cost for row in game_map.terrain for t in row),
            np.float64,
            game_map.height * game_map.width,
        ).reshape((game_map.height, game_map.width))
        self._terrain_mask = np.isinf(self._cost_grid)
        # Leave a small margin below the cheapest step. Even along a long road,
        # every optimal predecessor then settles before its successor despite rounding.
        self._heuristic_step = float(self._cost_grid.min()) * (1023 / 1024)
        self._obstacle_masks: OrderedDict[frozenset[Cell], BoolArray] = OrderedDict()
        self._connected_regions: OrderedDict[frozenset[Cell], IntArray] = OrderedDict()
        # Prime the actual full-body clearance call before handling commands.
        _clear_segment(
            self._cost_grid, self.obstacle_mask(frozenset()), 0.5, 0.5, 0.5, 0.5, 1.0, 0.0
        )
        self._repair_scratch: list[_RepairScratch] = []
        _gathering_candidates(self._terrain_mask, self._terrain_mask, 0.0, 0.0, 1.0, 1.0, 0.0, 0.3)
        _label_regions(np.zeros((1, 1), dtype=np.bool_))
        _connected_points(np.zeros((1, 1), dtype=np.int64), np.empty((0, 2)), np.empty((0, 2)))
        _extract_path(np.ones((1, 1)), np.full(1, -1, dtype=np.int64), 0)
        _segment_path(
            self._cost_grid, self.obstacle_mask(frozenset()), 0.5, 0.5, 0.5, 0.5, 1.0, 0.0, 0.0, 0.0
        )
        _visible_waypoints(
            np.zeros((1, 7)),
            self._cost_grid,
            self.obstacle_mask(frozenset()),
            np.zeros((0, 2)),
        )
        _group_branch(
            self._cost_grid,
            self.obstacle_mask(frozenset()),
            np.full(1, -1, dtype=np.int64),
            0,
            0.5,
            0.5,
            0.5,
            0.5,
            inf,
        )
        self._fields: OrderedDict[tuple[tuple[int, ...], frozenset[Cell]], _SearchField] = (
            OrderedDict()
        )
        self._cells: list[Cell | None] = [None] * self._cost_grid.size
        self._centers: list[Point | None] = [None] * self._cost_grid.size
        self._arrival_goal_cache: OrderedDict[
            tuple[Point, float, float, frozenset[Cell], Quadrant | HalfPlane | None],
            tuple[Point, ...],
        ] = OrderedDict()
        self._prepared_goals: _PreparedGoals | None = None

    @property
    def cached_field_count(self) -> int:
        return len(self._fields)

    def clear(self) -> None:
        self._prepared_goals = None
        for scratch in self._repair_scratch:
            scratch.mask = None
        self._fields.clear()
        self._obstacle_masks.clear()
        self._connected_regions.clear()
        self._arrival_goal_cache.clear()

    def update_buildings(self, previous: frozenset[Cell], current: frozenset[Cell]) -> None:
        """Carry untouched reverse searches across a local building placement or removal."""
        width = self.game_map.width
        # Newly opened cells could have been entered from an already-expanded
        # neighbor. A conservative one-cell halo also covers goals and the frontier.
        changed = previous ^ current
        affected = {
            ny * width + nx
            for x, y in changed
            for nx, ny in ((x, y), (x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1))
            if self.game_map.contains_cell((nx, ny))
        }
        retained = [
            ((goals, current), field)
            for (goals, blocked), field in self._fields.items()
            if (blocked is previous or blocked == previous)
            and all(field.positions[index] == -1 for index in affected)
        ]
        previous_mask = self._obstacle_masks.get(previous)
        repairs = [
            row
            for row in self._repair_scratch
            if previous_mask is not None
            and row.mask is previous_mask
            and all(row.positions[index] == -1 for index in affected)
        ]
        self.clear()
        self._fields.update(retained)
        if previous_mask is not None:
            # A prior reader may still hold its snapshot. Only patch the copy.
            mask = previous_mask.copy()
            for x, y in changed:
                if self.game_map.contains_cell((x, y)):
                    mask[y, x] = self._terrain_mask[y, x] or (x, y) in current
            self._obstacle_masks[current] = mask
            for row in repairs:
                row.mask = mask

    def arrival_goals(
        self,
        anchor: Point,
        distance: float,
        radius: float,
        blocked: frozenset[Cell],
        *,
        approach: Quadrant | HalfPlane | None = None,
    ) -> tuple[Point, ...]:
        """Bounded, body-clear entry points for an arrival disk; mobile occupancy is local."""
        key = anchor, distance, radius, blocked, approach
        cached = self._arrival_goal_cache.get(key)
        if cached is not None:
            self._arrival_goal_cache.move_to_end(key)
            return cached
        candidates = [anchor]
        candidates.extend(
            Point(x + 0.5, y + 0.5)
            for y in range(
                max(0, floor(anchor.y - distance)),
                min(self.game_map.height, floor(anchor.y + distance) + 1),
            )
            for x in range(
                max(0, floor(anchor.x - distance)),
                min(self.game_map.width, floor(anchor.x + distance) + 1),
            )
        )
        goals = tuple(
            sorted(
                {
                    point
                    for point in candidates
                    if point.distance_to(anchor) <= distance + 1e-9
                    and (approach is None or approach.contains(point))
                    and self.disc_segment(point, point, blocked, radius)
                },
                key=lambda point: (point.distance_to(anchor), point.y, point.x),
            )
        )
        self._arrival_goal_cache[key] = goals
        if len(self._arrival_goal_cache) > self.maximum_fields * 4:
            self._arrival_goal_cache.popitem(last=False)
        return goals

    def movement_costs_at(self, positions: FloatArray) -> FloatArray:
        """Batch-sample the shared static terrain costs at continuous body centers."""
        if not np.all(
            (positions[:, 0] >= 0)
            & (positions[:, 0] < self.game_map.width)
            & (positions[:, 1] >= 0)
            & (positions[:, 1] < self.game_map.height)
        ):
            raise ValueError("movement position outside map")
        cells = positions.astype(np.int64)
        return self._cost_grid[cells[:, 1], cells[:, 0]]

    def connection_label(self, point: Point, blocked: frozenset[Cell]) -> int:
        """Compare labels only within one obstacle snapshot. Negative means impassable."""
        if not self.game_map.contains(point):
            return -1
        return int(self._connection_regions(blocked)[int(point.y), int(point.x)])

    def can_reach_any(
        self, start: Point, goals: tuple[Point, ...], blocked: frozenset[Cell]
    ) -> bool:
        """Exact static connectivity, independent of path budgets and cache lifetime."""
        if (
            not goals
            or not self.game_map.is_passable(start)
            or self.game_map.cell_for(start) in blocked
        ):
            return False
        regions = self._connection_regions(blocked)
        x, y = self.game_map.cell_for(start)
        region = regions[y, x]
        for goal in goals:
            if self.game_map.contains(goal):
                gx, gy = self.game_map.cell_for(goal)
                if regions[gy, gx] == region:
                    return True
        return False

    def can_reach_many(
        self, starts: FloatArray, goals: tuple[Point, ...], blocked: frozenset[Cell]
    ) -> BoolArray:
        """Exact static connectivity for a group sharing one set of destinations."""
        if starts.ndim != 2 or starts.shape[1] != 2:
            raise ValueError("connectivity starts must have x and y columns")
        if not len(starts) or not goals:
            return np.zeros(len(starts), dtype=np.bool_)
        targets = point_coordinates(goals)
        return _connected_points(self._connection_regions(blocked), starts, targets)

    def _connection_regions(self, blocked: frozenset[Cell]) -> IntArray:
        regions = self._connected_regions.get(blocked)
        if regions is None:
            regions = _label_regions(self.obstacle_mask(blocked))
            self._connected_regions[blocked] = regions
            if len(self._connected_regions) > min(self.maximum_fields, 4):
                self._connected_regions.popitem(last=False)
        self._connected_regions.move_to_end(blocked)
        return regions

    def validate_connection(self, start: Point, goal: Point, blocked: frozenset[Cell]) -> None:
        """Validate a route without allocating an unused full path."""
        if not self.game_map.is_passable(start):
            raise PathfindingError("START_NOT_PASSABLE")
        if self.game_map.cell_for(start) in blocked:
            raise PathfindingError("START_OCCUPIED")
        if not self.game_map.is_passable(goal) or self.game_map.cell_for(goal) in blocked:
            raise PathfindingError("TARGET_NOT_PASSABLE")
        if not self.can_reach_any(start, (goal,), blocked):
            raise PathfindingError("NO_PATH")

    def segment_path(
        self,
        start: Point,
        end: Point,
        blocked: frozenset[Cell],
        *,
        maximum_cost: float = 1.0,
        initial_cost: float = 0.0,
        initial_correction: float = 0.0,
        radius: float = 0.0,
    ) -> PathResult | None:
        """Check, collect and cost a segment once, continuing an ordered prefix sum."""
        indices, cost = _segment_path(
            self._cost_grid,
            self.obstacle_mask(blocked),
            float(start.x),
            float(start.y),
            float(end.x),
            float(end.y),
            maximum_cost,
            initial_cost,
            initial_correction,
            radius,
        )
        if not len(indices):
            return None
        cells, _ = _native.path_nodes(indices, self.game_map.width, self._cells, self._centers, 0)
        return PathResult(cells, () if start == end else (end,), cost)

    def disc_segment(
        self,
        start: Point,
        end: Point,
        blocked: frozenset[Cell],
        radius: float,
        maximum_cost: float = inf,
    ) -> bool:
        """Certify a shortcut's full body, including rounded static corners."""
        return _clear_segment(
            self._cost_grid,
            self.obstacle_mask(blocked),
            float(start.x),
            float(start.y),
            float(end.x),
            float(end.y),
            maximum_cost,
            radius,
        )

    def group_path(
        self,
        start: Point,
        anchor: Point,
        target: Point,
        blocked: frozenset[Cell],
        *,
        maximum_distance: float = inf,
        compact_approach: bool = False,
        allowance: RouteAllowance | None = None,
    ) -> PathResult:
        """Branch a numeric shared route before materializing its retained cells/points."""
        direct = self.segment_path(start, target, blocked)
        if direct is not None:
            return direct
        if compact_approach and target == anchor:
            return self.shared_path_to_any(start, (anchor,), blocked, allowance=allowance)[1]
        try:
            index, field, _ = self._settle(start, (anchor,), blocked, allowance)
        except PathfindingError:
            # A building can cut off a queued march's anchor while its station is
            # still accessible. The individual's destination remains authoritative.
            if not compact_approach:
                raise
            return self.shared_path_to_any(start, (target,), blocked, allowance=allowance)[1]
        if start != anchor:
            indices, centers, reached, cost = _group_branch(
                self._cost_grid,
                self.obstacle_mask(blocked),
                field.following,
                index,
                anchor.x,
                anchor.y,
                target.x,
                target.y,
                maximum_distance,
            )
            if len(indices):
                cells, waypoints = _native.path_nodes(
                    indices, self.game_map.width, self._cells, self._centers, centers
                )
                return PathResult(
                    cells, waypoints + ((anchor, target) if reached else (target,)), cost
                )
        return self.shared_path_to_any(start, (target,), blocked, allowance=allowance)[1]

    def visible_waypoint_rows(
        self, queries: FloatArray, points: FloatArray, blocked: frozenset[Cell]
    ) -> IntArray:
        """Rows give x, y, radius, window start/stop and the route endpoint."""
        if queries.ndim != 2 or queries.shape[1] != 7 or points.ndim != 2 or points.shape[1] != 2:
            raise ValueError("invalid waypoint array shape")
        return _visible_waypoints(queries, self._cost_grid, self.obstacle_mask(blocked), points)

    def nearest_cell(self, point: Point, blocked: frozenset[Cell]) -> Cell:
        mask = self.obstacle_mask(blocked)
        if self.game_map.contains(point):
            x, y = int(point.x), int(point.y)
            if x < point.x and y < point.y and not mask[y, x]:
                return x, y
        # On cell boundaries retain the row-major tie rule across all candidates.
        distances = ((np.arange(self.game_map.width) + 0.5 - point.x) ** 2)[None, :] + (
            (np.arange(self.game_map.height) + 0.5 - point.y) ** 2
        )[:, None]
        distances[mask] = inf
        index = int(np.argmin(distances))
        if not np.isfinite(distances.flat[index]):
            raise ValueError("gathering point has no passable space")
        return index % self.game_map.width, index // self.game_map.width

    def reachable_cells(self, anchor: Cell, blocked: frozenset[Cell]) -> BoolArray:
        regions = self._connection_regions(blocked)
        x, y = anchor
        label = regions[y, x]
        if label < 0:
            raise ValueError("gathering anchor must be passable")
        reached: BoolArray = regions == label
        return reached

    def gathering_candidates(
        self,
        center: Point,
        spacing: float,
        row_height: float,
        radius: float,
        unit_radius: float,
        reachable: BoolArray,
        blocked: frozenset[Cell],
    ) -> FloatArray:
        """Visit reachable, clear station candidates in the clipped lattice window."""
        return _gathering_candidates(
            self.obstacle_mask(blocked),
            reachable,
            float(center.x),
            float(center.y),
            spacing,
            row_height,
            radius,
            unit_radius,
        )

    def obstacle_mask(self, blocked: frozenset[Cell]) -> BoolArray:
        mask = self._obstacle_masks.get(blocked)
        if mask is None:
            mask = self._terrain_mask.copy()
            if blocked:
                cells = np.fromiter(chain.from_iterable(blocked), np.intp, 2 * len(blocked))
                x, y = cells.reshape(-1, 2).T
                height, width = mask.shape
                inside = (0 <= x) & (x < width) & (0 <= y) & (y < height)
                mask[y[inside], x[inside]] = True
            self._obstacle_masks[blocked] = mask
            if len(self._obstacle_masks) > self.maximum_fields:
                self._obstacle_masks.popitem(last=False)
        self._obstacle_masks.move_to_end(blocked)
        return mask

    def begin_tick(self) -> None:
        self.automation_route_count = self.combat_route_count = 0

    def automation_allowance(
        self, limit: int, *, search_limit: int | None = None
    ) -> RouteAllowance:
        if limit <= 0 or (search_limit is not None and search_limit <= 0):
            raise ValueError("route and search allowances must be positive")
        return RouteAllowance(self, limit, search_remaining=search_limit)

    def claim_combat_route(self) -> bool:
        if self.combat_route_count >= self.combat_budget:
            return False
        self.combat_route_count += 1
        return True

    def shared_path(
        self, start: Point, goal: Point, blocked: frozenset[Cell] = frozenset()
    ) -> PathResult:
        return self.shared_path_to_any(start, (goal,), blocked)[1]

    def shared_path_to_any(
        self,
        start: Point,
        goals: tuple[Point, ...],
        blocked: frozenset[Cell] = frozenset(),
        *,
        allowance: RouteAllowance | None = None,
    ) -> tuple[Point, PathResult]:
        index, field, points = self._settle(start, goals, blocked, allowance)
        indices, prefixes = _extract_path(self._cost_grid, field.following, index)
        goal = points[int(indices[-1])]
        return goal, self._materialize_path(
            start, goal, indices, prefixes, float(field.costs[index])
        )

    def recovery_path(self, start: Point, goal: Point, blocked: frozenset[Cell]) -> PathResult:
        """Return one repair route with the same diagnostics as a batch."""
        result = self.recovery_paths([(start, goal, blocked)])[0]
        if isinstance(result, PathfindingError):
            raise result
        return result

    def recovery_paths(
        self, requests: list[tuple[Point, Point, frozenset[Cell]]]
    ) -> list[PathResult | PathfindingError]:
        """Only isolated A* searches can run concurrently. Keep LRU and world writes serial."""
        results: dict[int, PathResult | PathfindingError] = {}
        cold: dict[tuple[int, frozenset[Cell]], list[int]] = {}
        width = self.game_map.width
        for i, (start, goal, blocked) in enumerate(requests):
            try:
                self.validate_connection(start, goal, blocked)
                end = int(goal.y) * width + int(goal.x)
                if ((end,), blocked) in self._fields:
                    results[i] = self.shared_path(start, goal, blocked)
                else:
                    cold.setdefault((end, blocked), []).append(i)
            except PathfindingError as error:
                results[i] = error.with_traceback(None)
        if not cold:
            return list(results.values())

        terrain, step = self._cost_grid, self._heuristic_step
        # Start long searches first. A nearby follower may already be settled.
        jobs = []
        for (goal_cell, buildings), slots in cold.items():

            def distance(slot: int, end: int = goal_cell) -> int:
                point = requests[slot][0]
                return abs(int(point.x) - end % width) + abs(int(point.y) - end // width)

            slots.sort(key=distance, reverse=True)
            starts = tuple(int(requests[i][0].y) * width + int(requests[i][0].x) for i in slots)
            jobs.append(
                (distance(slots[0]), goal_cell, self.obstacle_mask(buildings), starts, slots)
            )
        jobs.sort(key=lambda job: job[0], reverse=True)
        lanes = min(NUMERIC_QUERY_CHUNKS, len(jobs)) if terrain.size >= 4096 else 1
        pool = self._repair_scratch
        while len(pool) < lanes:
            pool.append(_RepairScratch.allocate(terrain.size))
        # Reserve matching searches before assigning cold jobs. Each lane owns
        # one grid throughout the batch, independent of worker completion order.
        available = pool.copy()
        jobs.sort(
            key=lambda job: not any(row.goal == job[1] and row.mask is job[2] for row in available)
        )
        owners = []
        for _, end, mask, _, _ in jobs[:lanes]:
            row = next((r for r in available if r.goal == end and r.mask is mask), available[0])
            available.remove(row)
            owners.append(row)
        self._repair_scratch = available + owners
        paths: dict[int, tuple[IntArray, FloatArray, float]] = {}
        builds = [0] * lanes

        def search(part: int, _begin: int, _stop: int) -> int:
            row = owners[part]
            total = 0
            for _, end, mask, starts, slots in jobs[part::lanes]:
                builds[part] += row.begin(end, mask)
                row.size, expanded, prices = _native.expand_field(
                    terrain,
                    mask,
                    row.costs,
                    row.following,
                    row.heap,
                    row.positions,
                    row.size,
                    starts,
                    step,
                    row.ranks,
                    row.settled,
                )
                row.settled += expanded
                total += expanded
                for slot, origin, price in zip(slots, starts, prices, strict=True):
                    if price == inf:
                        raise RuntimeError("connected route has no path")
                    indices, prefixes = _extract_path(terrain, row.following, origin)
                    paths[slot] = indices, prefixes, price
            return total

        self.expanded_cell_count += (
            sum(run_numeric_chunks(lanes, search, chunks=lanes)) if lanes > 1 else search(0, 0, 1)
        )
        self.field_build_count += sum(builds)
        for slot, (start, goal, _) in enumerate(requests):
            if slot in paths:
                results[slot] = self._materialize_path(start, goal, *paths[slot])
        return [results[i] for i in range(len(requests))]

    def _settle(
        self,
        start: Point,
        goals: tuple[Point, ...],
        blocked: frozenset[Cell],
        allowance: RouteAllowance | None = None,
    ) -> tuple[int, _SearchField, dict[int, Point]]:
        game_map = self.game_map
        if not game_map.is_passable(start):
            raise PathfindingError("START_NOT_PASSABLE")
        start_cell = game_map.cell_for(start)
        if start_cell in blocked:
            raise PathfindingError("START_OCCUPIED")
        if not goals:
            raise PathfindingError("NO_DESTINATIONS")
        prepared = self._prepared_goals
        if (
            prepared is None
            or prepared.goals is not goals
            and prepared.goals != goals
            or prepared.blocked is not blocked
            and prepared.blocked != blocked
        ):
            points: dict[int, Point] = {}
            for point in sorted(goals, key=lambda p: (p.y, p.x)):
                if not game_map.is_passable(point):
                    continue
                cell = game_map.cell_for(point)
                if cell not in blocked:
                    points.setdefault(cell[1] * game_map.width + cell[0], point)
            if not points:
                raise PathfindingError("TARGET_NOT_PASSABLE")
            prepared = _PreparedGoals(goals, blocked, points, (tuple(sorted(points)), blocked))
            self._prepared_goals = prepared
        points, key = prepared.points, prepared.key
        # Consecutive followers use the most recently touched field. No other
        # method inserts/evicts fields, so it stays resident until goals change
        # or clear() drops this prepared snapshot. Avoid rehashing a large ring
        # of goal cells for every member of the same army.
        field = prepared.search_field
        if field is None:
            field = self._fields.get(key)
        index = start_cell[1] * game_map.width + start_cell[0]
        if (
            allowance is not None
            and allowance.search_remaining == 0
            and (field is None or field.positions[index] != -2)
        ):
            raise RouteDeferred
        if field is None:
            field = self._build_field(key[0])
            self._fields[key] = field
            if len(self._fields) > self.maximum_fields:
                self._fields.popitem(last=False)
        if prepared.search_field is None:
            self._fields.move_to_end(key)
            prepared.search_field = field
        costs, following = field.costs, field.following
        if field.positions[index] != -2:
            field.size, expanded, _ = _native.expand_field(
                self._cost_grid,
                self.obstacle_mask(blocked),
                costs,
                following,
                field.heap,
                field.positions,
                field.size,
                index,
            )
            self.expanded_cell_count += expanded
            if allowance is not None and allowance.search_remaining is not None:
                # Finish one admitted search atomically, then defer further cold work.
                # Cached settled paths and cheap direct segments can still dispatch.
                allowance.search_remaining = max(0, allowance.search_remaining - expanded)
        cost = float(costs[index])
        if cost == inf:
            raise PathfindingError("NO_PATH")
        return index, field, points

    def _materialize_path(
        self,
        start: Point,
        goal: Point,
        indices: IntArray,
        prefix_costs: FloatArray,
        cost: float,
    ) -> PathResult:
        # Cell centers keep every turn inside a passable cell. Continuous steering may
        # shorten these segments only after checking the intervening terrain.
        cells, waypoints = _native.path_nodes(
            indices, self.game_map.width, self._cells, self._centers, max(0, len(indices) - 2)
        )
        if start != goal:
            waypoints += (goal,)
        return PathResult(cells, waypoints, cost, prefix_costs)

    def _build_field(self, goals: tuple[int, ...]) -> _SearchField:
        count = self.game_map.width * self.game_map.height
        costs = np.full(count, inf)
        positions = np.full(count, -1, dtype=np.int64)
        heap = np.empty(count, dtype=np.int64)
        following = np.empty(count, dtype=np.int64)
        for offset, index in enumerate(goals):
            costs[index], positions[index], heap[offset] = 0.0, offset, index
            following[index] = -1
        # Relaxation initializes every reachable non-goal before extraction.
        field = _SearchField(costs, following, heap, positions, len(goals))
        self.field_build_count += 1
        return field


@compile_numeric
def _connected_points(regions: IntArray, starts: FloatArray, goals: FloatArray) -> BoolArray:
    """Classify a group against exact component labels without per-group NumPy set setup."""
    height, width = regions.shape
    # Labels are bounded by the map size. One bit per possible component avoids
    # quadratic deduplication on fragmented maps and NumPy's per-query set setup.
    allowed = np.zeros((regions.size + 63) // 64, dtype=np.uint64)
    for x, y in goals:
        if not (0 <= x < width and 0 <= y < height):
            continue
        label = regions[int(y), int(x)]
        if label < 0:
            continue
        allowed[label // 64] |= np.uint64(1) << np.uint64(label % 64)
    result = np.zeros(len(starts), dtype=np.bool_)
    for i in range(len(starts)):
        x, y = starts[i]
        if not (0 <= x < width and 0 <= y < height):
            continue
        label = regions[int(y), int(x)]
        if label >= 0:
            result[i] = bool(allowed[label // 64] & (np.uint64(1) << np.uint64(label % 64)))
    return result


@compile_numeric
def _label_regions(blocked: BoolArray) -> IntArray:
    height, width = blocked.shape
    regions = np.full((height, width), -1, dtype=np.int64)
    # Assign one label per horizontal run. Only a shared column with the
    # previous row can join two runs. Parents always point to earlier labels.
    parents = np.empty(height * width, dtype=np.int64)
    count = 0
    for y in range(height):
        label = -1
        for x in range(width):
            if blocked[y, x]:
                label = -1
                continue
            above = regions[y - 1, x] if y else -1
            if label < 0:
                label = above
                if label < 0:
                    label = count
                    parents[count] = count
                    count += 1
            elif above >= 0 and above != label:
                while parents[above] != above:
                    above = parents[above]
                while parents[label] != label:
                    label = parents[label]
                parents[max(above, label)] = min(above, label)
                label = min(above, label)
            regions[y, x] = label
    for i in range(count):
        parents[i] = parents[parents[i]]
    for y in range(height):
        for x in range(width):
            if regions[y, x] >= 0:
                regions[y, x] = parents[regions[y, x]]
    return regions


@compile_numeric
def _extract_path(
    costs: FloatArray, following: IntArray, start: int
) -> tuple[IntArray, FloatArray]:
    size, index = 1, start
    while following[index] != -1:
        size += 1
        index = following[index]
    indices = np.empty(size, dtype=np.int64)
    # Preserve Python 3.13 sum's compensated high/low state across a branch,
    # rather than rounding the prefix and restarting a different float sum.
    prefixes = np.zeros((size, 2), dtype=np.float64)
    indices[0] = start
    width = costs.shape[1]
    for offset in range(1, size):
        start = following[start]
        indices[offset] = start
        high, low = prefixes[offset - 1]
        value = costs[start // width, start % width]
        total = high + value
        low += (high - total) + value if abs(high) >= abs(value) else (value - total) + high
        prefixes[offset, 0], prefixes[offset, 1] = total, low
    return indices, prefixes


@compile_numeric
def _segment_path(
    costs: FloatArray,
    blocked: BoolArray,
    ax: float,
    ay: float,
    bx: float,
    by: float,
    maximum_cost: float,
    initial_cost: float,
    initial_correction: float,
    radius: float,
) -> tuple[IntArray, float]:
    height, width = costs.shape
    empty = np.empty(0, dtype=np.int64)
    if not (0 <= ax < width and 0 <= ay < height and 0 <= bx < width and 0 <= by < height):
        return empty, 0.0
    x, y, ex, ey = floor(ax), floor(ay), floor(bx), floor(by)
    if blocked[y, x] or costs[y, x] > maximum_cost:
        return empty, 0.0
    cells = np.empty(abs(ex - x) + abs(ey - y) + 1, dtype=np.int64)
    cells[0], size, cost = y * width + x, 1, initial_cost
    correction = initial_correction
    dx, dy = bx - ax, by - ay
    sx, sy = (1 if dx > 0 else -1), (1 if dy > 0 else -1)
    tx = ((x + 1 - ax) if dx > 0 else (ax - x)) / abs(dx) if dx else inf
    ty = ((y + 1 - ay) if dy > 0 else (ay - y)) / abs(dy) if dy else inf
    step_x, step_y = (1 / abs(dx) if dx else inf), (1 / abs(dy) if dy else inf)
    while x != ex or y != ey:
        if x == ex:
            tx = inf
        if y == ey:
            ty = inf
        if abs(tx - ty) < 1e-12:
            if blocked[y, x + sx] or blocked[y + sy, x]:
                return empty, 0.0
            x, y = x + sx, y + sy
            tx, ty = tx + step_x, ty + step_y
        elif tx < ty:
            x += sx
            tx += step_x
        else:
            y += sy
            ty += step_y
        if blocked[y, x] or costs[y, x] > maximum_cost:
            return empty, 0.0
        cells[size] = y * width + x
        size += 1
        value = costs[y, x]
        total = cost + value
        correction += (cost - total) + value if abs(cost) >= abs(value) else (value - total) + cost
        cost = total
    if radius and not _disc_clear(blocked, ax, ay, bx, by, radius):
        return empty, 0.0
    return cells[:size], cost + correction


def passable_segment_cells(
    game_map: GameMap, start: Point, end: Point, blocked: frozenset[Cell] = frozenset()
) -> tuple[Cell, ...] | None:
    """Traverse every touched grid cell; reject diagonal corner cutting."""
    if not game_map.is_passable(start) or not game_map.is_passable(end):
        return None
    x, y = game_map.cell_for(start)
    ex, ey = game_map.cell_for(end)
    dx, dy = end.x - start.x, end.y - start.y
    sx, sy = (1 if dx > 0 else -1), (1 if dy > 0 else -1)
    tx = ((x + 1 - start.x) if dx > 0 else (start.x - x)) / abs(dx) if dx else inf
    ty = ((y + 1 - start.y) if dy > 0 else (start.y - y)) / abs(dy) if dy else inf
    step_x, step_y = (1 / abs(dx) if dx else inf), (1 / abs(dy) if dy else inf)
    cells = [(x, y)]
    terrain = game_map.terrain
    if (x, y) in blocked:
        return None
    while (x, y) != (ex, ey):
        if x == ex:
            tx = inf
        if y == ey:
            ty = inf
        if abs(tx - ty) < 1e-12:
            if any(
                c in blocked or not terrain[c[1]][c[0]].passable for c in ((x + sx, y), (x, y + sy))
            ):
                return None
            x, y = x + sx, y + sy
            tx, ty = tx + step_x, ty + step_y
        elif tx < ty:
            x += sx
            tx += step_x
        else:
            y += sy
            ty += step_y
        if (x, y) in blocked or not terrain[y][x].passable:
            return None
        cells.append((x, y))
    return tuple(cells)


@compile_numeric
def _clear_segment(
    costs: FloatArray,
    blocked: BoolArray,
    ax: float,
    ay: float,
    bx: float,
    by: float,
    maximum_cost: float,
    radius: float = 0.0,
) -> bool:
    """Exact DDA lookahead without allocating a cell list on every movement tick."""
    height, width = costs.shape
    if not (0 <= ax < width and 0 <= ay < height and 0 <= bx < width and 0 <= by < height):
        return False
    x, y, ex, ey = floor(ax), floor(ay), floor(bx), floor(by)
    if blocked[y, x] or costs[y, x] > maximum_cost:
        return False
    dx, dy = bx - ax, by - ay
    sx, sy = (1 if dx > 0 else -1), (1 if dy > 0 else -1)
    tx = ((x + 1 - ax) if dx > 0 else (ax - x)) / abs(dx) if dx else inf
    ty = ((y + 1 - ay) if dy > 0 else (ay - y)) / abs(dy) if dy else inf
    step_x, step_y = (1 / abs(dx) if dx else inf), (1 / abs(dy) if dy else inf)
    while x != ex or y != ey:
        if x == ex:
            tx = inf
        if y == ey:
            ty = inf
        if abs(tx - ty) < 1e-12:
            if blocked[y, x + sx] or blocked[y + sy, x]:
                return False
            x, y = x + sx, y + sy
            tx, ty = tx + step_x, ty + step_y
        elif tx < ty:
            x += sx
            tx += step_x
        else:
            y += sy
            ty += step_y
        if blocked[y, x] or costs[y, x] > maximum_cost:
            return False
    return not radius or _disc_clear(blocked, ax, ay, bx, by, radius)


@compile_numeric
def _disc_clear(
    blocked: BoolArray,
    ax: float,
    ay: float,
    bx: float,
    by: float,
    radius: float,
) -> bool:
    """Centerline is already passable; test neighboring rectangles in a narrow sweep."""
    height, width = blocked.shape
    if min(ax, bx) < radius or max(ax, bx) > width - radius:
        return False
    if min(ay, by) < radius or max(ay, by) > height - radius:
        return False
    dx, dy = bx - ax, by - ay
    length_squared = dx * dx + dy * dy
    radius_squared = radius * radius - 1e-12
    # Rows of the swept capsule bound its work by segment length, not rectangle area.
    for y in range(
        max(0, floor(min(ay, by) - radius)), min(height, floor(max(ay, by) + radius) + 1)
    ):
        if dy:
            t0 = max(0.0, min(1.0, (y - radius - ay) / dy))
            t1 = max(0.0, min(1.0, (y + 1 + radius - ay) / dy))
            x0, x1 = ax + t0 * dx, ax + t1 * dx
        else:
            x0, x1 = ax, bx
        for x in range(max(0, floor(min(x0, x1) - radius)), min(width, ceil(max(x0, x1) + radius))):
            if not blocked[y, x]:
                continue
            # A segment's closest point on a rectangle is an endpoint or a corner
            # projection unless it intersects its interior (excluded by the DDA).
            for px, py in ((ax, ay), (bx, by)):
                ex, ey = max(x - px, 0.0, px - x - 1), max(y - py, 0.0, py - y - 1)
                if ex * ex + ey * ey < radius_squared:
                    return False
            if length_squared:
                for cx, cy in ((x, y), (x + 1, y), (x, y + 1), (x + 1, y + 1)):
                    t = min(1.0, max(0.0, ((cx - ax) * dx + (cy - ay) * dy) / length_squared))
                    ex, ey = cx - ax - t * dx, cy - ay - t * dy
                    if ex * ex + ey * ey < radius_squared:
                        return False
    return True


@compile_numeric
def _gathering_candidates(
    blocked: BoolArray,
    reachable: BoolArray,
    center_x: float,
    center_y: float,
    spacing: float,
    row_height: float,
    radius: float,
    clearance: float,
) -> FloatArray:
    height, width = blocked.shape
    top = floor(max(-center_y, -radius) / row_height)
    bottom = min(ceil((height - center_y) / row_height), floor(radius / row_height) + 1)
    left_edge = max(-center_x, -radius)
    bounds = np.empty((2, 2), dtype=np.int64)
    for parity in range(2):
        offset = parity * spacing / 2
        bounds[parity, 0] = floor((left_edge - offset) / spacing)
        bounds[parity, 1] = min(
            ceil((width - center_x - offset) / spacing), floor((radius - offset) / spacing) + 1
        )
    columns = max(0, bounds[0, 1] - bounds[0, 0], bounds[1, 1] - bounds[1, 0])
    candidates = np.empty((max(0, bottom - top) * columns, 2), dtype=np.float64)
    count = 0
    for row in range(top, bottom):
        y = center_y + row * row_height
        if not 0 <= y < height:
            continue
        parity = row % 2
        offset = parity * spacing / 2
        for column in range(bounds[parity, 0], bounds[parity, 1]):
            x = center_x + column * spacing + offset
            if (
                0 <= x < width
                and reachable[int(y), int(x)]
                and _disc_clear(blocked, x, y, x, y, clearance)
            ):
                candidates[count, 0], candidates[count, 1] = x, y
                count += 1
    return candidates[:count]


@compile_numeric
def _group_branch(
    costs: FloatArray,
    blocked: BoolArray,
    following: IntArray,
    start: int,
    gx: float,
    gy: float,
    bx: float,
    by: float,
    maximum_distance: float,
) -> tuple[IntArray, int, bool, float]:
    """Walk the shared field only as far as this member's visible exit.

    Keep the compensated sum in registers. Copy the retained prefix directly
    into the final route, without building the discarded suffix or its points.
    """
    width = costs.shape[1]
    index = start
    steps = 0
    high = low = 0.0
    while True:
        if following[index] != -1:
            index = following[index]
            steps += 1
            value = costs[index // width, index % width]
            total = high + value
            low += (high - total) + value if abs(high) >= abs(value) else (value - total) + high
            high = total
        reached = following[index] == -1
        ax = gx if reached else index % width + 0.5
        ay = gy if reached else index // width + 0.5
        if (ax - bx) ** 2 + (ay - by) ** 2 <= maximum_distance**2 and _clear_segment(
            costs, blocked, ax, ay, bx, by, inf
        ):
            tail, price = _segment_path(costs, blocked, ax, ay, bx, by, inf, high, low, 0.0)
            assert len(tail), "certified group branch must remain passable"
            retained = np.empty(steps + len(tail), dtype=np.int64)
            for i in range(steps):
                retained[i] = start
                start = following[start]
            retained[steps:] = tail
            return retained, max(0, steps - int(reached)), reached, price
        if reached:
            return np.empty(0, dtype=np.int64), 0, False, 0.0


@compile_parallel_numeric
def _visible_waypoints(
    queries: FloatArray,
    costs: FloatArray,
    blocked: BoolArray,
    points: FloatArray,
) -> IntArray:
    result = np.zeros(len(queries), dtype=np.int64)
    height, width = blocked.shape
    # Each parallel chunk gets a private mask only if a building covers a route
    # endpoint. Restore both cells after each row, keeping impassable terrain.
    mask = blocked
    private = False
    for index in range(len(queries)):
        ax, ay, radius = queries[index, 0], queries[index, 1], queries[index, 2]
        start, end = queries[index, 3], queries[index, 4]
        gx, gy = queries[index, 5], queries[index, 6]
        if not (0 <= ax < width and 0 <= ay < height and 0 <= gx < width and 0 <= gy < height):
            raise ValueError("route endpoint outside map")
        if not 0 <= start <= end <= len(points):
            raise ValueError("invalid waypoint window")
        sx, sy, ex, ey = int(ax), int(ay), int(gx), int(gy)
        embedded = blocked[sy, sx] or blocked[ey, ex]
        if embedded:
            if not private:
                mask = blocked.copy()
                private = True
            mask[sy, sx] = np.isinf(costs[sy, sx])
            mask[ey, ex] = np.isinf(costs[ey, ex])
        for candidate in range(int(end) - 1, int(start) - 1, -1):
            bx, by = points[candidate]
            if not (0 <= bx < width and 0 <= by < height):
                raise ValueError("waypoint outside map")
            # Forest is slower terrain, not an obstruction. Permit equal-cost
            # shortcuts inside it while retaining the cheaper route around it.
            maximum = max(1.0, costs[floor(ay), floor(ax)], costs[floor(by), floor(bx)])
            if _clear_segment(costs, mask, ax, ay, bx, by, maximum, radius):
                result[index] = candidate - int(start) + 1
                break
        if embedded:
            mask[sy, sx] = blocked[sy, sx]
            mask[ey, ex] = blocked[ey, ex]
    return result
