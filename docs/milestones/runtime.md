# Runtime contract

## World and spatial input

[Maps](../../src/airts/world/map.py) define weighted terrain, occupancy and resource sites.
Buildings block their footprints. Mobile units use physical disc clearance and may share cells.
Keep visible, explored and unexplored observations distinct by owner. Refresh observation times
even when membership is unchanged.

Points, polylines and validated polygons cover clicks, paths, rectangles and freehand regions.
Selections and named regions have stable IDs. Replace geometry atomically. Deleting a used
reference explicitly cancels dependent work. Prune destroyed entities from selections.

## Commands and automations

[Commands](../../src/airts/contracts/commands.py) validate authority, references and control.
Reject invalid proposals without changing existing work. Report operation, subject and reason.

- Validate the whole selection before filtering capabilities. Unsupported members retain their
  work. Reject orders with no capable member. Attack and repair clicks never become moves.
- One active assignment controls a unit. Repair may suspend another. Direct control detaches
  only affected units, including builders in waiting jobs. Explicit new patrol or defense replaces
  ordinary assignments. Resolve background claims by emergency status, priority and recency.
- New ordinary orders clear capable members' queues. Shift appends every click in event order,
  including repetitions. Move, attack and builder repair share one FIFO per unit. Finish active
  finite work including reclaim first. Queued direct work replaces persistent automation.
  Preserve targeting and geometry through [dispatch](movement.md#orders-and-routing).
- [Automation](../../src/airts/contracts/automations.py) tracks ownership, provenance, lifecycle
  and reasons. Validate all edits including linked work before committing. Update modified time
  without inventing a transition. Players can inspect, edit, pause, resume and cancel work.
- Waiting work can resume when resources or space return. Distinguish blocking from terminal
  failure. Cancel empty ordinary work. Future sources may wait. Invalid reinforcement targets
  fail. Preserve history but omit terminal jobs from live work. Manual factory control pauses
  its controller. Resume must reclaim the source.

## Economy, production, and construction

One integer balance per owner covers all costs. Settle completed income sources together every
ten ticks. Include command centers, extractors and Matter Synthesizers. A source completed after
settlement earns from the next interval. Rebuild totals on load. Extractors retain the
resource_generator tag. On maps with sites they need an exact site origin. A physical scaffold
occupies a site until removed. Sites never deplete. Synthesizers need no site.

### Entity upgrades

Extractors and Matter Synthesizers start at T1 and upgrade sequentially to T3. Other kinds have
no upgrades configured. Costs use the existing single resource; no second currency is introduced.

| Kind | T1 output / s | T2 output / s | T1 -> T2 cost / time | T3 output / s | T2 -> T3 cost / time |
| --- | --- | --- | --- | --- | --- |
| Extractor | 4 | 8 | 120 / 30s | 16 | 360 / 60s |
| Matter Synthesizer | 2 | 4 | 200 / 45s | 8 | 600 / 90s |

`UpgradeEntityCommand` validates ownership, capability, available resources and remaining configured
tiers before charging once. Unfinished buildings reserve their next upgrade without advancing its
timer. `queued=True` can append further sequential tiers behind reserved or running upgrades;
ordinary repeated commands on busy entities still reject. Only one upgrade runs per entity.
Paid queued upgrades start on the first upgrade tick after construction completes, whether through
construction or builder/hub repair; completing one upgrade starts the next paid tier without another
charge. Pending work on an abandoned scaffold waits without producing income. Ordinary production continues
at the current tier; completion switches the absolute target profile before that tick's income
settlement without resetting the global income interval. `CancelUpgradeCommand` clears running and
queued upgrades, refunds their full paid cost once and discards progress. Finished tiers are not
refunded. Destruction/reclamation removes pending work and progress without an upgrade refund.
Stop and ordinary assignments do not cancel upgrades. Paused games advance neither timer.

Preserve paid work and timing on load. Show tier, output, cost, duration and progress. Group
selection actions by tier, queue and availability so idle peers remain upgradeable.

### Developer income and unit production

Only the player toggles developer income. Default off. Add 2,000 per ten enabled ticks. Reset
partial credit only when toggled. The independent AI multiplier is 1x or 5x for building income
and planning. Presentation speed changes elapsed time, preserving fixed simulation steps.

- [Profiles](../../src/airts/world/units/catalog.py) specify per-kind costs, times and producers.
  Factories produce mobile kinds. Completed command centers train builders. Finite requests run
  FIFO ahead of continuous work. Preserve paid progress on pause or preemption. Replacing a loop
  keeps finite work. Reduce removes one unfinished unit from the newest matching finite request.
  Advance exhausted requests immediately. Canceling a paid unit forfeits its payment and progress.
- Wait for funds or clear spawn space. Blocked paid items keep progress and report SPAWN_BLOCKED.
  Destroyed sources fail their work. Factory and seeded ambient spawns require actual clearance
  including neighbors and earlier births that tick. Assign unique IDs. Keep the latest 128
  produced IDs for inspection. Direct Simulation construction defaults to no ambient spawning.
- Save factory deployment independently of queues, payment, construction and pauses, even while
  idle or unfinished. Only future units inherit it unless given another explicit destination.
  Changing or clearing one factory's deployment leaves existing defenders alone.
- Same-owner sources with the same target share one production defense, separate from manual
  work. Validate [future positions](movement.md#patrol-defense-and-combat). Joining inherits group
  auto-repair. Group edits propagate to all linked sources. Reject conflicting target edits.
  Pausing holds new arrivals. Canceling clears linked deployments while production continues.

### Construction and reclaim

Builders place owner-only blueprints on valid terrain. Waiting blueprints may overlap and reserve
no space, site, funds or workers. Shift queues jobs. A dragged line submits each footprint in
order on release and reports skipped sites. Canceling a draft preserves all accepted work.

Builders may travel without funds. Revalidate on arrival. A real building conflict fails the job.
Route idle friendly blockers away without overriding orders or moving enemies. Wait for funds
and full footprint clearance, including crossing discs. Report SITE_OCCUPIED when blocked.
Charge once when publishing a solid, attackable scaffold. Multiple stopped builders outside the
footprint in work range accelerate one job. Keep accumulated damage. Scaffolds cannot produce,
earn, repair or fire. They count as surviving assets.

Canceling or losing builders leaves the paid scaffold. Resume an unclaimed site without paying
again. Builder and completed hub repairs can finish physical scaffolds. Update live job progress
together and release once on completion or destruction. Never repair a blueprint.

Reclaim workers remove health within build range. Only a final reclaim hit refunds the owner
`construction_cost * 70 // 100` once, even for a damaged scaffold. Other destruction pays nothing.
Clear occupancy, jobs, selection and targets on removal. Replacing an order ends that worker's
reclaim. See [movement](movement.md) for repair and [persistence](persistence.md) for restoration.

## Interaction

During a tick, keep input in event order including Shift transitions and the click-time camera
transform. Preserve the identity of clicked targets even if they move. Reject missing targets
through the normal command boundary. Join the writer before applying orders, pause, resize or
save/load. Publish the completed world before starting another tick. Carry admitted time debt
until pause or a suspending menu. Drain queued input and pending writes on normal exit.

[README controls](../../README.md#controls) owns keys, menu/rail layout and user actions;
[performance](performance.md#fps-and-rendering) owns rendering, interpolation and frame metrics.
Automation panels, linked grouping, inspection and scrolling show only the human owner's work.
Input uses valid actions for the selected kind/count. Selection, context orders and reclaim use one
zoom-aware hit test: buildings use their visible footprints and units their displayed body area.
Direct hits precede assisted candidates. Assistance is full at <=16 pixels/cell, fades linearly,
and is absent at >=24 pixels/cell; close-view empty ground cannot snap to a neighboring building.
Accepted actions use commands.
Enemy box/double-click selections are presentation-only inspections; domain grounding retains only
owned entities. Player entities take precedence in mixed boxes and combined selections. Hostility
uses team relationships, and enemy inspection never grants command authority.
Double-click expansion is scoped to the clicked entity's owner, kind and canvas bounds.

Camera motion uses presentation elapsed time and remains available while paused; focus loss stops
held motion, naming/modals suppress it, and pan/zoom stay within the map (small maps center).
Pause is local presentation state. Loading clears presentation selection/inspection even when
the adapter restores domain selections. Window close stops before another tick/draw; normal and
exceptional exits release GPU objects, events, fonts, display and Pygame state.
