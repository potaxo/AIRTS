# Skirmish opponents and results

[skirmish.py](../../src/airts/world/skirmish.py) owns opening configuration;
[opponent_ai.py](../../src/airts/systems/opponent_ai.py) owns rule-based decisions;
[systems/skirmish.py](../../src/airts/systems/skirmish.py) owns elimination and results.
[Runtime](runtime.md) owns shared command/economy rules, and [persistence](persistence.md) owns saved memory.

## Skirmish configuration and results

The four-slot opening setup has one human, AI or closed slots, and teams 1-4, with at least two
opposing teams. Immutable `match_slots` stores controllers/teams. Closed slots keep terrain and
resource sites but no assets. In-match alliance changes, gifting and revival are not implemented.
All units/buildings are visible without fog overlay and resource sites are public. Allies cannot
be combat/defense targets; explicit allied attacks are rejected. Physical collision still applies.
Each active slot starts with a command center, factory, extractor, builder, scout and funds;
exact map geometry, funds and income belong to code.

An owner with no completed factory, command center or builder is eliminated but keeps remaining
assets. Unfinished buildings are assets but do not qualify for production viability. An owner
without any surviving unit/building is out; blueprints are not assets. Funds, paused production
and blocked exits do not eliminate a completed source. Losing all builders fails construction.

Results evaluate after a complete tick. Victory requires all other teams to have no surviving
units or buildings, including unfinished buildings. Eliminated owners continue fighting with
their remaining armies. No surviving teams means a draw; multiple teams with only passive assets
and no completed producer, builder or armed entity also draw. A recorded result stops advancement
and offers return to opening configuration.

## Squad and economy behavior

Use visible information and normal commands, prices, production times, collision and
[routing](movement.md#orders-and-routing). No free assets or hidden income. Apply configured
income settings. Honor manual pauses. Refresh decisions after changes to units, jobs or funds.

### Military decisions

- Keep reserve and field membership unique. Remove casualties and invalid targets promptly.
  Cohorts hold at most 32. Merge nearby compatible cohorts with the same phase, target and
  field army through clear approaches. Update centers and health-weighted strength after transfers.
  Keep stable ties and count only participating units in each engagement.
- Launch an assembled wave of 20, or 12 after 90 seconds. Reinforcements rally locally in batches
  of six. Rotate dispatches so rear units advance. Regroup depleted waves unless rebuilding is
  impossible or the enemy can only be cleaned up.
- At 300 field troops organize five armies. Keep cohorts together and dissolve the grouping
  below 200. Committed forces of at least 200 can rebuild it after load. Use two assault armies,
  an economic flank and two support armies. Support advances between rescues. Favor heavy
  tanks when seeding the first assault from equal-sized cohorts. Give scouts up to 14 cells
  of preference for the economic flank when seeding it or assigning new cohorts. Keep
  existing membership stable. These preferences do not impose formation slots.
- Prefer reachable infrastructure. Divide target scores by one plus the number of other
  armies already committed there. Split across worthwhile targets even in compact bases.
  Armies may combine against the only viable objective. Keep matching pursuit orders. Rotate strategic reassessment after five seconds and
  evaluate up to two armies per tactical turn, prioritizing damage and overdue updates.
  Send one free nearby cohort per local interception target, favoring recent attackers.
  Rank available interceptors within 18 cells by distance adjusted for composition.
  Average a three-cell discount per heavy tank and an eight-cell penalty per artillery unit.
  With a nearby cohort already engaged and two commands available, an interceptor with
  at least half scouts can flank a second enemy 8–18 cells away. Choose a clear waypoint
  on the opposite side from the first cohort and queue the attack. Count that queued
  target as covered during approach. Keep other cohorts on their strategic mission.
  Break local pursuit beyond twelve cells from first contact. Break earlier when the
  target moves over six cells, is over four cells farther from the cohort than its
  original position and is beyond both sampled weapon ranges by over two cells.
  Exclude escaped contacts from new interceptions for that decision. Resume regional
  objectives when available. This allocation applies to field
  interceptions. Base rescues can still commit enough cohorts to cover the threat. Opportunistic
  fire and nearby support have separate rules.
  Respect active retreats and finish surviving enemies after production falls.
- Estimate nearby connected strength using health, range, cadence, damage and approach time.
  For local field encounters, count non-retreating cohorts whose centers are within mean
  weapon range plus three seconds of movement of the nearest contact. Use the terrain
  component of the closest qualifying cohort representative and exclude disconnected
  reinforcements. This estimates arrival without issuing movement orders or searching paths.
  Exclude unfinished turrets. Regroup locally against overwhelming odds. For two to four
  close cohorts withdrawing to a distant rally with two orders available, send vulnerable
  units first. An armored screen of at least six with every member at half health or above
  can withdraw to a clear point about six cells toward the enemy from rally, firing on
  the move without chasing. Otherwise withdraw together. Repair severe wounds
  when safe. Defend near threatened assets and turret support. Commit reserves first, then the
  nearest sufficient cohorts. A raid should leave unrelated fronts active where possible.

### Economy

- Protect unpaid construction and finite production. Reserve roughly 40% of free opening cash,
  reclaimed funds and income for growth. Clamp credit to real funds and reconcile emergency
  spending. Prioritize restoring income and production when lost.
- Scale workers and concurrent projects with finances, holdings, idle capacity and local safety.
  Keep safe rear sites active during remote fighting. Avoid duplicate sites and blocked exits.
  Reuse developed regions and allow affordable upgrades. Maintain access and room for expansion.
- Balance income, factories, forward defenses and repair coverage. Count pending work once.
  Estimate factory capacity from configured rates and queue mix. Spend surplus against a
  sixty-second horizon. Funds, space and losses constrain growth without a lifetime unit cap.
- Rotate producers. Prefer command centers for workers. Mix affordable troops with scouts,
  heavy armor, artillery and destroyers as funds and enemy composition change. Count queued
  forces. Save for missing roles while safe and earning. Under threat or without income use
  affordable fallback production. Preserve paid work and distinguish AI pauses from manual ones.
- Issue at most one new finite batch per idle finite queue per tick. Surplus batches cover about
  twenty seconds, capped at thirty units and available cash. Start missing specialists singly.
  Keep production and growth opportunities on economy turns. With ordinary tactical orders
  spent, an uncovered producer at half health or below recently hit by the threat can still
  receive one emergency rescue. Leave room for an economy command.

### Decision budgets

Owners make tactical decisions every ten ticks with staggered slots; ordinary low-budget macro
work remains every twenty. Rich owners additionally rotate through background macro service.
With at least 4,096 entities that extra service runs every other tick, outside tactical turns.
Background pursuit searches also use the gaps between tactical slots. The
[movement contract](movement.md) covers route rotation and priority for fresh player orders.
A service offers one production command
and one growth command; a successful growth search using at most sixteen detailed candidates can
use a second spare growth opportunity. All owners together attempt at most three commands per
simulation tick, so this is pacing rather than a total queue/building/army limit. Tactical decisions
take priority and normally issue at most two field-army dispatches,
with one on economy turns. Ordinary dispatches process chunks of cohorts; armies sharing an
objective can combine one attack intent and leave routing to the existing per-tick allowance.
Target selection checks at most four candidates per ordinary search and eight across a decision; placement checks
at most 64 candidates per building kind across the complete decision, including surplus searches.
The global sector grid is at most twelve cells per axis; each building kind's window checks at most
four regions with at most sixteen detailed placement candidates each, after filtering known blocked
footprints and the street lattice. Production queues rotate factories and retain ordinary
shared validation, routing and collision budgets. Saved cohort phases, objectives, command/retry
ticks, budget pauses, growth credit and its update tick resume through current-format persistence.
Finite jobs reuse the existing production parameters and retain their remaining quantity on load.
AI commands are regenerated with the current policy during replay, so older recordings can diverge
once the new scheduling or batch choices take effect.

## Research basis

Design references include [BananaBrain](https://davechurchill.ca/starcraft/aiide/results/2025/bots/BananaBrain.zip),
[Stardust](https://github.com/bmnielsen/Stardust/blob/main/src/General/Squads/AttackBaseSquad.cpp),
[OpenRA](https://github.com/OpenRA/OpenRA/blob/bleed/OpenRA.Mods.Common/Traits/BotModules/SquadManagerBotModule.cs)
and [Sharpy](https://github.com/DrInfy/sharpy-sc2/blob/master/sharpy/plans/acts/expand.py).
Stardust separates local combat from the base objective and considers nearby reinforcements.
AIRTS uses its own bounded rules for local support, pursuit and target allocation. There is
no bot runtime dependency.

## Verification owners

[Opponent integration](../../tests/integration/test_opponent_ai.py) checks policy and control;
[macro integration](../../tests/integration/test_opponent_macro.py) checks local infill, real combat
spending, new-factory output, configured production time and retained routes;
[scaling integration](../../tests/integration/test_opponent_scaling.py) checks continued ordinary/5x
reinvestment, uncapped worker demand/batches, developed-region reuse, mass attacks, reinforcement
fairness, remote support and concurrent upgrades;
[campaign integration](../../tests/integration/test_opponent_campaigns.py) checks stable five-army membership,
multi-front advancement across river crossings, complete cleanup, retained retreat, pursuit leashes
and per-unit mission restoration;
[skirmish integration](../../tests/integration/test_skirmish.py) checks teams/elimination/results;
[opponent workload](../../tests/performance/test_opponent_performance.py) checks bounded decisions,
with timing acceptance defined in [performance](performance.md#required-workloads).
