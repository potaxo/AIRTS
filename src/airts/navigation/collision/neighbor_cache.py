"""Original-position buckets and bounded per-tick contact geometry."""

from math import ceil, cos, floor, sin, sqrt
from typing import NamedTuple

import numpy as np

from airts.navigation.collision._compile import compile_collision, inline_collision
from airts.navigation.collision.geometry import _pair_normal
from airts.navigation.collision.neighbors import _neighbors
from airts.world._numeric import (
    DENSE_QUERY_MIN_ROWS,
    NUMERIC_QUERY_CHUNKS,
    BoolArray,
    FloatArray,
    IntArray,
    run_numeric_chunks,
)

_CACHED_NEIGHBORS_PER_BODY = 32


class ContactIndex(NamedTuple):
    maximum_step: float
    maximum_radius: float
    bucket_size: float
    columns: int
    rows: int
    heads: IntArray
    links: IntArray
    body_cells: IntArray
    identity_directions: FloatArray


class ContactNeighborRows(NamedTuple):
    spatial: ContactIndex
    ranges: FloatArray
    counts: IntArray
    ids: IntArray
    geometry: FloatArray


_EMPTY_INT = np.empty(0, dtype=np.int64)
_EMPTY_FLOAT = np.empty(0, dtype=np.float64)
EMPTY_CONTACT_NEIGHBORS = ContactNeighborRows(
    ContactIndex(
        0.0,
        0.0,
        1.0,
        0,
        0,
        _EMPTY_INT,
        _EMPTY_INT,
        np.empty((0, 2), dtype=np.int64),
        np.empty((0, 2), dtype=np.float64),
    ),
    _EMPTY_FLOAT,
    _EMPTY_INT,
    np.empty((0, 0), dtype=np.int64),
    np.empty((0, 0, 4), dtype=np.float64),
)


@compile_collision
def contact_grid_parameters(
    radii: FloatArray, speeds: FloatArray, obstacles: BoolArray
) -> tuple[float, float, float, int, int]:
    height, width = obstacles.shape
    maximum_step, maximum_radius = float(speeds.max()), float(radii.max())
    bucket_size = maximum_step * 2 + maximum_radius * 2
    return (
        maximum_step,
        maximum_radius,
        bucket_size,
        ceil(width / bucket_size),
        ceil(height / bucket_size),
    )


@inline_collision
def contact_cell(
    x: float, y: float, columns: int, rows: int, bucket_size: float
) -> tuple[int, int]:
    return (
        min(columns - 1, max(0, floor(x / bucket_size))),
        min(rows - 1, max(0, floor(y / bucket_size))),
    )


@inline_collision
def identity_direction(key: int) -> tuple[float, float]:
    scale, angle = sqrt(key + 1.0), key * 2.399963229728653
    return scale * cos(angle), scale * sin(angle)


@compile_collision
def index_contacts(
    positions: FloatArray, radii: FloatArray, speeds: FloatArray, obstacles: BoolArray
) -> ContactIndex:
    maximum_step, maximum_radius, bucket_size, columns, rows = contact_grid_parameters(
        radii, speeds, obstacles
    )
    heads = np.full(columns * rows, -1, dtype=np.int64)
    links = np.full(len(positions), -1, dtype=np.int64)
    body_cells = np.empty((len(positions), 2), dtype=np.int64)
    identity_directions = np.empty_like(positions)
    for key in range(len(positions)):
        identity_directions[key, 0], identity_directions[key, 1] = identity_direction(key)
        x, y = positions[key]
        bx, by = contact_cell(x, y, columns, rows, bucket_size)
        body_cells[key, 0], body_cells[key, 1] = bx, by
        bucket = by * columns + bx
        links[key], heads[bucket] = heads[bucket], key
    return ContactIndex(
        maximum_step,
        maximum_radius,
        bucket_size,
        columns,
        rows,
        heads,
        links,
        body_cells,
        identity_directions,
    )


@compile_collision
def _fill_rows(
    start: int,
    stop: int,
    positions: FloatArray,
    radii: FloatArray,
    speeds: FloatArray,
    cache: ContactNeighborRows,
    scratch: IntArray,
) -> None:
    spatial = cache.spatial
    for key in range(start, stop):
        x, y = positions[key]
        base = radii[key] + spatial.maximum_radius
        speed, maximum_step = speeds[key], spatial.maximum_step
        # Prediction and certification associate the speed terms differently.
        radius = max(base + speed + maximum_step, base + (speed + maximum_step))
        count = _neighbors(
            x,
            y,
            radius,
            positions,
            spatial.heads,
            spatial.links,
            spatial.columns,
            spatial.rows,
            spatial.bucket_size,
            scratch,
            cache.ids.shape[1],
        )
        cache.ranges[key] = radius
        cache.counts[key] = count
        # A negative count leaves the row for the original, unbounded query.
        for index in range(count):
            other = scratch[index]
            cache.ids[key, index] = other
            dx, dy = x - positions[other, 0], y - positions[other, 1]
            squared = dx * dx + dy * dy
            cache.geometry[key, index, 0] = squared
            if other != key:
                if squared > 1e-18:
                    length = sqrt(squared)
                    nx, ny = dx / length, dy / length
                else:
                    nx, ny, length = _pair_normal(
                        key, other, positions, spatial.identity_directions
                    )
                cache.geometry[key, index, 1] = nx
                cache.geometry[key, index, 2] = ny
                cache.geometry[key, index, 3] = length


class ContactNeighborWorkspace:
    """Per-simulation scratch reused across ticks, with a fixed neighbor budget per row."""

    def __init__(self) -> None:
        self.capacity = 0

    def prepare(
        self, positions: FloatArray, radii: FloatArray, speeds: FloatArray, obstacles: BoolArray
    ) -> ContactNeighborRows | None:
        count = len(positions)
        if count < DENSE_QUERY_MIN_ROWS:
            return None
        if count > self.capacity:
            block = DENSE_QUERY_MIN_ROWS
            self.capacity = ((count + block - 1) // block) * block
            self.ranges = np.empty(self.capacity, dtype=np.float64)
            self.counts = np.empty(self.capacity, dtype=np.int64)
            self.ids = np.empty((self.capacity, _CACHED_NEIGHBORS_PER_BODY), dtype=np.int64)
            self.geometry = np.empty(
                (self.capacity, _CACHED_NEIGHBORS_PER_BODY, 4), dtype=np.float64
            )
            self.scratch = np.empty(
                (NUMERIC_QUERY_CHUNKS, _CACHED_NEIGHBORS_PER_BODY), dtype=np.int64
            )
        spatial = index_contacts(positions, radii, speeds, obstacles)
        cache = ContactNeighborRows(
            spatial, self.ranges[:count], self.counts[:count], self.ids, self.geometry
        )

        def fill(part: int, start: int, stop: int) -> None:
            _fill_rows(start, stop, positions, radii, speeds, cache, self.scratch[part])

        run_numeric_chunks(count, fill)
        return cache


@inline_collision
def cached_neighbor_count(cache: ContactNeighborRows, key: int, radius: float) -> int:
    return int(cache.counts[key]) if radius <= cache.ranges[key] else -1


@inline_collision
def inside_cached_query(
    cache: ContactNeighborRows,
    key: int,
    slot: int,
    other: int,
    squared_radius: float,
    bounds: tuple[int, int, int, int],
) -> bool:
    left, right, top, bottom = bounds
    # Keep the original bucket gate too, including coordinates at floating-point boundaries.
    bx = cache.spatial.body_cells[other, 0]
    by = cache.spatial.body_cells[other, 1]
    return bool(
        (cache.geometry[key, slot, 0] <= squared_radius)
        & (left <= bx)
        & (bx <= right)
        & (top <= by)
        & (by <= bottom)
    )


def warm_contact_preparation() -> None:
    """Warm the buffer builder without dispatching workers during setup."""
    points = np.zeros((1, 2), dtype=np.float64)
    radii = np.full(1, 0.3, dtype=np.float64)
    speeds = np.zeros(1, dtype=np.float64)
    spatial = index_contacts(points, radii, speeds, np.zeros((1, 1), dtype=np.bool_))
    empty = EMPTY_CONTACT_NEIGHBORS
    snapshot = ContactNeighborRows(spatial, empty.ranges, empty.counts, empty.ids, empty.geometry)
    _fill_rows(0, 0, points, radii, speeds, snapshot, _EMPTY_INT)
