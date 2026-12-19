"""Geometric certificates for coherent recovery trajectories."""

from math import ceil, floor, sqrt

import numpy as np
import pytest

from airts.navigation.collision.neighbor_cache import (
    ContactNeighborRows,
    ContactNeighborWorkspace,
)
from airts.navigation.collision.returning import _project_anchor_gradient, _return_anchors
from airts.navigation.collision.solver import advance_positions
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
    points = np.full((n + 1, 2), 8.0)
    points[:4] = [(0, 0), (0, 0), (1, 0), (np.nextafter(1.0, 2.0), 0)]
    obstacles = np.zeros((10, 10), dtype=np.bool_)
    workspace = ContactNeighborWorkspace()
    for size in (n, n + 1, n):
        rows = workspace.prepare(points[:size], np.full(size, 0.25), np.full(size, 0.25), obstacles)
        assert rows is not None
        assert rows.counts[0] == 3
        np.testing.assert_array_equal(rows.ids[0, :3], [0, 1, 2])
        np.testing.assert_array_equal(rows.geometry[0, 2], [1, -1, 0, 1])
        normal = rows.geometry[0, 1, 1:3]
        assert np.linalg.norm(normal) == pytest.approx(1)
        np.testing.assert_array_equal(normal, -rows.geometry[1, 0, 1:3])
        assert rows.geometry[0, 1, 3] == 0


def test_parallel_neighbor_rows_preserve_contacts_with_overfull_bodies() -> None:
    count = DENSE_QUERY_MIN_ROWS
    ids = np.arange(count, dtype=np.int64)
    positions = np.column_stack((10.0 + ids % 32 * 1.5, 10.0 + ids // 32 * 1.5))
    positions[:36] = (5.0, 5.0)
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
    assert np.all(cached.counts[:36] == -1)
    assert np.all(cached.counts[36:] > 0)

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

    for expected, actual in zip(advance(None), advance(cached), strict=True):
        np.testing.assert_array_equal(actual, expected)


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
