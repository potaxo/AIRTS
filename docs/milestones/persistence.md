# Persistence and replay diagnostics

[persistence.py](../../src/airts/adapters/persistence.py) and
[replay.py](../../src/airts/adapters/replay.py) own JSON schemas and field validation.
This document owns reliability and compatibility policy; [design](../design.md) owns release priorities.

## Save reliability and replay policy

Capture a complete tick after applying earlier input and joining workers. A current save must
restore a playable world and ongoing orders. Validate active references and fail with a specific
reason. Do not silently normalize broken intent. Future paths and events may vary with gameplay,
execution order, hardware or worker count.

Replay is optional debugging. It replays recorded commands and compares the final snapshot()
and ordered events. It does not compare every export_state() field. AI decisions regenerate.
Report mismatches. Exact cross-version or cross-worker replay does not gate a rewrite.

Interactive play records full command and event history only in Debug mode. Headless callers
default to recording and can pass record_history=False. Loading uses the caller's choice.
Validate stored arrays even with recording off. Disabled recording leaves new histories empty,
cannot recover missed history and must reject replay export before overwriting an existing file.

## Authoritative and derived data

- Restore the map, teams, results, visibility times, resources, IDs, entities, selections, damage,
  projectiles, queues, paid work, upgrades, automation lifecycle, assignments and AI mission memory.
  Preserve the monotonic command revision even without history. When command_count is absent,
  derive it from complete command history.
- Retain [orders](movement.md#orders-and-routing), formation identity and offsets, deployment,
  patrol cursors, defense stations and arrival, routes, Hold anchors, recovery paths, obstacle
  snapshots, progress, retry and quiet timers, request age and release state. Requests use valid
  integer ticks. Release needs a request. Recovery needs an eligible owner and matching goal.
- The JSON fields `route_ticks`, `no_progress_ticks`, `contact_wait_ticks`, `collision_pressure`
  and `attack_cooldown` remain nonnegative integers. Their native storage accepts values up to
  2⁶³ − 1, subject to gameplay limits. Reject larger values at load. Health remains an integer
  bounded by the unit profile. Rebuild native rows, AI membership and coverage from live entities.
- Validate live assignments and control claims. Terminal tasks can refer to destroyed entities.
  Finished repair members have returned control even if peers are still working.
- Rebuild spatial and navigation indexes, income totals, field armies, contact graphs, decision
  snapshots, work budgets, native buffers and presentation data. A cold cache may delay queued
  work but must preserve its intent and FIFO tail. Keep mutable paths independently editable.

## Supported formats

Only the latest save formats are supported. Prefer the current implementation and optimization
without preserving backward compatibility or maintaining migrations. Older saves may become
unloadable after an update; reject outdated schema tags explicitly. Change the current schema tag
when the authoritative shape or required semantics change. Current-format saves must still restore
coherent state, and malformed data must fail with useful diagnostics. Replay remains a current-format
diagnostic, without automatic migration.

| Input | Current handling |
| --- | --- |
| Sandbox save v32 | Current write/read format |
| Match save v26 | Current write/read format |
| Sandbox replay v51 / match replay v58 | Current diagnostic formats and exact verification |
| Other replay/save formats | Explicit rejection; old replays need their original implementation, with no automatic replay migration |

Replay v51 (sandbox) and v58 (match) include directional patrol entry, batch rotation
and the revised lane spacing and shortcut timing at shuttle turns. Existing patrol cursors
and current paths resume under the new controller.
Match replay also includes flanking orders, early pursuit release and covering withdrawals.
These use existing squad destinations, phases and order queues. No new save fields are needed.
Incoming damage and squad composition are rebuilt from live projectiles and units.
Earlier replay tags require their original implementation. The current save tags remain
readable. A mobile fighter's
`attack_gather_point` without pursuit now records an unfinished approach after target loss
in Moving or Waiting state. Standby has no travel route or pursuit. Both states use existing
save fields. Older builds may reject new saves with those values.

Change replay tags when an intentional simulation policy change invalidates supported recordings.
Derived caches, internal scheduling and native rewrites alone need no version bump. Check each
format against its own semantics. Preserve diagnostics and document any incompatibility.

## Save execution and management

The UI writes captured state and immutable history in the background. Never read the live
simulation from the writer. Preserve recorded history and full path event payloads.

Writes use a unique temporary file in the destination directory, flush and synchronize it, then
atomically replace the destination. Failure before replacement preserves the existing save;
temporary files are cleaned up and errors are shown. The UI admits one save at a time, blocks
load/overwrite/delete while writing, and completes a pending write before normal window exit.
CLI saves remain synchronous and use the same snapshot and atomic writer.

The modal save browser lists file names, modification times and sizes without parsing every save.
It pauses the world while open, preserves the player's pause setting on close, and supports new
timestamped saves, overwrite, load, delete, refresh and scrolling. Overwrite, load and delete require
an explicit in-page confirmation. A failed load keeps the current world and page intact.
[README](../../README.md#controls) owns entry points, paths and shortcuts.

## Validation and user entry points

[Persistence tests](../../tests/integration/test_persistence.py) cover restoration and continued
behavior; [replay tests](../../tests/integration/test_replay.py) cover the current diagnostic.
Existing exact continuation comparisons may evolve under the
[engineering test policy](../architecture/engineering.md#test-ownership).
[README](../../README.md#run) owns CLI examples and file handling. UI loading clears presentation
selection/inspection even when the adapter restores domain selections.
