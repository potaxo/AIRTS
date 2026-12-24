# Engineering

[Design](../design.md) defines player guarantees. [AGENTS](../../AGENTS.md#validation) defines
the validation levels. [Setup](../../README.md#requirements-and-setup) covers native builds.

## Ownership

Keep runtime imports acyclic. Presentation and adapters depend on the public facade, which
orchestrates systems. Systems use navigation, contracts and world. Navigation can read world.
Contracts and world cannot import navigation or higher layers. Systems may refer to Simulation
under TYPE_CHECKING. Import public operations from their owners. Keep Pygame and ModernGL outside
the headless core. The package re-exports Simulation and load_example_map directly.

| Owner | Responsibility |
| --- | --- |
| contracts | Commands, spatial inputs, automation records and events with stable data tags |
| world | Maps, entities, occupancy, visibility, opponent memory and validated profiles |
| navigation | Routes, spatial queries, clearance, contact and recovery geometry |
| systems | Command validation and precedence, task ownership, gameplay and state changes |
| adapters | [Persistence and replay](../milestones/persistence.md) |
| presentation | Input, camera, UI, [appearance](appearance.md), rendering and frame metrics |

Keep a single owner for each state change. Movement submits positions and occupancy together.
Production owns payment and progress. Automation owns claims, lifecycle and assignment cleanup.
Shared command dispatch validates new orders and queued work. Profiles define capabilities,
footprints, combat, costs and production relationships. Use explicit catalog and producer
bindings. Construction and its controls use the same buildable kinds.

## Change policy

Choose the simplest implementation that preserves the contract. Replace private APIs, storage,
algorithms and work scheduling together with their callers. Remove stale paths and descriptions.
Document changed behavior and save/replay consequences. Keep implementation notes near the code.

The Python owners in [src/airts](../../src/airts/) call batch operations in
[src/native](../../src/native/) through [airts._native](../../src/airts/_native.pyi).
The native tick loop calls the simulation's preparation phase, moves entities in ID order,
resolves projectiles and passes survivors to repair, combat, visibility and victory checks.
Keep gameplay decisions with their owners. Movement rows and post-impact candidates are
derived for the current tick. Rebuild route geometry from map cells on demand.

The spatial contract exposes immutable native `Point` values with two inline doubles and no
Python references. CPython releases them at the last reference. Keep the same `math.hypot`
rounding for distance comparisons. Reusable movement, collision and combat buffers belong to one
simulation. Fill their active rows from live state before use and keep them out of saves.
Python and C++ share one row per entity for health, movement and weapon counters and the
optional best route distance. A zero distance differs from an unset sample. On first
observation or movement, [WorldState](../../src/native/world.cpp) moves standalone rows into
fixed pages. A removed entity keeps its row until its last reference is released. Saves
contain the values only. A movement row number is valid only for the same entity object
in the current batch. Publish certified cell crossings in submission order, validating
the destination before changing occupancy. Preserve ID order for tied movement priorities.

Each AI pass groups live entities by owner and kind in ID order. Players facing the same
set of hostile owners share one position snapshot for nearest, threat and building queries.
Use building centers and exclude incomplete weapons from threats. Refresh the snapshot on
the next decision. Compute strength, interception cost, scout share and support radius
in the same native pass over live squad members. Coverage results require the same home anchor and ordered locations of
sources, relevant construction jobs and eligible assets. Within a decision, reuse the
same production queue scan for remaining costs, finite batches and continuous orders.
Refresh production after a production order and construction reservations after a builder
override. Never carry these snapshots across decisions.
For placement, share connectivity for existing buildings and reservations. A builder
outside a proposed footprint must reach its approach ring before entering it.
Production lanes block placement but still allow travel.

[Native automation](../../src/native/automation.cpp) screens patrol turns, stalled members,
defense stations and retaliation candidates from the current tick. Accumulate the bounds of
responding stations in that scan. Python owns reactions, route admission and cursor changes.
Query live grid occupants for narrow patrols and defenses.
A local result never replaces a whole-owner index. Occupancy queries and factory exits use the
same clipped half-open cell bounds. Recheck after spawns before serving another group.

For a blocked factory, keep one overlapping body per statically open exit. A change in the
product kind, a missing blocker or a change in its kind or exact position requires a fresh
clearance check. Never reuse a successful placement. Building changes and restoration discard
these records and the static repair service areas. Check mobile occupancy and reservations
against live state when assigning a repair slot.

Direct attacks and ready FIFO attacks share command validation and override cleanup.
Commit the resulting attack intents in a batch. On target loss, the assignment owner
restores controlled units. In the native casualty scan, ordinary direct pursuers without
a queue or formation exchange the target ID for its final center. The combat pass checks
arrival and groups missing routes by center and range, without allocating individual slots.
The survivor scan forwards only formation pursuers and those with a player control stamp
to the Python priority check. The native combat pass still processes every weapon.
Queued orders are immutable records. Serialize their named values, never tuple offsets.

For Python/C++ work, measure the complete operation including data transfer. Keep declarations,
packaging and native builds in sync. Validate buffers and bounds before native access. Retain
owners for the lifetime of borrowed memory. Touch no Python objects while the GIL is released.
Parallel readers use stable inputs and independent outputs. Join them even on failure before
reusing storage or committing state. One writer publishes complete ticks. Presentation may
redraw a completed frame during work. It must never inspect partially updated entities.

On single-group Windows systems with a uniquely larger shared L3, the OpenGL simulation
worker and numeric workers prefer that cache if the whole group is allowed by the process.
Leave the caller, display thread and process mask unchanged. Large contact, waypoint and
spatial query batches share up to 12 lanes including the caller. Independent A* searches
use at most four scratch grids. Parallel screening reads fixed geometry and intents. Apply
pressure, joint corrections and final trajectory checks in the original serial order.
Screen sorted neighbors using the original speed caps. Store the union of pairs
needed for prediction, joint release and final clearance with one normal and length
per retained pair. Medium crowds reuse those rows on the calling thread when at least
half are actively moving. Otherwise query neighbors on demand.
Either a full gather buffer or excess retained pairs requires a complete bucket query.
For joint return, initialize only participating contact rows. External neighbors still
constrain the blend through their certified displacement.
Defer a prediction row only when no contact needs correction and both sides are at rest.
Yielding wakes nearby buckets before the next pair, including for the second sweep.
Restoring a promoted leader to passive status preserves its displacement cap, so final
clearance can reuse the wall planes.
Test four sidestep candidates in one traversal of the ordered planes, reusing clipped
intervals and scoring the results in the original order.
Cull a clearance constraint only outside both displacement caps with numeric margin.

[Route expansion](../../src/native/routes.cpp) shares one indexed heap algorithm between
resumable Dijkstra fields and private A* searches. Keep cost and cell ID ties stable and
charge every expansion. Group recovery requests by destination cell and obstacle mask.
Keep each search on one private grid during a batch. Start at the farthest estimated origin
and recompute open priorities when the requested origin changes. Reuse the frontier and
settled predecessors across ticks for matching requests. Clear the touched cells when
repurposing a grid. A building edit preserves searches only if the changed cells and their
four-neighbor halo are untouched. Apply results in request order with each request's exact
endpoint. For group movement, follow the shared field to the first eligible visible branch
and retain the compensated cost through the individual tail. Gathering and AI placement
use the same four-neighbor component labels as pursuit for a given obstacle mask.
Choose a passable gathering anchor before requesting its component. A blocked anchor
is invalid. A building change patches a copy of the old obstacle mask. For waypoint
lookahead, a route may ignore buildings only in its own start and goal cells. Keep terrain
blocking intact and isolate these exemptions from other routes and the shared obstacle mask.

The OpenGL app can supply a [battle query](../../src/airts/presentation/battle_compute.py)
to the simulation worker. Create, prime and release a separate context on that thread.
Prime before the frame loop so shader compilation stays outside simulation ticks.
Reset the active grid, target and visibility buffers on the GPU before each batch.
Compute one grid and per-owner visibility masks from the post-impact rows, then query
hostile targets against the completed grid. Use double precision and resolve equal
distances by ascending entity ID.
Submit the dispatch on WGL before routing existing pursuit orders. Collect the sole
outstanding batch on the same worker before firing. Reuse post-impact centers and
owner labels for support candidates, checking live assignments before recruitment.
The simulation remains the only writer of combat, exploration
and observation history. No graphics objects enter saves or persist on the simulation.

Select this path for 4,096–1,000,000 rows with pending queries, at most 16 owners and a
bounded dense grid when the required compute, storage and double-precision extensions are
present. Other workloads and the default headless API use the CPU. Propagate initialization
and dispatch errors. Compare both results including transfers on hardware and retain
[boundary coverage](../../tests/integration/test_opengl_presentation.py).

## Test ownership

- Start with the smallest existing case reproducing the risk. Add only missing coverage.
- Test player-visible outcomes through Simulation and commands. Use focused internal tests for
  geometry, numeric bounds and invalid inputs that are hard to isolate through play.
- Protect dependency direction, state integrity, budgets, progress and safety. Private names,
  helper call order, cache identity and specific containers can change with the implementation.
- Preserve current-save restoration and continued play. Keep exact comparisons where they
  diagnose a specific regression. Reassess expected paths when gameplay or execution changes.
- Keep representative workloads intact. Run timing separately using the
  [performance contract](../milestones/performance.md). Never weaken checks to hide regressions.
