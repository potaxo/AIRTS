"""Original-position buckets and bounded per-tick contact geometry."""

from math import ceil, cos, floor, sin, sqrt
from typing import NamedTuple

import numpy as np

import airts._native as _native
from airts.navigation.collision._compile import compile_collision, inline_collision
from airts.world._numeric import (
    DENSE_QUERY_MIN_ROWS,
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
def _identity_directions(count: int) -> FloatArray:
    directions = np.empty((count, 2), dtype=np.float64)
    for key in range(count):
        directions[key, 0], directions[key, 1] = identity_direction(key)
    return directions


@compile_collision
def index_contacts(
    positions: FloatArray,
    radii: FloatArray,
    speeds: FloatArray,
    obstacles: BoolArray,
    identity_directions: FloatArray,
) -> ContactIndex:
    maximum_step, maximum_radius, bucket_size, columns, rows = contact_grid_parameters(
        radii, speeds, obstacles
    )
    heads = np.full(columns * rows, -1, dtype=np.int64)
    links = np.full(len(positions), -1, dtype=np.int64)
    body_cells = np.empty((len(positions), 2), dtype=np.int64)
    for key in range(len(positions)):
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
            self.directions = _identity_directions(self.capacity)
        spatial = index_contacts(positions, radii, speeds, obstacles, self.directions[:count])
        cache = ContactNeighborRows(
            spatial,
            self.ranges[:count],
            self.counts[:count],
            self.ids[:count],
            self.geometry[:count],
        )

        def fill(part: int, start: int, stop: int) -> None:
            _native.contacts(
                start,
                stop,
                positions,
                radii,
                speeds,
                spatial.maximum_step,
                spatial.maximum_radius,
                spatial.bucket_size,
                spatial.columns,
                spatial.rows,
                spatial.heads,
                spatial.links,
                spatial.identity_directions,
                cache.ranges,
                cache.counts,
                cache.ids,
                cache.geometry,
            )

        run_numeric_chunks(count, fill)
        return cache


def uncached_contacts(
    positions: FloatArray, radii: FloatArray, speeds: FloatArray, obstacles: BoolArray
) -> ContactNeighborRows:
    spatial = index_contacts(
        positions, radii, speeds, obstacles, _identity_directions(len(positions))
    )
    return EMPTY_CONTACT_NEIGHBORS._replace(spatial=spatial)
