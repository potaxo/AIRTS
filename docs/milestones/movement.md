# Movement and combat

[Runtime](runtime.md) owns commands and assignment precedence. [Performance](performance.md)
owns measured workloads. Preserve these outcomes when replacing routing or contact algorithms.

## Orders and routing

- Ordinary Move gathers into compact separated slots. Share weighted approaches and branch near
  arrival. Repeated clicks never switch modes. Compute speed from terrain at the start of each
  tick. Grass uses base speed, forest 2/3, road 4/3 and bridge 5/4. Water and rock block travel.
- Strict formation stores relative offsets and cohort identity. Translate the whole layout,
  shifting it at map edges. Mixed selections retain distinct cohorts and ordinary gatherers.
  Reject impossible layouts with FORMATION_DESTINATION_BLOCKED and intersecting cohorts with
  FORMATION_COHORTS_OVERLAP. Preserve previous intent on failure.
- Use the slowest live member's terrain-adjusted limit. Allow bounded stretching in constrictions.
  Restore original offsets when clear. Recover displaced arrivals before releasing the cohort's
  next FIFO leg. Recalculate membership after losses and overrides. Recapturing or disabling a
  formation preserves current jobs and destinations. Enabling during explicit attack applies
  immediately. Repair, construction and automation clear active coordination but keep the setting.
- Strict attack translates the firing layout with the target. Keep rear slots even outside range.
  Ready members advance while peers await paths. Fire in range without abandoning slots.
  Keep the target on route failure and report the problem. Disabling restores ordinary pursuit.
- Preserve per-unit FIFO tails, even for repeated goals. Dispatch ready attacks by owner and target
  without skipping preceding work. Invalid targets produce order_skipped. Blocked movement waits
  with diagnostics. Stop, Hold and ordinary replacements clear queues. A destroyed attack target
  releases pending work first. Strict cohorts retain their layout without a tail. Patrol and
  defense resume their assignments. Other direct pursuers without a tail lose the lock and
  continue toward the final center, retaining routes that end in weapon range. Route missing
  or stale approaches under the same rotating pursuit budget, even when no enemies remain.
  In range, stop in Standby. Allow fire in place and passive displacement, without recruiting
  these units into support. A replacement order takes over immediately. Orders appended during
  the approach wait until arrival. Incidental fire cannot redirect the approach.
- Rotate route admission. Direct movement precedes background work. Ordinary patrol and defense
  use up to 16 routes per controller within 32 global automation claims. Gathering defense can
  use all 32. Prioritize front ranks. Continue combat for all members after route exhaustion.
- Pursuit admits 16 shared target/range groups or strict cohorts per tick. Share 256 path attempts,
  32,768 materialized cells and 8,192 expansions. Allow 1,024 attempts for the first two ticks
  following player attack control. Finish admitted searches before deferring cold work. Rotate
  groups and members. Keep cached routes usable. Never discard intent to meet a budget.
  In matches with at least 4,096 entities, leave new pursuit field expansions off scheduled
  AI tactical ticks unless fresh player attack control needs a response. Keep direct paths,
  settled paths and weapons available. Rotate ordinary groups and followers by eligible
  search turns so the same target cannot repeatedly miss its opportunity.

## Patrol, defense and combat

Rectangles follow corners clockwise, points an inscribed clockwise square and irregular regions
their clockwise outline. Open lines reverse at ends and prefer the traveler's right. Closed lines
cycle in authored order. Accept reachable body-clear approaches inside arrival areas, even beside
blocked waypoints. Congestion skips require a stall, nearby contact or bodies, static clearance
and a diagnostic. Replan static obstructions.

At 16 members and above, two-endpoint shuttles use parallel return lanes. Keep the crossing
waypoint on a clear U-turn until the unit has reached three quarters of the return lane's
lateral offset from the center line. This keeps shortcuts out of oncoming traffic.
Large rectangular loops enter along the facing edge in travel order. This includes point patrols
with all four corners in bounds and reinforcements joining those loops. Carry lateral spacing into the next
turn, allowing wider paths around very small targets within the group's arrival disks. Turn near
the assigned approach or across the corresponding corner diagonal inside the disk. Overlapping
arrival disks alone cannot advance the cursor. A stalled lane with an assigned destination can
skip for congestion only within 90% of the arrival radius of that destination, even if several
corner disks overlap. Use the shared reachable approaches when a lane
is obstructed. Other patrols balance entry among nearby waypoints. Rotate large patrol admission
by one batch each tick with a one-member shift per rotation. Keep the same route budgets.

Armed patrollers engage the nearest visible hostile within their rules. Builders interrupt for
nearby damaged completed owned buildings. Resume the interrupted leg when finished or beyond the
margin measured from the authored geometry. Pause, cancel and manual override stop interruptions.

Line defense spans the frontage, adding parallel ranks and aisles as needed. Areas distribute
stations. Point and area gathering stay compact. Production polygons gather. Validate body
clearance for actual and future arrivals. Retain unique same-owner stations across shared targets,
reinforcements, casualties, recovery and emergency repair. Keep safe assignments when regrouping.
Settled defenders remain eligible for threats and group retaliation. Only members needing
a response, a return route or a state change enter the distance-ordered dispatch pass.

Opportunistic fire preserves movement. Explicit pursuit stops in range. Preserve the player's
in-range focus order. Incidental fire cannot advance the queue. For each owner, count tracking
damage still in flight and add new launches in stable shooter ID order. When that damage covers
the target's current health, automatic and AI tracking weapons prefer the nearest hostile in
range still needing fire, breaking ties by ID. Keep pursuit orders and routes intact. With no
alternative, keep the weapon ready. Fixed-impact shells neither reserve nor divert this fire.
Recruit eligible nearby allies after firing only for targets still needing damage from the
firing owner, without cascading shots. Only idle units without pending orders and eligible patrol/defense units
within pursuit limits can assist. Hold, paused work and repair retain control. Successful player
orders suppress support recruitment for five simulated seconds. Rejected orders and selection
do not restart the interval. Preserve remaining time on save.

Completed armed buildings fire in place. Resolve projectiles in stable ID order. Tracking shots
retain their final destination after target loss and never hit bystanders. Artillery leads from
observed displacement at launch, clamps to bounds and locks ground impact even after source or
target removal. Only hostiles inside the radius take ceil(damage × (1 − distance / radius))
at their current centers. Light artillery uses 20 damage over 1.5 cells and heavy uses 40 over
three. Resolve victims in stable order. Clean up casualties, targets, squads, stations, occupancy
and jobs before exposing a completed tick.

## Contact, yielding and Hold anchors

All mobile bodies participate, including idle units, enemies and units without a path. Preserve
identity and prevent tunneling. Certify swept motion against terrain, buildings, edges and other
bodies. Pair distance must stay at least min(initial distance, sum of radii). Commit occupancy
before combat. Apply one total displacement cap per tick. Passive yielding and recovery are
limited to half speed. Positive relative mass shifts more correction to lighter bodies without
adding speed, damage or passage through walls. See [mass tests](../../tests/integration/test_mass_contact.py).

Stop and idle allow displacement without return. Moving units keep intent. Hold fixes an anchor
without pursuit. Reissuing replaces it. Accepted control replacement ends recovery. Rejected
commands preserve it. Arrived defenders retain their station. Ordinary arrival creates no Hold.

### Coordinated release and return

Confined queues may shift together within the slowest passive limit, preserving spacing and
external clearance. Resolve coincident centers with stable identities. Include nearby bodies
that can consume release space. Compatible returns and overlap recovery may coordinate movement.
Conflicting resting goals wait. Prioritize the oldest request with stable ID ties independently
per region. Lack of a safe step permits waiting. Bounded work never excuses missing safety checks.
Record [contact work](performance.md#contact-solver-measurement).

### Settling and progress

Incoming pressure renews a quiet interval before low-speed return. Keep pending recovery and
original anchors. Internal corrections never claim control or emit player movement events.
Replanning or oscillating around one waypoint cannot erase a stall. Retry within shared budgets.
Failed static paths wait for changed obstacles. Settle within tolerance without snapping. With
reachable capacity require overlap reduction, extraction, legal spacing and eventual settling.

## Repair

Repair-and-return selects health strictly below threshold. Prefer reachable completed owned hubs,
then other service sources, with stable distance and ID ties. Enroll without full route searches.
Route within shared budgets, respecting occupied and reserved slots. Stop in clear service range.
Retry or reselect if full or unreachable. Resume travel if displaced. Allow in-range firing.
At full health resume suspended work or return to the prior position.

Opt-in patrol and defense check eligible members once per simulated second. Use the same emergency
repair command as manual and AI control. Skip paused and repairing members. Failure leaves other
work intact. Disabling stops future retreats and lets repairs finish.

A completed hub services one other owned unit or building in range. Keep it until full, gone,
out of range or being reclaimed. Select nearest eligible wounded targets with stable ID ties.
Factory and command-center service remains explicit. Builders repair damaged or unfinished owned
buildings from clear positions within work range. Queue construction behind active repair.
[Construction](runtime.md#construction-and-reclaim) owns scaffold progress. Repairs are free.

## Verification owners

- [Combat](../../tests/integration/test_economy_combat.py) and [artillery](../../tests/integration/test_artillery_combat.py): automatic fire allocation, focus orders, projectile speed, fixed impacts, splash falloff, source/target removal, casualties and save/replay continuation.
- [Artillery presentation](../../tests/integration/test_artillery_presentation.py): matching software/GPU shell arcs, size, blast radius, animation and expiry without domain mutation.
- [Movement](../../tests/integration/test_movement.py), [large-force behavior](../../tests/integration/test_large_force_behavior_regressions.py), and [overlap recovery](../../tests/integration/test_overlap_recovery.py): orders, speed, clearance, identity, extraction and progress.
- [Hold/defense return](../../tests/integration/test_hold_recovery_capacity.py) and [continuation](../../tests/integration/test_hold_recovery_continuation.py): interrupted pressure, independent regions, original anchors, every-tick safety and settling.
- [Projection geometry](../../tests/unit/test_collision_recovery.py): singular rows, coupled rays and total displacement caps.
- [Persistence](../../tests/integration/test_persistence.py): authoritative restoration under [save policy](persistence.md#save-reliability-and-replay-policy).
