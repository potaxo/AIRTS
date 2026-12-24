"""Routing correctness, cache independence, and geometric clearance."""

from collections.abc import Callable
from heapq import heappop, heappush
from random import Random

import numpy as np
import pytest
from tests.maps import placement, scenario_map

from airts import _native
from airts.contracts.spatial import Point
from airts.navigation.collision.geometry import _solve_step
from airts.navigation.pathfinding import (
    PathfindingError,
    PathResult,
    RouteDeferred,
    RoutingService,
    passable_segment_cells,
)
from airts.world.map import GameMap


def test_gathering_annulus_keeps_previous_slots_and_breaks_distance_ties_by_y_then_x() -> None:
    center = Point(3, 3)
    previous = (center, Point(4, 3))
    rows = np.array([(4, 3), (5, 3), (3, 5), (3, 1), (1, 3), (5, 4)], dtype=float)
    slots = _native.gathering_slots(previous, rows, center, 1, 2)
    assert slots == (*previous, Point(3, 1), Point(1, 3), Point(5, 3), Point(3, 5))
    with pytest.raises(ValueError):
        _native.gathering_slots(previous, rows.ravel(), center, 1, 2)


def test_route_nodes_retain_order_and_bound_the_intermediate_centers() -> None:
    nodes = [None] * 12
    points = [None] * 12
    indices = np.array([0, 1, 5, 6, 10], dtype=np.int64)
    cells, centers = _native.path_nodes(indices, 4, nodes, points, 2)
    assert cells == ((0, 0), (1, 0), (1, 1), (2, 1), (2, 2))
    assert centers == (Point(1.5, 0.5), Point(1.5, 1.5))
    assert _native.path_nodes(indices, 4, nodes, points, 0) == (cells, ())
    assert [i for i, point in enumerate(points) if point is not None] == [1, 5]
    with pytest.raises(ValueError, match="center count"):
        _native.path_nodes(indices, 4, nodes, points, len(indices))
    for invalid in (-1, len(nodes)):
        indices[-1] = invalid
        with pytest.raises(IndexError):
            _native.path_nodes(indices, 4, nodes, points, 0)


def test_native_search_rejects_bad_heap_and_mismatched_buffers() -> None:
    terrain = np.ones((2, 3))
    blocked = np.zeros((2, 3), dtype=np.bool_)
    costs = np.zeros(6)
    following = np.full(6, -1, dtype=np.int64)
    heap = np.full(6, 6, dtype=np.int64)
    slots = np.zeros(6, dtype=np.int64)
    with pytest.raises(ValueError, match="frontier"):
        _native.expand_field(terrain, blocked, costs, following, heap, slots, 1, 0)
    for starts in ((0, 6), (0, -1)):
        with pytest.raises(ValueError, match="bounds"):
            _native.expand_field(
                terrain, blocked, costs, following, heap, slots, 1, starts, 0.5, np.empty(6)
            )
    with pytest.raises(ValueError, match="bounds"):
        _native.expand_field(
            terrain, blocked, costs, following, heap, slots, 1, (0,), 0.5, np.empty(6), 6
        )
    with pytest.raises(ValueError, match="shape"):
        _native.expand_field(terrain, blocked[:1], costs, following, heap, slots, 1, 0)


def test_arrival_area_uses_body_clear_goals_and_bounds_its_cache(
    make_map: Callable[[int], GameMap],
) -> None:
    router = RoutingService(make_map(1), maximum_fields=2)
    anchor = Point(5.5, 5.5)
    blocked = frozenset({(5, 5)})
    goals = router.arrival_goals(anchor, 2, 0.45, blocked)
    assert goals and anchor not in goals
    assert all(point.distance_to(anchor) <= 2 for point in goals)
    assert all(router.disc_segment(point, point, blocked, 0.45) for point in goals)
    assert not router.arrival_goals(anchor, 0.2, 0.45, blocked)
    for index in range(20):
        router.arrival_goals(Point(1.5 + index % 8, 1.5 + index // 8), 2, 0.45, blocked)
        assert len(router._arrival_goal_cache) <= router.maximum_fields * 4
    assert router.arrival_goals(anchor, 2, 0.45, blocked) == goals
    assert anchor in router.arrival_goals(anchor, 2, 0.45, frozenset())
    router.clear()
    assert not router._arrival_goal_cache


def test_batch_terrain_costs_sample_centers_and_reject_invalid_coordinates() -> None:
    game_map = scenario_map(
        "terrain_cost_sampling",
        "Terrain cost sampling",
        (4, 2),
        [placement("unit", "scout", 0.5, 0.5)],
        terrain={"rows": [["grass", "forest", "road", "bridge"], ["water"] * 4]},
    )
    router = RoutingService(game_map)
    positions = np.array([[0.1, 0.8], [1.9, 0.1], [2.0, 0.5], [3.5, 0.5], [0.5, 1.5]])
    np.testing.assert_array_equal(
        router.movement_costs_at(positions), [1.0, 1.5, 0.75, 0.8, float("inf")]
    )
    for point in [(-0.1, 0.5), (4.0, 0.5), (0.5, -0.1), (0.5, 2.0), (float("nan"), 0.5)]:
        with pytest.raises(ValueError, match="movement position outside map"):
            router.movement_costs_at(np.array([point]))


def test_weighted_routes_match_independent_forward_search() -> None:
    rng = Random(41)
    game_map = scenario_map(
        "routing",
        "Routing",
        (12, 12),
        [placement("unit", "scout", 0.5, 0.5)],
        terrain={
            "rows": [
                [
                    rng.choice(("grass", "road", "forest"))
                    if x == 0 and y == 0
                    else rng.choice(("grass", "road", "forest", "water"))
                    for x in range(12)
                ]
                for y in range(12)
            ]
        },
    )
    router = RoutingService(game_map)
    passable = [(x, y) for y in range(12) for x in range(12) if game_map.is_cell_passable((x, y))]
    for _ in range(50):
        start, end = rng.sample(passable, 2)
        costs = {start: 0.0}
        queue = [(0.0, start)]
        while queue:
            cost, cell = heappop(queue)
            if cost != costs[cell]:
                continue
            x, y = cell
            for neighbor in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
                if not game_map.is_cell_passable(neighbor):
                    continue
                candidate = cost + game_map.terrain_at_cell(neighbor).movement_cost
                if candidate < costs.get(neighbor, float("inf")):
                    costs[neighbor] = candidate
                    heappush(queue, (candidate, neighbor))
        a, b = Point(start[0] + 0.5, start[1] + 0.5), Point(end[0] + 0.5, end[1] + 0.5)
        segment = passable_segment_cells(game_map, a, b)
        direct = router.segment_path(a, b, frozenset(), maximum_cost=float("inf"))
        assert (direct.cells if direct is not None else None) == segment
        if direct is not None:
            assert direct.cost == sum(
                game_map.terrain_at_cell(c).movement_cost for c in segment[1:]
            )
        assert router.can_reach_any(a, (b,), frozenset()) == (end in costs)
        reached = router.reachable_cells(start, frozenset())
        assert int(reached.sum()) == len(costs)
        assert all(reached[y, x] for x, y in costs)
        assert router.disc_segment(a, b, frozenset(), 0.0, 1.0) == (
            segment is not None
            and all(game_map.terrain_at_cell(c).movement_cost <= 1 for c in segment)
        )
        if end not in costs:
            with pytest.raises(PathfindingError, match="NO_PATH"):
                router.shared_path(a, b)
            continue
        result = router.shared_path(a, b)
        assert result.cost == pytest.approx(costs[end])
        assert result.cells[0] == start and result.cells[-1] == end
        assert all(
            abs(a[0] - b[0]) + abs(a[1] - b[1]) == 1
            for a, b in zip(result.cells, result.cells[1:], strict=False)
        )
        assert result.waypoints[-1] == b


def test_connectivity_tracks_obstacles_and_does_not_depend_on_cached_searches(
    make_map: Callable[[int], GameMap],
) -> None:
    router = RoutingService(make_map(1), maximum_fields=1)
    start, goal = Point(1.5, 1.5), Point(10.5, 10.5)
    wall = frozenset((5, y) for y in range(12))
    assert not router.can_reach_any(start, (goal,), wall)
    assert router.can_reach_any(start, (goal,), wall - {(5, 6)})
    assert router.can_reach_any(start, (goal, start), wall)
    assert not router.can_reach_any(start, (Point(5.5, 5.5),), wall)
    assert not router.can_reach_any(Point(5.5, 5.5), (goal,), wall)
    with pytest.raises(ValueError, match="passable"):
        router.reachable_cells((5, 5), wall)
    router.clear()
    assert not router.can_reach_any(start, (goal,), wall)
    assert router.field_build_count == 0

    starts = np.asarray(
        [(x + 0.5, y + 0.5) for y in range(12) for x in range(12)]
        + [(-0.1, 0.0), (12.0, 1.0), (float("nan"), 1.0), (1.0, float("inf"))]
    )
    for obstacles in (wall, wall - {(5, 6)}, frozenset()):
        for goals in ((), (goal,), (goal, start), (Point(5.5, 5.5), Point(-1, -1))):
            expected = [router.can_reach_any(Point(x, y), goals, obstacles) for x, y in starts]
            assert router.can_reach_many(starts, goals, obstacles).tolist() == expected
            labels = {router.connection_label(p, obstacles) for p in goals}
            labels.discard(-1)
            assert [
                router.connection_label(Point(x, y), obstacles) in labels for x, y in starts
            ] == expected
    assert router.can_reach_many(np.empty((0, 2)), (goal,), wall).size == 0
    with pytest.raises(ValueError, match="x and y"):
        router.can_reach_many(np.zeros((3, 3)), (goal,), wall)
    assert router.field_build_count == 0


def test_batch_connectivity_keeps_distinct_components_across_bitmap_words() -> None:
    game_map = scenario_map(
        "isolated_cells", "Isolated cells", (20, 20), [placement("seed", "scout", 1.5, 1.5)]
    )
    router = RoutingService(game_map)
    blocked = frozenset((x, y) for y in range(20) for x in range(20) if (x + y) % 2)
    points = [Point(x + 0.5, y + 0.5) for y in range(20) for x in range(20)]
    goals = tuple(points[::6]) + (Point(-1, -1), Point(float("nan"), 1), points[-1])
    starts = np.asarray([(p.x, p.y) for p in points])
    expected = [router.can_reach_any(p, goals, blocked) for p in points]
    assert router.can_reach_many(starts, goals, blocked).tolist() == expected
    assert router.can_reach_many(starts, goals[::-1] * 2, blocked).tolist() == expected
    assert router.field_build_count == 0


def test_branch_cost_continues_python_compensated_sum_without_changing_rounding() -> None:
    game_map = scenario_map(
        "branch_cost",
        "Branch cost",
        (160, 4),
        [placement("unit", "scout", 0.5, 0.5)],
        terrain={"rows": [["bridge", "grass", "forest", "road"] * 40 for _ in range(4)]},
    )
    router = RoutingService(game_map)
    path = router.shared_path(Point(0.5, 0.5), Point(159.5, 0.5))
    assert path.prefix_costs is not None
    for index in range(1, len(path.cells), 11):
        x, y = path.cells[index]
        branch = router.segment_path(
            Point(x + 0.5, y + 0.5),
            Point(158.5, 3.5),
            frozenset(),
            maximum_cost=float("inf"),
            initial_cost=float(path.prefix_costs[index, 0]),
            initial_correction=float(path.prefix_costs[index, 1]),
        )
        assert branch is not None
        cells = path.cells[: index + 1] + branch.cells[1:]
        assert branch.cost == sum(game_map.terrain_at_cell(c).movement_cost for c in cells[1:])


@pytest.mark.parametrize(
    "start,anchor,target",
    [
        (Point(0.2, 0.2), Point(159.8, 0.8), Point(158.2, 3.2)),
        (Point(0.2, 0.2), Point(0.8, 0.8), Point(138.2, 2.2)),
        (Point(0.5, 0.5), Point(0.5, 0.5), Point(138.2, 2.2)),
    ],
)
def test_numeric_group_branches_retain_endpoints_and_complete_weighted_cost(
    start: Point, anchor: Point, target: Point
) -> None:
    game_map = scenario_map(
        "numeric_group_branch",
        "Numeric group branch",
        (160, 4),
        [placement("unit", "scout", 0.2, 0.2)],
        terrain={"rows": [["forest", "grass", "bridge", "road"] * 40] * 4},
    )
    router = RoutingService(game_map)
    route = router.group_path(start, anchor, target, frozenset(), compact_approach=True)
    assert route.cells[0] == game_map.cell_for(start)
    assert route.cells[-1] == game_map.cell_for(target)
    assert route.waypoints[-1] == target
    assert all(game_map.is_cell_passable(cell) for cell in route.cells)
    assert route.cost == pytest.approx(
        sum(game_map.terrain_at_cell(cell).movement_cost for cell in route.cells[1:]),
        rel=1e-14,
        abs=1e-12,
    )
    if start != anchor and game_map.cell_for(start) == game_map.cell_for(anchor):
        assert route.waypoints[0] == anchor


def test_search_allowance_defers_cold_routes_but_admits_cached_and_direct_routes(
    make_map: Callable[[int], GameMap],
) -> None:
    router = RoutingService(make_map(1))
    start, goal = Point(0.5, 0.5), Point(10.5, 10.5)
    blocked = frozenset({(5, 5)})
    allowance = router.automation_allowance(8, search_limit=1)
    route = router.group_path(
        start, goal, goal, blocked, compact_approach=True, allowance=allowance
    )
    assert allowance.search_remaining == 0
    assert router.field_build_count == 1
    assert (
        router.group_path(start, goal, goal, blocked, compact_approach=True, allowance=allowance)
        == route
    )
    other = Point(10.5, 9.5)
    with pytest.raises(RouteDeferred):
        router.group_path(start, other, other, blocked, allowance=allowance)
    assert router.field_build_count == 1
    assert router.group_path(
        start, other, Point(1.5, 0.5), blocked, allowance=allowance
    ).waypoints == (Point(1.5, 0.5),)
    router.begin_tick()
    renewed = router.automation_allowance(8, search_limit=1)
    assert router.group_path(start, other, other, blocked, allowance=renewed).waypoints[-1] == other


def test_gathering_route_can_reach_its_station_after_shared_anchor_is_cut_off(
    make_map: Callable[[int], GameMap],
) -> None:
    router = RoutingService(make_map(1))
    start, target, anchor = Point(0.5, 0.5), Point(4.5, 4.5), Point(6.5, 4.5)
    blocked = frozenset((5, y) for y in range(12)) | {(2, 2)}
    route = router.group_path(start, anchor, target, blocked, compact_approach=True)
    assert route.waypoints[-1] == target
    assert blocked.isdisjoint(route.cells)


def test_thousand_routes_share_one_field_and_cache_eviction_preserves_routes(
    make_map: Callable[[int], GameMap],
) -> None:
    router = RoutingService(make_map(1), maximum_fields=1)
    goal = Point(10.5, 10.5)
    expected = router.shared_path(Point(1.5, 1.5), goal)
    for i in range(1000):
        router.shared_path(Point(i % 10 + 0.5, i // 10 % 10 + 0.5), goal)
    assert router.field_build_count == 1
    router.shared_path(Point(1.5, 1.5), Point(9.5, 9.5))
    assert router.cached_field_count == 1
    assert router.shared_path(Point(1.5, 1.5), goal) == expected
    wall = frozenset((5, y) for y in range(12))
    with pytest.raises(PathfindingError, match="NO_PATH"):
        router.shared_path(Point(1.5, 1.5), goal, wall)
    assert router.shared_path(Point(1.5, 1.5), goal) == expected


def test_multi_goal_route_chooses_reachable_goal_independent_of_input_order(
    make_map: Callable[[int], GameMap],
) -> None:
    router = RoutingService(make_map(1))
    start = Point(1.5, 1.5)
    goals = (Point(10.5, 10.5), Point(2.5, 1.5))
    assert router.shared_path_to_any(start, goals) == router.shared_path_to_any(start, goals[::-1])
    assert router.shared_path_to_any(start, goals)[0] == goals[1]
    assert router.field_build_count == 1
    assert router.shared_path(start, start).waypoints == ()


@pytest.mark.parametrize("goal_count", [1, 2])
@pytest.mark.parametrize("with_wall", [False, True], ids=["open", "blocked"])
def test_compiled_fields_preserve_exact_reverse_dijkstra_routes(
    goal_count: int, with_wall: bool
) -> None:
    """Cost ties must retain the pre-optimization path, not merely its length."""
    rng = Random(83)
    game_map = scenario_map(
        "field_order",
        "Field order",
        (8, 8),
        [placement("unit", "scout", 0.5, 0.5)],
        terrain={
            "rows": [[rng.choice(("grass", "road", "forest")) for _ in range(8)] for _ in range(8)]
        },
    )
    goals = (Point(7.5, 7.5), Point(0.5, 7.5))[:goal_count]
    blocked = frozenset((4, y) for y in range(8)) if with_wall else frozenset()
    costs = [float("inf")] * 64
    following = [-1] * 64
    queue = []
    for goal in sorted(goals, key=lambda p: (p.y, p.x)):
        index = int(goal.y) * 8 + int(goal.x)
        costs[index] = 0.0
        heappush(queue, (0.0, index))
    while queue:
        distance, current = heappop(queue)
        if distance != costs[current]:
            continue
        x, y = current % 8, current // 8
        candidate = distance + game_map.terrain_at_cell((x, y)).movement_cost
        for nx, ny in ((x, y - 1), (x - 1, y), (x + 1, y), (x, y + 1)):
            if not game_map.contains_cell((nx, ny)) or (nx, ny) in blocked:
                continue
            neighbor = ny * 8 + nx
            if candidate < costs[neighbor]:
                costs[neighbor] = candidate
                following[neighbor] = current
                heappush(queue, (candidate, neighbor))
    router = RoutingService(game_map)
    repairs = RoutingService(game_map)
    for index in range(64):
        start = Point(index % 8 + 0.5, index // 8 + 0.5)
        if game_map.cell_for(start) in blocked:
            continue
        if costs[index] == float("inf"):
            with pytest.raises(PathfindingError, match="NO_PATH"):
                router.shared_path_to_any(start, goals, blocked)
            if goal_count == 1:
                with pytest.raises(PathfindingError, match="NO_PATH"):
                    repairs.recovery_path(start, goals[0], blocked)
            continue
        expected = [index]
        current = index
        while following[current] != -1:
            current = following[current]
            expected.append(current)
        _, path = router.shared_path_to_any(start, goals, blocked)
        assert path.cells == tuple((i % 8, i // 8) for i in expected)
        assert path.cost == costs[index]
        if goal_count == 1:
            assert repairs.recovery_path(start, goals[0], blocked) == path
            assert repairs.cached_field_count == 0


def test_cold_repair_search_stays_directed_and_keeps_the_shared_field() -> None:
    game_map = scenario_map(
        "repair_corridor", "Repair corridor", (96, 64), [placement("unit", "scout", 1.5, 1.5)]
    )
    start, goal = Point(20.5, 32.5), Point(75.5, 32.5)
    reference = RoutingService(game_map)
    expected = reference.shared_path(start, goal)
    router = RoutingService(game_map, maximum_fields=1)
    shared_goal = Point(20.5, 34.5)
    router.shared_path(start, shared_goal)
    before = router.expanded_cell_count
    assert router.recovery_path(start, goal, frozenset()) == expected
    assert router.expanded_cell_count - before == len(expected.cells)
    assert router.expanded_cell_count - before < reference.expanded_cell_count
    before = router.expanded_cell_count
    router.recovery_path(start, shared_goal, frozenset())
    assert router.expanded_cell_count == before


def test_recovery_reuses_settled_paths_and_retargets_the_open_frontier() -> None:
    rng = Random(51)
    terrain = {
        "rows": [
            [rng.choice(("grass", "road", "forest", "bridge")) for _ in range(48)]
            for _ in range(48)
        ]
    }
    game_map = scenario_map(
        "repairs", "Repairs", (48, 48), [placement("unit", "scout", 1.5, 1.5)], terrain=terrain
    )
    router, reference = RoutingService(game_map), RoutingService(game_map)
    blocked = frozenset((21, y) for y in range(34))
    requests = [
        (Point(x + 0.5, y + 0.5), Point(32.25 + (i % 2) * 0.5, 33.5), blocked)
        for i, (x, y) in enumerate([(2, 4), (3, 3), (47, 2), (4, 44), (42, 45), (2, 4), (32, 33)])
    ]
    paths = router.recovery_paths(requests)
    for request, path in zip(requests, paths, strict=True):
        expected = reference.shared_path(*request)
        assert isinstance(path, PathResult) and path == expected
        np.testing.assert_array_equal(path.prefix_costs, expected.prefix_costs)
    assert router.expanded_cell_count <= game_map.width * game_map.height
    assert router.cached_field_count == 0
    assert router.field_build_count == 1


def test_recovery_batch_keeps_claim_order_and_isolates_cold_searches() -> None:
    game_map = scenario_map(
        "recovery_batch", "Recovery batch", (96, 64), [placement("unit", "scout", 1.5, 1.5)]
    )
    router = RoutingService(game_map, maximum_fields=1)
    reference = RoutingService(game_map)
    start, warm = Point(2.5, 2.5), Point(6.5, 5.5)
    resident = router.shared_path(start, warm)
    empty: frozenset[tuple[int, int]] = frozenset()
    wall = frozenset((48, y) for y in range(64))
    requests = [
        (start, Point(88.5, 31.5), empty),
        (start, warm, empty),
        (start, Point(88.5, 31.5), wall),
        (Point(5.5, 1.5), Point(88.25, 31.25), empty),
        (start, Point(15.5, 43.5), wall),
        (start, Point(48.5, 40.5), wall),
        (Point(2.5, 60.5), Point(64.5, 12.5), empty),
    ]
    # Reuse each search lane within a batch and across batches with other
    # endpoints and obstacle masks. An open heap must not leak into the next A*.
    for batch in (requests * 3, requests[::-1]):
        paths = router.recovery_paths(batch)
        for request, path in zip(batch, paths, strict=True):
            try:
                expected = reference.shared_path(*request)
            except PathfindingError as error:
                assert isinstance(path, PathfindingError)
                assert str(path) == str(error)
            else:
                assert path == expected
                np.testing.assert_array_equal(path.prefix_costs, expected.prefix_costs)
        before = router.expanded_cell_count
        assert router.shared_path(start, warm) == resident
        assert router.expanded_cell_count == before
        assert router.cached_field_count == 1


def test_recovery_search_survives_ticks_and_distant_edits_but_reopens_a_blocked_leg() -> None:
    game_map = scenario_map(
        "resume", "Resume search", (48, 32), [placement("unit", "scout", 1.5, 1.5)]
    )
    router = RoutingService(game_map)
    start, follower = Point(14.5, 3.5), Point(8.5, 3.5)
    goal, offset = Point(2.5, 3.5), Point(2.25, 3.75)
    empty: frozenset[tuple[int, int]] = frozenset()
    far = frozenset({(40, 20)})
    blocked = far | {(6, 3)}
    original = router.recovery_path(start, goal, empty)
    expanded = router.expanded_cell_count
    router.begin_tick()
    router.update_buildings(empty, far)
    nearby = router.recovery_path(follower, offset, far)
    assert nearby == RoutingService(game_map).shared_path(follower, offset, far)
    assert nearby.waypoints[-1] == offset
    assert router.expanded_cell_count == expanded
    assert router.field_build_count == 1

    router.update_buildings(far, blocked)
    detour = router.recovery_path(start, goal, blocked)
    assert detour == RoutingService(game_map).shared_path(start, goal, blocked)
    assert (6, 3) in original.cells and (6, 3) not in detour.cells
    router.update_buildings(blocked, far)
    assert router.recovery_path(start, goal, far) == original
    assert router.field_build_count == 3


def test_local_building_changes_reuse_only_untouched_frontiers() -> None:
    game_map = scenario_map(
        "local_change", "Local change", (20, 12), [placement("unit", "scout", 1.5, 1.5)]
    )
    router = RoutingService(game_map)
    goal, near, far = Point(1.5, 1.5), Point(2.5, 1.5), Point(18.5, 1.5)
    empty: frozenset[tuple[int, int]] = frozenset()
    wall = frozenset((10, y) for y in range(12))
    router.shared_path(near, goal)
    previous = router.obstacle_mask(empty)
    router.update_buildings(empty, wall)
    assert not previous[1, 10] and router.obstacle_mask(wall)[1, 10]
    assert router.cached_field_count == 1
    assert router.recovery_path(near, goal, wall).waypoints == (goal,)
    with pytest.raises(PathfindingError, match="NO_PATH"):
        router.shared_path(far, goal, wall)
    assert router.field_build_count == 1
    opened = wall - {(10, 1)}
    router.update_buildings(wall, opened)
    assert router.cached_field_count == 0
    assert router.shared_path(far, goal, opened) == RoutingService(game_map).shared_path(
        far, goal, opened
    )
    router.update_buildings(opened, wall)
    with pytest.raises(PathfindingError, match="NO_PATH"):
        router.recovery_path(far, goal, wall)
    builds, expanded = router.field_build_count, router.expanded_cell_count
    with pytest.raises(PathfindingError, match="NO_PATH"):
        router.recovery_path(Point(17.5, 2.5), goal, wall)
    assert (router.field_build_count, router.expanded_cell_count) == (builds, expanded)

    router.update_buildings(wall, opened)
    assert router.recovery_path(far, goal, opened) == RoutingService(game_map).shared_path(
        far, goal, opened
    )


@pytest.mark.parametrize(
    "start,end", [(Point(0.5, 0.5), Point(2.5, 2.5)), (Point(2.5, 2.5), Point(0.5, 0.5))]
)
def test_segment_rejects_corner_cutting(
    make_map: Callable[[int], GameMap], start: Point, end: Point
) -> None:
    assert passable_segment_cells(make_map(1), start, end, frozenset({(1, 0)})) is None


def test_multi_goal_search_budget_keeps_settled_paths_available(
    make_map: Callable[[int], GameMap],
) -> None:
    router = RoutingService(make_map(1))
    goals = (Point(9.5, 9.5), Point(10.5, 9.5))
    allowance = router.automation_allowance(1, search_limit=1)
    first = router.shared_path_to_any(Point(9.5, 8.5), goals, allowance=allowance)
    assert allowance.search_remaining == 0
    assert router.shared_path_to_any(Point(9.5, 8.5), goals, allowance=allowance) == first
    with pytest.raises(RouteDeferred):
        router.shared_path_to_any(Point(0.5, 0.5), goals, allowance=allowance)
    assert router.field_build_count == 1
    router.begin_tick()
    router.shared_path_to_any(
        Point(0.5, 0.5), goals, allowance=router.automation_allowance(1, search_limit=1)
    )
    assert router.field_build_count == 1


def test_prepared_goals_retain_exact_endpoints_and_refresh_with_obstacles(
    make_map: Callable[[int], GameMap],
) -> None:
    router = RoutingService(make_map(1))
    start = Point(0.5, 0.5)
    first, second = Point(8.25, 8.25), Point(8.75, 8.75)
    assert router.shared_path_to_any(start, (first,))[1].waypoints[-1] == first
    assert router.shared_path_to_any(start, (second,))[1].waypoints[-1] == second
    wall = frozenset((4, y) for y in range(8))
    route = router.shared_path_to_any(start, (second,), wall)[1]
    assert not set(route.cells) & wall
    assert route.waypoints[-1] == second
    with pytest.raises(PathfindingError, match="TARGET_NOT_PASSABLE"):
        router.shared_path_to_any(start, (second,), frozenset({(8, 8)}))
    router.clear()
    assert router.shared_path_to_any(start, (second,))[1].waypoints[-1] == second


def test_route_budgets_are_shared_and_reset_per_tick(make_map: Callable[[int], GameMap]) -> None:
    router = RoutingService(make_map(1), automation_budget=3, combat_budget=1)
    first, second = router.automation_allowance(2), router.automation_allowance(2)
    assert first.claim() and first.claim() and not first.claim()
    assert second.claim() and not second.claim()
    assert router.claim_combat_route() and not router.claim_combat_route()
    router.begin_tick()
    assert router.automation_allowance(1).claim() and router.claim_combat_route()


@pytest.mark.parametrize(
    "start,end,clear",
    [
        (Point(1.5, 4.7), Point(9.5, 4.7), False),
        (Point(1.5, 4.5), Point(9.5, 4.5), True),
        (Point(4.7, 1.5), Point(4.7, 9.5), False),
        (Point(4.5, 1.5), Point(4.5, 9.5), True),
        (Point(4.65, 4.65), Point(4.65, 4.65), True),
        (Point(4.7, 4.7), Point(4.7, 4.7), False),
        (Point(1.5, 4.0), Point(8.5, 5.0), False),
        (Point(0.1, 1.5), Point(3.5, 1.5), False),
    ],
)
def test_shortcuts_require_disc_clearance_in_both_directions(
    make_map: Callable[[int], GameMap],
    start: Point,
    end: Point,
    clear: bool,
) -> None:
    router = RoutingService(make_map(1))
    blocked = frozenset({(5, 5)})
    assert router.disc_segment(start, end, blocked, 0.45) is clear
    assert router.disc_segment(end, start, blocked, 0.45) is clear


def test_disc_shortcut_retains_a_one_cell_corridor(make_map: Callable[[int], GameMap]) -> None:
    router = RoutingService(make_map(1))
    blocked = frozenset((x, y) for x in range(12) for y in (4, 6))
    start, end = Point(1.5, 5.5), Point(10.5, 5.5)
    assert router.disc_segment(start, end, blocked, 0.45)
    assert router.segment_path(start, end, blocked, radius=0.45) == router.segment_path(
        start, end, blocked
    )
    start, end = Point(1.5, 5.4), Point(10.5, 5.4)
    assert not router.disc_segment(start, end, blocked, 0.45)
    assert router.segment_path(start, end, blocked) is not None
    assert router.segment_path(start, end, blocked, radius=0.45) is None


def test_clearance_solver_respects_all_planes_and_speed() -> None:
    planes = [(-1.0, 0.0, -0.2), (0.0, 1.0, 0.1), (1.0, 0.0, -0.1)]
    x, y, feasible = _solve_step(1.0, 0.0, 0.5, np.asarray(planes), len(planes))
    assert feasible
    assert x == pytest.approx(0.2) and y == pytest.approx(0.1)
    assert x * x + y * y <= 0.5**2
    assert all(a * x + b * y >= bound - 1e-9 for a, b, bound in planes)
    _, _, feasible = _solve_step(0.0, 0.0, 0.5, np.asarray([(1.0, 0.0, 1.0)]), 1)
    assert not feasible


@pytest.mark.parametrize(
    "start,end",
    [
        (Point(0.5, 2.5), Point(4, 2)),
        (Point(4, 2), Point(0.5, 2.5)),
        (Point(2.5, 0.5), Point(2, 4)),
        (Point(2, 4), Point(2.5, 0.5)),
    ],
)
def test_segment_stops_at_integer_boundary_endpoints(
    make_map: Callable[[int], GameMap], start: Point, end: Point
) -> None:
    game_map = make_map(1)
    cells = passable_segment_cells(game_map, start, end)
    assert cells is not None
    assert cells[0] == game_map.cell_for(start)
    assert cells[-1] == game_map.cell_for(end)
    assert all(game_map.contains_cell(cell) for cell in cells)


def test_shared_field_stops_nearby_and_resumes_without_changing_routes(
    make_map: Callable[[int], GameMap],
) -> None:
    router = RoutingService(make_map(1))
    goal = Point(10.5, 10.5)
    router.shared_path(goal, goal)
    field = next(iter(router._fields.values()))
    assert sum(field.positions == -2) == 1
    assert field.size > 0
    starts = (Point(9.5, 10.5), Point(0.5, 0.5), Point(4.5, 8.5))
    for start in starts:
        expected = RoutingService(make_map(1)).shared_path(start, goal)
        assert router.shared_path(start, goal) == expected
    assert router.field_build_count == 1
    router.clear()
    for start in starts[::-1]:
        expected = RoutingService(make_map(1)).shared_path(start, goal)
        assert router.shared_path(start, goal) == expected


def test_batched_lookahead_matches_individual_checks_on_weighted_corners(
    make_map: Callable[[int], GameMap],
) -> None:
    game_map = make_map(1)
    router = RoutingService(game_map)
    starts = [Point(0.5, 0.5), Point(10.5, 9.5)]
    paths = [
        [Point(0.5, 0.5), Point(1.5, 0.5), Point(2.5, 2.5), Point(10.5, 10.5)],
        [Point(10.5, 9.5), Point(9.5, 9.5), Point(4.5, 3.5)],
    ]
    starts.extend([Point(2.5, 2.5), Point(0.5, 9.5)])
    paths.extend([[starts[-2]], [Point(0.5 + i / 4, 9.5) for i in range(30)]])
    blocked = frozenset({(1, 0), (5, 5)})
    expected = []
    for start, path in zip(starts, paths, strict=True):
        expected.append(
            next(
                (
                    i
                    for i in range(min(len(path) - 1, 16), 0, -1)
                    if router.disc_segment(start, path[i], blocked, 0.0, 1.0)
                ),
                0,
            )
        )
    windows = []
    queries = []
    for start, path in zip(starts, paths, strict=True):
        begin = len(windows)
        windows.extend((p.x, p.y) for p in path[1:17])
        queries.append([start.x, start.y, 0, begin, len(windows), path[-1].x, path[-1].y])
    points = np.asarray(windows)
    for repeat in (1, 257):
        rows = np.asarray(queries * repeat)
        assert router.visible_waypoint_rows(rows, points, blocked).tolist() == expected * repeat
    assert not router.visible_waypoint_rows(np.empty((0, 7)), points, blocked).size


def test_packed_lookahead_exempts_only_each_rows_building_endpoints() -> None:
    game_map = scenario_map(
        "embedded",
        "Embedded",
        (20, 20),
        [placement("seed", "scout", 1.5, 1.5)],
        terrain={"default": "grass", "rectangles": [[6, 1, 1, 1, "water"]]},
    )
    router = RoutingService(game_map)
    blocked = frozenset({(2, 1), (4, 1)})
    original = router.obstacle_mask(blocked).copy()
    points = np.asarray([[4.5, 1.5], [5.5, 1.5], [6.5, 1.5]])
    rows = np.asarray(
        [
            [2.5, 1.5, 0.25, 0, 1, 4.5, 1.5],
            [1.5, 1.5, 0, 0, 1, 4.5, 1.5],
            [4.5, 1.5, 0, 1, 2, 5.5, 1.5],
            [3.5, 1.5, 0, 1, 2, 5.5, 1.5],
            [5.5, 1.5, 0, 2, 3, 6.5, 1.5],
        ]
        * 701
    )
    assert router.visible_waypoint_rows(rows, points, blocked).tolist() == [1, 0, 1, 0, 0] * 701
    np.testing.assert_array_equal(router.obstacle_mask(blocked), original)
    with pytest.raises(ValueError, match="window"):
        router.visible_waypoint_rows(rows, points[:1], blocked)
