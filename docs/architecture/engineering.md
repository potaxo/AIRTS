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

For Python/C++ work, measure the complete operation including data transfer. Keep declarations,
packaging and native builds in sync. Validate buffers and bounds before native access. Retain
owners for the lifetime of borrowed memory. Touch no Python objects while the GIL is released.
Parallel readers use stable inputs and independent outputs. Join them even on failure before
reusing storage or committing state. One writer publishes complete ticks. Presentation may
redraw a completed frame during work. It must never inspect partially updated entities.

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
