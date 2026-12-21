"""Typed entry points for CPU kernels shared by domain owners."""

from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor, wait
from functools import wraps
from os import process_cpu_count
from typing import Any, cast

import numpy as np
from numba import njit  # type: ignore[import-untyped]
from numpy.typing import NDArray

import airts._native as _native
from airts.contracts.spatial import Point

FloatArray = NDArray[np.float64]
IntArray = NDArray[np.int64]
BoolArray = NDArray[np.bool_]
WordArray = NDArray[np.uint64]


def point_coordinates(points: Sequence[Point], out: FloatArray | None = None) -> FloatArray:
    """Pack point columns without allocating a Python coordinate tuple per body."""
    if out is None:
        out = np.empty((len(points), 2), dtype=np.float64)
    _native.point_coordinates(points, out)
    return out


# Large independent batches share workers with contact detection. A* has
# per-lane scratch grids, so it keeps the smaller fixed query budget.
DENSE_QUERY_MIN_ROWS = 1_024
NUMERIC_QUERY_CHUNKS = 4
_DENSE_LANES = min(12, process_cpu_count() or NUMERIC_QUERY_CHUNKS)
_query_workers = ThreadPoolExecutor(
    max_workers=max(NUMERIC_QUERY_CHUNKS, _DENSE_LANES) - 1,
    thread_name_prefix="airts-query",
    initializer=_native.bind_worker,
)


def run_dense_chunks[T](
    count: int, run: Callable[[int, int, int], T], *, threshold: int = 8192
) -> tuple[T, ...]:
    lanes = _DENSE_LANES if count >= threshold else NUMERIC_QUERY_CHUNKS
    return run_numeric_chunks(count, run, chunks=lanes)


def run_numeric_chunks[T](
    count: int, run: Callable[[int, int, int], T], *, chunks: int = NUMERIC_QUERY_CHUNKS
) -> tuple[T, ...]:
    """Run disjoint contiguous rows as (chunk, start, stop) and join all readers."""
    edges = [count * part // chunks for part in range(chunks + 1)]
    futures = []
    last = chunks - 1
    try:
        for part in range(last):
            futures.append(_query_workers.submit(run, part, edges[part], edges[part + 1]))
        tail = run(last, edges[last], edges[last + 1])
        return (*(future.result() for future in futures), tail)
    finally:
        wait(futures)


def compile_numeric[F: Callable[..., Any]](
    function: F, *, dependency_fingerprint: str | None = None
) -> F:
    """Keep normal arithmetic and one execution order; propagate compilation errors."""
    dispatcher = njit(cache=True, fastmath=False, nogil=True)(function)
    if dependency_fingerprint is not None:
        # Numba's file stamp does not track inlined kernels in other modules.
        # Extend the index stamp of this dispatcher, retaining the locator's
        # native/user/frozen cache placement and unchanged on-disk cache reuse.
        # This small adapter targets the declared Numba 0.63.x dependency;
        # cross-process dependency invalidation is covered by a regression test.
        cache_file = dispatcher._cache._cache_file
        cache_file._source_stamp = (cache_file._source_stamp, dependency_fingerprint)
    return cast(F, dispatcher)


def compile_parallel_numeric[F: Callable[..., Any]](function: F) -> F:
    """Partition independent query rows over GIL-free native calls.

    The first argument is an immutable query array; each call returns its own
    row array. Join every reader before returning, including when a call fails.
    """
    dispatcher = njit(cache=True, fastmath=False, nogil=True)(function)

    @wraps(function)
    def bounded(queries: FloatArray, *args: Any, **kwargs: Any) -> Any:
        if len(queries) < DENSE_QUERY_MIN_ROWS:
            return dispatcher(queries, *args, **kwargs)

        def run(_: int, start: int, stop: int) -> Any:
            return dispatcher(queries[start:stop], *args, **kwargs)

        # A spatial query can walk many cells. Use the wider pool sooner
        # than for fixed-neighborhood contact screening.
        return np.concatenate(run_dense_chunks(len(queries), run, threshold=3072))

    return cast(F, bounded)
