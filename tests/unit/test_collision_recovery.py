"""Geometric certificates for coherent recovery trajectories."""

from math import ceil, floor, sqrt

import numpy as np
import pytest

from airts.navigation.collision.neighbor_cache import (
    ContactNeighborRows,
    ContactNeighborWorkspace,
)
from airts.navigation.collision.returning import _project_anchor_gradient, _return_anchors
from airts.navigation.collision.solver import ContactScratch, advance_positions
from airts.world._numeric import DENSE_QUERY_MIN_ROWS, BoolArray, FloatArray, IntArray


@pytest.mark.parametrize("axis", [0, 1])
@pytest.mark.parametrize("side", [-1.0, 1.0])
def test_speed_limited_motion_still_stops_at_each_map_edge(axis: int, side: float) -> None:
    positions = np.array([[5.0, 5.0], [2.5, 2.5]])
    positions[0, axis] = 5.0 + side * 4.5
    targets = positions.copy()
    targets[:, axis] += side
    updated, _, _ = advance_positions(
        positions,
        targets,
        targets,
        np.full(2, 0.4),
        np.full(2, 0.3),
        np.ones(2),
        np.arange(2, dtype=np.int64),
        np.ones(2, dtype=np.bool_),
        np.zeros(2, dtype=np.bool_),
        np.zeros((10, 10), dtype=np.bool_),
        axis,
    )
    expected = positions.copy()
    expected[0, axis] += side * 0.1
    expected[1, axis] += side * 0.3
    np.testing.assert_allclose(updated, expected, rtol=0, atol=1e-10)


def test_dense_contact_rows_include_boundary_and_coincident_pairs_after_reuse() -> None:
    n = DENSE_QUERY_MIN_ROWS
    ids = np.arange(n + 1, dtype=np.int64)
    points = np.column_stack((4.0 + ids % 33, 4.0 + ids // 33))
    points[:4] = [(0, 0), (0, 0), (1, 0), (np.nextafter(1.0, 2.0), 0)]
    obstacles = np.zeros((40, 40), dtype=np.bool_)
    workspace = ContactNeighborWorkspace()
    for size in (n, n + 1, n):
        rows = workspace.prepare(points[:size], np.full(size, 0.25), np.full(size, 0.25), obstacles)
        assert rows is not None
        active = np.ones(size, dtype=np.bool_)
        advance_positions(
            points[:size],
            points[:size],
            points[:size],
            np.full(size, 0.25),
            np.full(size, 0.25),
            np.ones(size),
            ids[:size],
            active,
            ~active,
            obstacles,
            0,
            neighbor_rows=rows,
        )
        # The coincident body and the exact full-speed boundary survive.
        # The body one ULP beyond the query and self are excluded.
        np.testing.assert_array_equal(rows.ids[0, : rows.counts[0]], [1, 2])
        np.testing.assert_array_equal(rows.geometry[0, 1], [-1, 0, 1])
        normal = rows.geometry[0, 0, :2]
        assert np.linalg.norm(normal) == pytest.approx(1)
        np.testing.assert_array_equal(normal, -rows.geometry[1, 0, :2])
        assert rows.geometry[0, 0, 2] == 0


def test_recycled_contact_arrays_match_fresh_solves_after_a_crowd_disperses() -> None:
    workspace = ContactScratch()
    obstacles = np.zeros((24, 24), dtype=np.bool_)

    def solve(
        n: int, spacing: float, scratch: ContactScratch | None
    ) -> tuple[FloatArray, BoolArray, int]:
        ids = np.arange(n, dtype=np.int64)
        positions = np.column_stack((3.0 + ids * spacing, np.full(n, 4.0)))
        targets = positions.copy()
        targets[0, 0] += 2
        active = ids == 0
        return advance_positions(
            positions,
            targets,
            targets,
            np.full(n, 0.4),
            np.full(n, 0.3),
            np.ones(n),
            ids,
            active,
            ~active,
            obstacles,
            0,
            workspace=scratch,
        )

    for count, spacing in ((4, 0.81), (8, 0.81), (3, 2.0), (8, 1.0)):
        actual = solve(count, spacing, workspace)
        expected = solve(count, spacing, None)
        np.testing.assert_array_equal(actual[0], expected[0])
        np.testing.assert_array_equal(actual[1], expected[1])
        assert actual[2] == expected[2]


@pytest.mark.parametrize("cluster", [26, 36])
def test_parallel_neighbor_rows_preserve_contacts_with_overfull_bodies(cluster: int) -> None:
    count = DENSE_QUERY_MIN_ROWS
    ids = np.arange(count, dtype=np.int64)
    positions = np.column_stack((10.0 + ids % 32 * 1.5, 10.0 + ids // 32 * 1.5))
    # Exercise both a full compact row and a full broad-phase buffer.
    positions[:cluster] = (5.0, 5.0)
    # A driven body hits a passive chain in a cached row. Its correction
    # requires a second sweep, alongside the overfull coincident rows.
    positions[36:40] = [(8, 6), (8.76, 6), (9.52, 6), (10.28, 6)]
    targets = positions.copy()
    active = ids % 3 == 0
    targets[active, 0] += 4.0
    radii = np.where(ids % 2 == 0, 0.30, 0.45)
    speeds = np.where(ids % 2 == 0, 0.45, 0.28)
    obstacles = np.zeros((64, 64), dtype=np.bool_)
    obstacles[4, 6] = True
    cache = ContactNeighborWorkspace()
    assert cache.prepare(positions[:6], radii[:6], speeds[:6], obstacles) is None
    cached = cache.prepare(positions, radii, speeds, obstacles)
    assert cached is not None

    def advance(rows: ContactNeighborRows | None) -> tuple[FloatArray, BoolArray, int, IntArray]:
        work = np.zeros(4, dtype=np.int64)
        result, pressure, checks = advance_positions(
            positions,
            targets,
            targets,
            radii,
            speeds,
            np.ones(count),
            ids,
            active,
            ~active,
            obstacles,
            0,
            work=work,
            neighbor_rows=rows,
        )
        return result, pressure, checks, work

    reference, reference_pressure, checks, work = advance(None)
    result, pressure, cached_checks, cached_work = advance(cached)
    assert np.all(cached.counts[:cluster] == -1)
    assert np.all(cached.counts[cluster:] >= 0)
    np.testing.assert_array_equal(result, reference)
    np.testing.assert_array_equal(pressure, reference_pressure)
    assert pressure[37]
    assert cached_work[0] < work[0]
    assert cached_checks <= checks
    np.testing.assert_array_equal(cached_work[[1, 3]], work[[1, 3]])


@pytest.mark.parametrize("reverse", (False, True))
def test_resting_ranks_relay_contact_in_either_sweep_order(reverse: bool) -> None:
    ids = np.arange(DENSE_QUERY_MIN_ROWS, dtype=np.int64)
    positions = np.column_stack((4.0 + ids % 32 * 0.82, 4.0 + ids // 32 * 0.82))
    active = ids % 32 == 0
    targets = positions.copy()
    targets[active, 0] += 4
    obstacles = np.zeros((40, 40), dtype=np.bool_)
    radii, speeds = np.full(len(ids), 0.4), np.full(len(ids), 0.35)
    order = ids[::-1].copy() if reverse else ids
    args = (
        positions,
        targets,
        targets,
        radii,
        speeds,
        np.ones(len(ids)),
        order,
        active,
        ~active,
        obstacles,
        0,
    )
    rows = ContactNeighborWorkspace().prepare(positions, radii, speeds, obstacles)
    assert rows is not None
    expected, pressure, _ = advance_positions(*args)
    result, actual, _ = advance_positions(*args, neighbor_rows=rows)
    assert pressure[1] and not pressure[-1]
    np.testing.assert_array_equal(actual, pressure)
    np.testing.assert_array_equal(result, expected)


@pytest.mark.parametrize("count", [480, 960, DENSE_QUERY_MIN_ROWS])
def test_dense_screen_matches_full_sweeps_with_mixed_caps_and_changing_order(count: int) -> None:
    rng = np.random.default_rng(892)
    obstacles = np.zeros((60, 60), dtype=np.bool_)
    obstacles[:, 0] = True
    cache = ContactNeighborWorkspace()
    workspace = ContactScratch()
    for axis in (0, 1):
        positions = rng.uniform(2.0, 40.0, (count, 2))
        speeds = rng.uniform(0.1, 0.65, count)
        radii = rng.uniform(0.22, 0.48, count)
        active = rng.random(count) < 0.5
        targets = positions.copy()
        targets[active, axis] += 5.0
        args = (
            positions,
            targets,
            targets,
            radii,
            speeds,
            rng.uniform(1.0, 5.0, count),
            rng.permutation(count).astype(np.int64),
            active,
            ~active,
            obstacles,
            axis,
        )
        expected = advance_positions(*args)
        rows = cache.prepare(positions, radii, speeds, obstacles)
        assert rows is not None
        actual = advance_positions(*args, neighbor_rows=rows, workspace=workspace)
        np.testing.assert_array_equal(actual[0], expected[0])
        np.testing.assert_array_equal(actual[1], expected[1])


def test_return_request_finds_conflict_across_unticketed_goals_and_skips_distant_regions() -> None:
    # Separate all current bodies so only destination queries contribute work.
    ids = np.arange(8, dtype=np.int64)
    positions = np.column_stack((2.0 + 2 * ids, np.full(8, 8.0)))
    goals = positions.copy()
    goals[:, 1] = 3.0
    goals[:, 0] = [5.0, 5.7, 6.4, 6.8, 12.0, 12.7, 13.4, 13.8]
    requesting = ids == 0
    targets = positions.copy()
    targets[requesting] = goals[requesting]
    flags = np.zeros(8, dtype=np.bool_)
    work = np.zeros(4, dtype=np.int64)

    result, _, checks = advance_positions(
        positions,
        targets,
        goals,
        np.full(8, 0.3),
        np.full(8, 0.3),
        np.ones(8),
        ids,
        flags,
        ~flags,
        np.zeros((20, 20), dtype=np.bool_),
        0,
        work=work,
        recovering=requesting,
        recovery_ticks=np.where(requesting, 10, -1).astype(np.int64),
        recovery_released=flags,
        recovery_targets=goals,
        recovery_tolerances=np.full(8, 0.05),
        recovery_status=np.zeros(8, dtype=np.int64),
    )
    np.testing.assert_array_equal(result, positions)
    assert work[3] == 1  # The overlap at the far end blocks the whole first region.
    assert 0 < checks <= 6  # Three local edges, at most once from each endpoint.


@pytest.mark.parametrize("strict", [False, True], ids=["ordinary", "strict-with-outsider"])
def test_stalled_travel_does_not_displace_a_separated_queue(strict: bool) -> None:
    positions = np.array([[4.0, 5.0], [4.64, 5.0], [5.28, 5.0]])
    targets = positions.copy()
    targets[0, 0] += 0.02
    active = np.array([True, False, False])
    work = np.zeros(4, dtype=np.int64)

    result, _, _ = advance_positions(
        positions,
        targets,
        targets,
        np.full(3, 0.3),
        np.full(3, 0.4),
        np.ones(3),
        np.arange(3, dtype=np.int64),
        active,
        ~active,
        np.zeros((12, 12), dtype=np.bool_),
        0,
        work=work,
        stalled=active,
        contact_cohorts=np.array([1, 1, 0], dtype=np.int64) if strict else None,
    )

    np.testing.assert_array_equal(result, targets)
    assert work[1] == 0


def test_sparse_projection_releases_redundant_singular_contact_row() -> None:
    # Three radius-.5 discs are legally touching on the x axis. Their goals are
    # the same legal arrangement rotated 90 degrees about the middle disc.
    positions = np.array([[0.0, 0.0], [1.0, 0.0], [2.0, 0.0]])
    goals = np.array([[1.0, -1.0], [1.0, 0.0], [1.0, 1.0]])
    candidate = goals - positions
    first = np.array([0, 1, 0], dtype=np.int64)
    second = np.array([1, 2, 2], dtype=np.int64)
    normals = np.array([[-1.0, 0.0], [-1.0, 0.0], [-1.0, 0.0]])
    assert np.linalg.norm(goals[first] - goals[second], axis=1).min() >= 1.0
    # x0 <= x1 <= x2 projects (1, 0, -1) uniquely to zero; y is unconstrained
    # and retains (-1, 0, 1). The outer pair has one unit of spare distance.
    # Treating all three initially violated faces as equalities is inconsistent;
    # the singular dual system must release the outer pair's redundant row.
    expected = np.array([[0.0, -1.0], [0.0, 0.0], [0.0, 1.0]])
    work = np.zeros(4, dtype=np.int64)
    binding = np.zeros(3, dtype=np.bool_)
    checks = _project_anchor_gradient(
        first, second, normals, np.array([0.0, 0.0, -1.0]), candidate, work, binding
    )
    np.testing.assert_allclose(candidate, expected, atol=1e-10)
    assert binding.tolist() == [True, True, False]
    assert 0 < checks <= 64 and 0 < work[2] <= 512
    # Certify the entire relative trajectory independently of the solver's planes.
    for edge in range(3):
        offset = positions[first[edge]] - positions[second[edge]]
        relative = candidate[first[edge]] - candidate[second[edge]]
        squared = float(relative @ relative)
        fraction = min(1.0, max(0.0, -float(offset @ relative) / squared)) if squared else 0.0
        assert np.linalg.norm(offset + fraction * relative) >= 1.0 - 1e-10


def test_sparse_anchor_return_respects_an_external_seed_and_another_return() -> None:
    # Two isolated returns in a larger world. The first must leave room for
    # an incoming neighbor which is outside the set being solved.
    n = 256
    ids = np.arange(n, dtype=np.int64)
    positions = np.column_stack((3.0 + ids % 16 * 3, 3.0 + ids // 16 * 3))
    positions[2] = positions[1] + (0.9, 0.0)
    goals = positions.copy()
    goals[[1, 220], 0] += 1.0
    seed = np.zeros_like(positions)
    seed[2, 0] = -0.12
    modes = np.zeros(n, dtype=np.int64)
    modes[[1, 220]] = 2
    radii, speeds = np.full(n, 0.35), np.full(n, 0.4)
    obstacles = np.zeros((54, 54), dtype=np.bool_)
    rows = ContactNeighborWorkspace().prepare(positions, radii, speeds, obstacles)
    assert rows is not None
    grid = rows.spatial
    _return_anchors(
        positions,
        goals,
        radii,
        speeds,
        grid.identity_directions,
        obstacles,
        ids,
        modes,
        grid.heads,
        grid.links,
        grid.columns,
        grid.rows,
        grid.bucket_size,
        np.empty(n, dtype=np.int64),
        np.empty((100, 3)),
        seed,
        np.zeros(4, dtype=np.int64),
    )
    expected = np.zeros_like(seed)
    expected[[1, 2, 220], 0] = [0.08, -0.12, 0.2]
    np.testing.assert_allclose(seed, expected, atol=1e-12)


def test_anchor_gradient_shares_speed_cap_with_nonzero_certified_seed() -> None:
    # Both layouts are legal touching formations. A corner return needs a small
    # radial compensation, while an existing common side displacement has already
    # consumed most of each passive body's speed circle.
    positions = np.array([[49.4, 50.0], [50.0, 50.0], [50.6, 50.0]])
    goals = np.array([[49.4, 50.6], [49.4, 50.0], [50.0, 50.0]])
    radii, speeds = np.full(3, 0.3), np.full(3, 0.35)
    seed = np.array([[-0.17, 0.0], [-0.17, 0.0], [-0.17, 0.0]])
    bucket_size = float(speeds.max() * 2 + radii.max() * 2)
    columns = rows = ceil(96 / bucket_size)
    heads = np.full(columns * rows, -1, dtype=np.int64)
    links = np.full(3, -1, dtype=np.int64)
    for key, (x, y) in enumerate(positions):
        bucket = floor(y / bucket_size) * columns + floor(x / bucket_size)
        links[key], heads[bucket] = heads[bucket], key
    work = np.zeros(4, dtype=np.int64)
    checks = _return_anchors(
        positions,
        goals,
        radii,
        speeds,
        np.array([[1.0, 0.0], [0.0, 1.0], [-1.0, 0.0]]),
        np.zeros((96, 96), dtype=np.bool_),
        np.zeros(3, dtype=np.int64),
        np.array([2, 0, 0], dtype=np.int64),
        heads,
        links,
        columns,
        rows,
        bucket_size,
        np.empty(3, dtype=np.int64),
        np.empty((100, 3)),
        seed,
        work,
    )
    assert checks > 0 and work[0] > 0 and work[2] > 0
    assert seed[0, 1] > 0.01  # The certified blend still advances the corner return.
    assert np.linalg.norm(seed, axis=1).max() <= 0.175 + 1e-10
    # Independent swept-distance checks cover the whole joint trajectory, rather
    # than merely accepting the solver's final positions or its normal planes.
    for first in range(3):
        for second in range(first):
            offset = positions[first] - positions[second]
            relative = seed[first] - seed[second]
            squared = float(relative @ relative)
            fraction = min(1.0, max(0.0, -float(offset @ relative) / squared)) if squared else 0.0
            assert np.linalg.norm(offset + fraction * relative) >= 0.6 - 1e-10


def test_closed_microgap_dependencies_preserve_safe_joint_anchor_rotation() -> None:
    # Three radius-.3 bodies form a legal equilateral triangle with .00001 spare
    # distance on every edge. Adding a 90-degree tangent offset expands every
    # destination edge by sqrt(2), so these original anchors are also compatible.
    # The common straight motion rotates and expands the triangle safely. Each
    # body individually approaches one neighbor while that neighbor moves away;
    # allocating each gap as if the departing neighbor stayed still pins all three.
    side = 0.60001
    positions = np.array(
        [[5.0, 5.0], [5.0 + side, 5.0], [5.0 + side * 0.5, 5.0 + side * sqrt(3) * 0.5]]
    )
    offsets = positions - positions.mean(axis=0)
    goals = positions + np.column_stack((-offsets[:, 1], offsets[:, 0]))
    radii, speeds = np.full(3, 0.3), np.full(3, 0.4)
    for first in range(3):
        for second in range(first):
            assert np.linalg.norm(positions[first] - positions[second]) >= 0.6
            assert np.linalg.norm(goals[first] - goals[second]) >= 0.6
    bucket_size = float(speeds.max() * 2 + radii.max() * 2)
    columns = rows = ceil(96 / bucket_size)
    heads = np.full(columns * rows, -1, dtype=np.int64)
    links = np.full(3, -1, dtype=np.int64)
    for key, (x, y) in enumerate(positions):
        bucket = floor(y / bucket_size) * columns + floor(x / bucket_size)
        links[key], heads[bucket] = heads[bucket], key
    seed = np.zeros_like(positions)
    work = np.zeros(4, dtype=np.int64)
    checks = _return_anchors(
        positions,
        goals,
        radii,
        speeds,
        np.array([[1.0, 0.0], [0.0, 1.0], [-1.0, 0.0]]),
        np.zeros((96, 96), dtype=np.bool_),
        np.zeros(3, dtype=np.int64),
        np.array([2, 0, 0], dtype=np.int64),
        heads,
        links,
        columns,
        rows,
        bucket_size,
        np.empty(3, dtype=np.int64),
        np.empty((100, 3)),
        seed,
        work,
    )
    assert np.all(np.isfinite(seed))
    steps = np.linalg.norm(seed, axis=1)
    assert np.all(steps >= 0.19)
    assert np.all(steps <= speeds * 0.5 + 1e-10)
    assert np.all(
        np.linalg.norm(goals - positions, axis=1) - np.linalg.norm(goals - positions - seed, axis=1)
        >= 0.19
    )
    assert 0 < checks <= 128 and 0 < work[2] <= 1_024
    # Certify every pair's whole relative segment independently of active sets,
    # contact grouping, internal normals or the solver's final endpoint alone.
    for first in range(3):
        for second in range(first):
            offset = positions[first] - positions[second]
            relative = seed[first] - seed[second]
            squared = float(relative @ relative)
            fraction = min(1.0, max(0.0, -float(offset @ relative) / squared)) if squared else 0.0
            assert np.linalg.norm(offset + fraction * relative) >= 0.6 - 1e-10
