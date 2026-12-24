"""Collision solver algorithms; numeric inputs contain no world mutation."""

from functools import cache
from math import ceil, floor, hypot
from typing import NamedTuple

import numpy as np

import airts._native as _native
from airts.navigation.collision._compile import compile_collision
from airts.navigation.collision.geometry import _pair_normal, _solve_step, _static_planes
from airts.navigation.collision.neighbor_cache import (
    ContactIndex,
    ContactNeighborRows,
    uncached_contacts,
)
from airts.navigation.collision.neighbors import (
    _BACKWARD,
    _FORWARD,
    _neighbors,
    _opposing_traffic,
)
from airts.navigation.collision.release import _release_contacts
from airts.navigation.collision.returning import (
    _probe_opening_return,
    _recovery_regions,
    _return_anchors,
)
from airts.world._numeric import (
    DENSE_QUERY_MIN_ROWS,
    BoolArray,
    FloatArray,
    IntArray,
    run_dense_chunks,
)


class ContactScratch:
    """Private work arrays for one solve. No returned trajectory aliases these buffers."""

    def __init__(self) -> None:
        self.screened = np.empty((0, 7), dtype=np.int64)
        self.flags = np.empty((3, 0), dtype=np.bool_)
        self.indices = np.empty((2, 0), dtype=np.int64)
        self.distances = np.empty((2, 0), dtype=np.float64)
        self.planes = np.empty((0, 3), dtype=np.float64)

    def ensure(self, count: int, extra_planes: int) -> None:
        capacity = self.flags.shape[1]
        if count > capacity:
            capacity = max(count, capacity * 2)
            self.screened = np.empty((capacity, 7), dtype=np.int64)
            self.flags = np.empty((3, capacity), dtype=np.bool_)
            self.indices = np.empty((2, capacity), dtype=np.int64)
            self.distances = np.empty((2, capacity), dtype=np.float64)
        if count + extra_planes > len(self.planes):
            self.planes = np.empty((capacity + extra_planes, 3), dtype=np.float64)


def advance_positions(
    positions: FloatArray,
    targets: FloatArray,
    goals: FloatArray,
    radii: FloatArray,
    speeds: FloatArray,
    masses: FloatArray,
    order: IntArray,
    active: BoolArray,
    stationary: BoolArray,
    obstacles: BoolArray,
    direction_axis: int,
    work: IntArray | None = None,
    stalled: BoolArray | None = None,
    recovering: BoolArray | None = None,
    recovery_ticks: IntArray | None = None,
    recovery_released: BoolArray | None = None,
    recovery_targets: FloatArray | None = None,
    recovery_tolerances: FloatArray | None = None,
    recovery_status: IntArray | None = None,
    contact_cohorts: IntArray | None = None,
    neighbor_rows: ContactNeighborRows | None = None,
    workspace: ContactScratch | None = None,
) -> tuple[FloatArray, BoolArray, int]:
    """Bounded contact prediction followed by continuous, serial certification.

    All discs can yield. Original-position buckets cover the full speed envelope, so
    corrections cannot invalidate the candidate set. Certification uses a common
    original normal for both displacements; its half-plane contains the entire
    relative trajectory. Infeasible prediction never licenses penetration.
    """
    n = len(positions)
    pressure = np.zeros(n, dtype=np.bool_)
    if not n:
        return positions.copy(), pressure, 0
    metrics = np.zeros(4, dtype=np.int64) if work is None else work
    rows = neighbor_rows or uncached_contacts(positions, radii, speeds, obstacles)
    spatial = rows.spatial
    if workspace is None:
        workspace = ContactScratch()
    extra = (ceil((spatial.maximum_step + spatial.maximum_radius) * 2) + 2) ** 2 + 4
    workspace.ensure(n, extra)
    scratch, parents = workspace.indices[:, :n]
    planes = workspace.planes[: n + extra]
    intent = _prepare(
        positions,
        targets,
        goals,
        radii,
        speeds,
        active,
        stationary,
        obstacles,
        direction_axis,
        metrics,
        stalled,
        recovering,
        recovery_ticks,
        recovery_released,
        recovery_targets,
        recovery_tolerances,
        recovery_status,
        contact_cohorts,
        spatial,
        scratch,
        planes,
    )
    yielded, relaying, coincident = workspace.flags[:, :n]
    depths, minimum_distances = workspace.distances[:, :n]
    screened = workspace.screened[:n] if neighbor_rows is not None else None
    inputs = (
        positions,
        radii,
        order,
        rows,
        intent.walls,
        intent.speeds,
        intent.active,
        intent.preferred,
        intent.driven,
        pressure,
        yielded,
        metrics,
        masses,
        active,
        intent.stationary,
        intent.headings,
        intent.goal_distances,
        relaying,
        parents,
        depths,
        minimum_distances,
        coincident,
        intent.demands,
        screened,
    )
    if screened is not None:
        fringe_step = float(intent.speeds.max())
        moving = bool(intent.active.any() or intent.preferred.any())

        def screen(_: int, start: int, stop: int) -> None:
            _native.screen_contacts(inputs, start, stop, moving, fringe_step, speeds)

        if n < DENSE_QUERY_MIN_ROWS:
            screen(0, 0, n)
        else:
            run_dense_chunks(n, screen)
    checks = intent.checks + _native.predict(*inputs)
    seed, recovery_checks = _recover(
        intent,
        positions,
        goals,
        radii,
        obstacles,
        rows,
        scratch,
        planes,
        metrics,
        stalled,
        recovering,
        recovery_released,
        recovery_status,
        contact_cohorts,
        active,
        pressure,
        relaying,
        parents,
        depths,
        minimum_distances,
        coincident,
        workspace.screened[:n],
    )
    # A promoted leader uses half speed. Restoring full speed and passive
    # status together leaves the same displacement cap for certification.
    result = positions + seed
    checks += recovery_checks + _native.certify(
        positions,
        radii,
        order,
        rows,
        intent.walls,
        intent.speeds,
        intent.active,
        intent.preferred,
        intent.driven,
        pressure,
        yielded,
        metrics,
        seed,
        result,
        screened,
    )
    return result, pressure, checks


class _Intent(NamedTuple):
    targets: FloatArray
    active: BoolArray
    stationary: BoolArray
    speeds: FloatArray
    preferred: FloatArray
    driven: BoolArray
    headings: FloatArray
    goal_distances: FloatArray
    demands: BoolArray
    regions: IntArray
    recovery_modes: IntArray
    recovery_leaders: IntArray
    geometric_leaders: BoolArray
    joint_probe: BoolArray
    walls: tuple[IntArray, FloatArray]
    checks: int


@compile_collision
def _wall_rows(
    positions: FloatArray,
    radii: FloatArray,
    speeds: FloatArray,
    obstacles: BoolArray,
    scratch: FloatArray,
) -> tuple[IntArray, FloatArray]:
    """Pack speed-limited planes once for intent, both prediction sweeps and certification."""
    offsets = np.zeros(len(positions) + 1, dtype=np.int64)
    walls = np.empty((len(positions), 3), dtype=np.float64)
    used = 0
    for key in range(len(positions)):
        count = _static_planes(
            positions[key, 0],
            positions[key, 1],
            radii[key],
            speeds[key],
            obstacles,
            scratch,
            speed_limited=True,
        )
        if count:
            if used + count > len(walls):
                grown = np.empty((max(used + count, len(walls) * 2), 3), dtype=np.float64)
                grown[:used] = walls[:used]
                walls = grown
            walls[used : used + count] = scratch[:count]
            used += count
        offsets[key + 1] = used
    return offsets, walls[:used]


@compile_collision
def _prepare(
    positions: FloatArray,
    targets: FloatArray,
    goals: FloatArray,
    radii: FloatArray,
    speeds: FloatArray,
    active: BoolArray,
    stationary: BoolArray,
    obstacles: BoolArray,
    direction_axis: int,
    metrics: IntArray,
    stalled: BoolArray | None,
    recovering: BoolArray | None,
    recovery_ticks: IntArray | None,
    recovery_released: BoolArray | None,
    recovery_targets: FloatArray | None,
    recovery_tolerances: FloatArray | None,
    recovery_status: IntArray | None,
    contact_cohorts: IntArray | None,
    spatial: ContactIndex,
    scratch: IntArray,
    planes: FloatArray,
) -> _Intent:
    maximum_step, maximum_radius = spatial.maximum_step, spatial.maximum_radius
    bucket_size, columns, rows = spatial.bucket_size, spatial.columns, spatial.rows
    heads, links = spatial.heads, spatial.links
    identity_directions = spatial.identity_directions
    has_anchor_requests = (
        recovering is not None
        and recovery_ticks is not None
        and (bool(recovering.any()) or bool(np.any(recovery_ticks >= 0)))
    )
    needs_goal_index = has_anchor_requests
    bucket_directions = np.zeros(columns * rows, dtype=np.int64)
    directions = np.zeros(len(positions), dtype=np.int64)
    goal_distances = np.empty(len(positions), dtype=np.float64)
    headings = np.zeros_like(positions)
    preferred = np.zeros_like(positions)
    driven = active.copy()
    all_directions = 0
    for key in range(len(positions)):
        x, y = positions[key]
        bx, by = spatial.body_cells[key]
        bucket = by * columns + bx
        if stationary[key] and (targets[key, 0] != x or targets[key, 1] != y):
            needs_goal_index = True
        gx, gy = goals[key, 0] - x, goals[key, 1] - y
        if gx == 0 and gy == 0:
            goal_distances[key] = 0
            continue
        goal_distances[key] = hypot(gx, gy)
        length = max(goal_distances[key], 1e-9)
        headings[key, 0], headings[key, 1] = gx / length, gy / length
        if active[key] and length > 3.0:
            direction = _FORWARD if headings[key, direction_axis] >= 0 else _BACKWARD
            directions[key] = direction
            bucket_directions[bucket] |= direction
            all_directions |= direction
    # Goal buckets are only queried by a stationary body with a return intent.
    goal_heads = np.full(columns * rows if needs_goal_index else 0, -1, dtype=np.int64)
    goal_links = np.full(len(positions) if needs_goal_index else 0, -1, dtype=np.int64)
    if needs_goal_index:
        for key in range(len(positions)):
            goal_bucket = min(rows - 1, max(0, floor(goals[key, 1] / bucket_size))) * columns + min(
                columns - 1, max(0, floor(goals[key, 0] / bucket_size))
            )
            goal_links[key], goal_heads[goal_bucket] = goal_heads[goal_bucket], key
    checks = 0
    demands = np.zeros(len(positions), dtype=np.bool_)
    if contact_cohorts is not None and stalled is not None and bool(contact_cohorts.any()):
        demands[:] = stalled & (contact_cohorts != 0) & active
    regions = np.arange(len(positions), dtype=np.int64)
    recovery_modes = np.zeros(len(positions), dtype=np.int64)
    recovery_leaders = np.full(len(positions), -1, dtype=np.int64)
    geometric_leaders = np.zeros(len(positions), dtype=np.bool_)
    joint_probe = np.zeros(len(positions), dtype=np.bool_)
    if (
        recovering is not None
        and recovery_ticks is not None
        and recovery_released is not None
        and recovery_targets is not None
        and recovery_tolerances is not None
        and recovery_status is not None
        and has_anchor_requests
    ):
        regions, recovery_modes, recovery_leaders, joint_probe, recovery_checks = _recovery_regions(
            positions,
            goals,
            recovery_targets,
            radii,
            speeds,
            active,
            stationary,
            recovering,
            recovery_ticks,
            recovery_released,
            recovery_tolerances,
            recovery_status,
            identity_directions,
            heads,
            links,
            goal_heads,
            goal_links,
            columns,
            rows,
            bucket_size,
            scratch,
            metrics,
        )
        checks += recovery_checks
        targets, active, stationary, speeds = (
            targets.copy(),
            active.copy(),
            stationary.copy(),
            speeds.copy(),
        )
        for key in range(len(positions)):
            mode = recovery_modes[regions[key]]
            if mode == 1:
                if key == recovery_leaders[regions[key]]:
                    targets[key] = recovery_targets[key]
                    speeds[key] *= 0.5
                    active[key], stationary[key] = True, False
                    geometric_leaders[key] = True
                    # Only a registered anchor return may request a joint opening.
                    demands[key] = (
                        stalled is not None
                        and stalled[key]
                        and hypot(
                            targets[key, 0] - positions[key, 0], targets[key, 1] - positions[key, 1]
                        )
                        > 1e-9
                    )
            elif mode == 2:
                targets[key] = goals[key]
        driven = active.copy()
    walls = _wall_rows(positions, radii, speeds, obstacles, planes)
    offsets, coefficients = walls
    # Preferences are independent. Only prediction and certification need
    # the submission order. Keep this traversal contiguous.
    for key in range(len(positions)):
        if recovery_modes[regions[key]] == 2:
            # Joint return owns this body's complete displacement. Its ordinary
            # route preference would only predict corrections discarded when
            # the certified joint seed replaces preferred below. Keep overlap
            # discovery and forecasts of real travel/opening intents intact.
            continue
        x, y = positions[key]
        dx, dy = targets[key, 0] - x, targets[key, 1] - y
        if dx == 0 and dy == 0:
            continue
        distance = hypot(dx, dy)
        if distance <= 1e-9:
            continue
        if stationary[key]:
            if recovery_modes[regions[key]] == -1:
                continue
            # Recovery may request finite local yielding only when its destination
            # has capacity. An occupied/conflicting anchor waits; it cannot evict
            # that occupant indefinitely. This is geometry, not a control claim.
            neighbors = _neighbors(
                goals[key, 0],
                goals[key, 1],
                radii[key] + maximum_radius,
                goals,
                goal_heads,
                goal_links,
                columns,
                rows,
                bucket_size,
                scratch,
            )
            metrics[0] += neighbors - 1
            clear_goal = True
            for index in range(neighbors):
                other = scratch[index]
                if other == key:
                    continue
                checks += 1
                gx = goals[key, 0] - goals[other, 0]
                gy = goals[key, 1] - goals[other, 1]
                if gx * gx + gy * gy < (radii[key] + radii[other]) ** 2 - 1e-9:
                    clear_goal = False
            driven[key] = clear_goal
            if not clear_goal:
                continue  # Preserve an incompatible anchor as a waiting intent.
        step = min(speeds[key], distance)
        if stationary[key]:
            step = min(step, speeds[key] * 0.5)
        vx, vy = dx / distance * step, dy / distance * step
        direction = directions[key]
        if (
            direction
            and all_directions == _FORWARD | _BACKWARD
            and _opposing_traffic(
                key,
                x,
                y,
                dx,
                dy,
                positions,
                headings,
                directions,
                bucket_directions,
                heads,
                links,
                columns,
                rows,
                bucket_size,
                all_directions ^ direction,
            )
        ):
            vx, vy = (vx - vy) * 0.707106781, (vx + vy) * 0.707106781
        start, stop = offsets[key], offsets[key + 1]
        mx, my, feasible = _solve_step(vx, vy, speeds[key], coefficients[start:stop], stop - start)
        if feasible and recovery_modes[regions[key]] == 1 and not geometric_leaders[key]:
            # Followers may use an already free return corridor. A return that
            # needs another body's displacement still waits for joint release;
            # serial sidesteps must not close the lane behind its opening body.
            neighbors = _neighbors(
                x,
                y,
                radii[key] + maximum_radius + speeds[key] + maximum_step,
                positions,
                heads,
                links,
                columns,
                rows,
                bucket_size,
                scratch,
            )
            metrics[0] += neighbors - 1
            independent = True
            for index in range(neighbors):
                other = scratch[index]
                if other == key:
                    continue
                checks += 1
                metrics[2] += 1
                nx, ny, length = _pair_normal(key, other, positions, identity_directions)
                if nx * mx + ny * my < min(0.0, radii[key] + radii[other] - length) - 1e-10:
                    independent = False
            if not independent:
                continue
        if feasible:
            preferred[key, 0], preferred[key, 1] = mx, my

    return _Intent(
        targets,
        active,
        stationary,
        speeds,
        preferred,
        driven,
        headings,
        goal_distances,
        demands,
        regions,
        recovery_modes,
        recovery_leaders,
        geometric_leaders,
        joint_probe,
        walls,
        checks,
    )


@compile_collision
def _recover(
    intent: _Intent,
    positions: FloatArray,
    goals: FloatArray,
    radii: FloatArray,
    obstacles: BoolArray,
    neighbors: ContactNeighborRows,
    scratch: IntArray,
    planes: FloatArray,
    metrics: IntArray,
    stalled: BoolArray | None,
    recovering: BoolArray | None,
    recovery_released: BoolArray | None,
    recovery_status: IntArray | None,
    contact_cohorts: IntArray | None,
    strong: BoolArray,
    pressure: BoolArray,
    relaying: BoolArray,
    parents: IntArray,
    depths: FloatArray,
    minimum_distances: FloatArray,
    coincident: BoolArray,
    screened: IntArray,
) -> tuple[FloatArray, int]:
    spatial = neighbors.spatial
    bucket_size, columns, rows = spatial.bucket_size, spatial.columns, spatial.rows
    heads, links = spatial.heads, spatial.links
    identity_directions = spatial.identity_directions
    active, stationary, speeds = intent.active, intent.stationary, intent.speeds
    preferred, targets, demands = intent.preferred, intent.targets, intent.demands
    regions, recovery_modes = intent.regions, intent.recovery_modes
    recovery_leaders, geometric_leaders = intent.recovery_leaders, intent.geometric_leaders
    joint_probe = intent.joint_probe
    # Start certificates from one feasible all-body trajectory, rather than
    # imposing zero motion on the unprocessed interior of an overlap component.
    seed, seed_checks = _release_contacts(
        positions,
        radii,
        speeds,
        active,
        identity_directions,
        obstacles,
        parents,
        depths,
        demands,
        minimum_distances,
        coincident,
        heads,
        links,
        columns,
        rows,
        bucket_size,
        scratch,
        planes,
        metrics,
        geometric_leaders,
        targets,
        strong,
        pressure,
        relaying,
        contact_cohorts,
        neighbors,
        screened,
    )
    checks = seed_checks
    checks += _return_anchors(
        positions,
        goals,
        radii,
        speeds,
        identity_directions,
        obstacles,
        regions,
        recovery_modes,
        heads,
        links,
        columns,
        rows,
        bucket_size,
        scratch,
        planes,
        seed,
        metrics,
        recovering,
        stalled,
    )
    probe_checks, probe_accepted = _probe_opening_return(
        positions,
        goals,
        radii,
        speeds,
        identity_directions,
        obstacles,
        regions,
        recovery_leaders,
        joint_probe,
        heads,
        links,
        columns,
        rows,
        bucket_size,
        scratch,
        planes,
        seed,
        metrics,
    )
    checks += probe_checks
    if probe_accepted:
        for root in range(len(positions)):
            if joint_probe[root]:
                recovery_modes[root] = 2
                leader = recovery_leaders[root]
                if geometric_leaders[leader]:
                    # The certified trial owns this weak body's complete step.
                    # Undo opening-only promotion without touching business intent.
                    speeds[leader] *= 2.0
                    active[leader], stationary[leader] = False, True
    for key in range(len(positions)):
        if recovery_modes[regions[key]] == 2 or recovery_modes[regions[key]] == 3:
            preferred[key] = seed[key]
            if (
                recovery_modes[regions[key]] == 3
                and recovery_status is not None
                and recovering is not None
            ):
                # A fulfilled request must not regain its original queue age
                # every time joint return encounters a new geometric minimum.
                # If it has since yielded again, movement requeues its unchanged
                # goal as a new request; never-fulfilled requests keep their age.
                fulfilled = recovery_released is not None and recovery_released[key]
                recovery_status[key] = 2 if recovering[key] and not fulfilled else 1
    return seed, checks


@cache
def warm_collision_kernel() -> None:
    """Compile before a simulation becomes interactive, including empty worlds."""
    point = np.full((1, 2), 0.5)
    floats = np.zeros(1)
    flags = np.zeros(1, dtype=np.bool_)
    integers = np.zeros(1, dtype=np.int64)
    advance_positions(
        point,
        point,
        point,
        np.full(1, 0.25),
        floats,
        np.ones(1),
        integers,
        flags,
        ~flags,
        np.zeros((1, 1), dtype=np.bool_),
        0,
        np.zeros(4, dtype=np.int64),
        flags,
        recovering=flags,
        recovery_ticks=np.full(1, -1, dtype=np.int64),
        recovery_released=flags,
        recovery_targets=point,
        recovery_tolerances=floats,
        recovery_status=integers.copy(),
        contact_cohorts=integers,
    )
