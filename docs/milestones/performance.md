# Performance contract

[Design](../design.md) owns scope. These are acceptance requirements, not evidence that the current
checkout passes. Preserve workload sizes, geometry, durations, collision thresholds and metrics.
The linked tests define the assertions. Automated workloads and GUI scenarios share
[army setups](../../tests/army_scenarios.py) and the [head-on scout setup](../../tests/scout_scenario.py).
Follow [AGENTS](../../AGENTS.md#validation) for test selection and [measurement guidance](#fps-and-rendering)
for hardware evidence. Packaging CI covers functionality.

## FPS and rendering

The in-game **Real FPS** is 1000 divided by the rolling p99 interval between effective battlefield
frames after presentation. A frame qualifies when it shows a new world tick or advances the
interpolation phase of a batch with moving units, headings or projectiles. Camera-only changes and
repeated cached snapshots do not advance that clock. An ongoing gap bounds the reported FPS until
the next effective frame. **Sim TPS** uses completed simulation ticks per wall-clock second and
reports progression relative to the 10 ticks/s of 1x. Pause, menus that suspend play, and world
replacement clear the battlefield measurement window. **Submit FPS** is the average frame
submission rate. OpenGL can refresh the metric text in cached frames through small overlay writes.

The controlled rendering workloads' **Real FPS** is 1000 divided by p99 completed-frame
milliseconds. Every 100 Real FPS gate requires p99 <=10 ms;
sustained native-4K complex battle requires >=80 Real FPS (p99 <=12.5 ms) and reports 100 FPS as its
optimization goal. Use [metrics](../../src/airts/presentation/metrics.py) and the
[completed-frame probe](../../tests/performance/frame_pacing.py).
Commands, scheduled ticks, drawing and per-frame GPU completion stay inside consecutive samples;
setup/JIT warm-up is outside timing. Tick budgets are separate. Never adjust thresholds/percentiles
to pass a run. Offscreen/app FPS does not establish physical monitor scan-out.

Keep simulation and rendering measurements separate. Native acceptance requires Windows WGL,
hardware OpenGL 3.3, OPENGL | DOUBLEBUF | RESIZABLE and no scaling flag or silent fallback.
WSLg, llvmpipe, softpipe, SwiftShader, GDI Generic and Microsoft Basic Render Driver cannot
certify this path. Record OS, CPU, GPU, driver, renderer and settings for hardware runs.
Keep timings serial and free of competing validation. Usually take two comparable runs.
Retain each complete result, including failures. Report missing hardware evidence explicitly.

Keep all terrain, grid, units, buildings, health, ownership and selection visible as applicable.
Large selections can show 1–32 representative routes including the inspected route. Interpolation
uses completed ticks only. Reset it on world replacement. Staging may add one frame to the
100 ms interpolation delay. Commands, changed selections, resets and skipped ticks bypass it.
Preserve immediate birth visibility, minimap contacts and camera responsiveness. Software and
native rendering have separate gates. An offscreen 4K surface measures only that workload.

## Large-save benchmark

| Scale | Purpose |
| --- | --- |
| 1,000 units | Routine regression coverage in the controlled workloads below |
| 10,000 entities | Check smooth play, command response, frame tails and simulation throughput |
| About 20,000 entities | Target real-time 1x simulation with tick P95 strictly below 100 ms |
| 50,000 and 100,000 entities | Exploratory capacity measurements only |

Use a fixed copy of a current local save. Run the [benchmark](../../tools/benchmark_save.py)
from the repository root. Substitute the actual file and the report printed by the first run.

```powershell
.\.venv\Scripts\python -m tools.benchmark_save "saves/example.json"
.\.venv\Scripts\python -m tools.benchmark_save "saves/example.json" --baseline "outputs/benchmarks/first.json"
```

The headless runner warms up five ticks, reloads the original world with history disabled and
times 240 individual advances. It records the population, tick range, per-tick work, mean,
nearest-rank percentiles, peak, throughput and count over budget in a unique JSON report.
Outside timing it checks the original file digest, saves to temporary storage, compares restored
state and advances one more tick if the match is live. Early termination invalidates the window.
No player file is needed for automated tests.

Use --warmup and --ticks to choose a window. Comparisons require matching save bytes and settings.
Keep hardware and background load comparable. Compare work and final populations as well as time.
Deltas are current minus baseline. The end-state digest helps explain divergence. Use
--require-realtime for a failing exit status at P95 >=100 ms. Headless data cannot establish
input latency or FPS. These scale targets supplement the controlled acceptance gates below.

## Required workloads

The thousand-unit move command workload covers default gathering and explicit strict formation.
Both retain the command-response gate and five coordinated ticks within the fixed simulation-tick
budget. Formation coordination uses live cohorts and shared routing; it does not add per-member
pathfinding or relax collision, route-admission or frame gates.
The crowd workload also covers immediate and FIFO strict attacks by 999 scouts against one target,
retaining translated slots, shared route limits and the existing 100 ms p95 tick gate. Ordinary
focus-attack coverage and its minimum in-range population remain unchanged.
Both ordinary and strict immediate/FIFO attack variants require at least 500 routed members after
the first tick and all 999 to start moving by the third. Each of those first three ticks must stay
below 100 ms in timing variants; sustained gates retain the complete original battle. Earlier
engagement permits real casualties from the armed target; strict layout checks cover all survivors
and require removed originals to have explicit combat-death diagnostics. Route claims now count
shared pursuit groups; search, path-attempt and materialized-cell limits bound follower work as
specified by [movement](movement.md#orders-and-routing). These gates do not certify arbitrary
save sizes or native-4K rendering.

Behavior and timing variants retain identical full workloads; only timing enforces wall-clock
budgets. Software and GPU gates measure different costs and remain separate.
Production-density stress fixtures explicitly use five-tick unit profiles to retain the same spawn
counts and frame/tick windows independently of normal gameplay production balance. The dedicated
production integration tests use the real per-kind profiles and verify their completion boundaries.
The mixed production/arrival integration scenario explicitly enables developer income so
opening income balance cannot reduce the required population. Selected AI budget/placement tests
use a declared 25/s established-economy fixture; upgrade and opening-income coverage uses real profiles.

| Executable contract | Workload and gate |
| --- | --- |
| [Selected army](../../tests/performance/test_thousand_unit_100fps.py) | 1,000 light tanks, 80 x 60 mixed terrain; move/patrol/defend each retain selection/ownership, advance ten ticks, move >=100 units, draw 100 software frames at >=100 Real FPS |
| [4K software](../../tests/performance/test_4k_thousand_scout_100fps.py) | Two opposing 500-scout formations plus four buildings; 3840 x 2160; separate draw/CPU budgets and combined 100-frame/ten-tick >=100 Real FPS; >=750 move and orders remain active |
| [4K OpenGL](../../tests/performance/test_opengl_thousand_scout_100fps.py) | Same scout fixture; CPU submission plus hardware end-to-end 100-frame/ten-tick gates; real collision, >=750 moving scouts, pixel readback, per-frame GPU completion, >=100 Real FPS |
| [Sustained battle](../../tests/performance/test_sustained_complex_battle_performance.py) | 500 vs 500, each 70/20/10 scout/light/heavy, 80 x 60 mixed terrain; friendly line defense plus enemy move; 30 ticks/300 native-4K hardware frames, ten interpolation samples/tick, six inspection changes; real projectiles, damage, collision, pixel readback, >=80 Real FPS required, 100 Real FPS optimization goal |
| [Continuous production](../../tests/performance/test_crowd_congestion_performance.py) | 296 defenders + four factories ->304 defenders; 100 software frames at 1920 x 1080/ten ticks; stable unique stations, separation >=90% contact distance, no building intrusion, >=100 Real FPS |
| [Opponent decisions](../../tests/performance/test_opponent_performance.py) | 500 vs 500 mixed units, 60 ticks; original 80 x 80 opening-budget case, a 320 x 320, 32-builder, 100,000-resource surplus case, and the same large-map army/budget with 50 extra factories, 40 synthesizers, 36 turrets, seven repair hubs, a command center and extractor; unique bounded squads and per-decision command/candidate/forecast limits; timing requires complete tick p95 <100 ms and reports AI decisions/commands, starting funds, map size, builders and developed holdings |
| [Mass mobilization](../../tests/performance/test_opponent_performance.py) | 600 AI tanks with a fragmented front contact and opposing rear command on 160 x 160, 120 ticks; one offensive order enrolls at least 500, matching pursuit is retained, at least 85% of surviving original rear members advance over 15 cells toward the objective, and route/command budgets stay bounded; timing requires tick p95 <100 ms |
| [Multiple fronts](../../tests/performance/test_opponent_performance.py) | 320 mixed troops in five starting groups, three enemy production regions and three river crossings on 192 x 192, 120 ticks; five armies keep at least three objectives active, at least 80% of original troops advance ten cells west, at least 90% retain pursuit and every army receives a recent update; original shared command/candidate/forecast/combat-route limits remain; timing requires complete tick p95 <100 ms |
| [Rich industry](../../tests/performance/test_opponent_performance.py) | 50 factories, 40 synthesizers, 36 turrets, seven hubs, 76 builders, 40 combat units and 200,000 funds on 256 x 224, 150 ticks; every opening factory receives standing production, at least four military kinds and 50 produced units, unique workers across more than 24 concurrent construction jobs, nonnegative cash and at most three AI commands per tick; timing requires complete tick p95 <100 ms |
| [Developed repair](../../tests/performance/test_large_army_performance.py) | 1,000 selected units, 100 wounded, 120 extra repair/production sources on 320 x 320; enrollment creates no route fields, ordinary repair travel reaches all 100 within seven ticks using one shared field and the existing route allowance; command timing <100 ms |

The native-4K large-map camera case in the OpenGL test above retains all 320 x 320 terrain colors,
checks cell-center readback at three zoom levels, and requires 100 synchronized frames at >=100
Real FPS with camera changes. It measures rendering separately from army throughput.

Renderer startup, primitive counts, buffer reuse, release/error paths, and interpolation correctness
live in [presentation integration tests](../../tests/integration/test_opengl_presentation.py).

## Crowd and routing

| Executable contract | Additional gates and retained behavior |
| --- | --- |
| [Patrol circulation](../../tests/integration/test_patrol_reactions.py) | 480 scouts for 600 ticks, plus 960 for 1,200 ticks on the short line and small point patrol. During the second half every scout on the four-cell line crosses more than one cell to both sides of its midpoint. At least 95% visit all four sectors on rectangle and point patrols. Every member travels beyond a one-cell bounding diagonal. |
| [Crowd](../../tests/performance/test_crowd_congestion_performance.py) | 999 attackers: >=24 in range after 220 ticks, all in-range attackers stopped, tick p95 <100 ms. 400 scouts around a 2x2 defense: >=90% spacing, tick p95 <100 ms. All 400 cross the nine-cell bridge within fixture limits. |
| [Large army](../../tests/performance/test_large_army_performance.py) | All 1,000 gathering members receive routes within 32 ticks using the global 32-route allowance. 500-unit choke retains the 6,000 collision-pair limit. Cold/changed 320x320 local and cross-river targets require command <=250 ms for two scouts and <=750 ms for 1,000. Other move/patrol/repair/focus, line, choke and opposing-army cases retain full participants. |
| [Behavior](../../tests/integration/test_large_force_behavior_regressions.py) | Identity, swept clearance, speed, front-rank continuity, 307-scout bridge progress, held-formation traffic/recovery and building clearance. Shared defense: 160 unique stations, 159 after a casualty with <=1 remap. Four factories: 132 spaced stations. |
| [Severe recovery](../../tests/integration/test_overlap_recovery.py) / [timing](../../tests/performance/test_overlap_recovery_performance.py) | Behavior retains 100/400/1,000 bodies, 80/50/30% spacing and coincident centers, internal extraction and continued settling. Timing retains all 1,000 bodies and 300 ticks for 30% spacing/coincident centers with tick p95 <100 ms. |

Route dispatch latency is not arrival latency. No gate permits omitted queued/stationary members
or missing passive/recovery collision work. Reinforcements retain valid stations; contraction may
replace obsolete outer slots. Stable identities and safe waiting take precedence over rematching
or physically impossible passage. [Movement](movement.md) owns these gameplay rules.
Severe-recovery evidence includes first progress, squad completion, longest stall, overlap depth/
pairs, spatial distribution, passive settling, work counters and tick/frame tails. These preparations
are injected separately from normal spawn/arrival behavior; preserve the fixture's complete run.

## Contact solver measurement

Count actual work, including repeated visits, stationary units, passive yielding and recovery.
Capture command duration and counter deltas before tick reset. Time complete ticks separately
from completed frames. Preserve command, route, replan and certification costs.

| Per-tick diagnostic | Count |
| --- | --- |
| collision_pair_check_count | Each evaluated disc relationship in goal/spawn allocation, prediction, fringe discovery, embedding, joint constraint admission/checking and certification. Cached normals still count. Scalar projection and sparse products add time only. |
| contact_candidate_count | Non-self local solver candidates including repeats and skipped same-component pairs. Excludes goal and spawn broadphase. |
| contact_coordination_work | Prediction pairs, fringe visits, member-direction evaluations, active-set checks, edge/endpoint and sparse product/dot visits |
| contact_component_count | Regions admitted for release or joint return |
| contact_blocked_component_count | Incompatible resting goals, no certified release or exhausted return directions. A missing certificate alone cannot prove physical impossibility. |
| movement_replan_count | Admitted stalled-path and anchor-route attempts, including reuse of shared fields |

Dense chains and coincident centers can have quadratic candidate counts. Bounded refinement
must still finish swept and static certification. Never truncate neighbors to meet a budget.
Report renderer, frames, ticks, p99, Real FPS, floor and goal for the sustained battle.
Keep its cadence at 100 frames per simulated second even with the 80 FPS floor.

## Visual inspection

The non-discovered [GUI scenarios](../../tests/gui_scenarios/crowd_congestion_gui.py) use the normal
OpenGL app and block until closed. From the repository root, run:

```powershell
.\.venv\Scripts\python -m pytest -n 0 -s tests/gui_scenarios/crowd_congestion_gui.py
```

Use `-k` to select a scenario; close its window to proceed to the next selected case.
Other modules in that directory cover large armies, behavior regressions, and rendering/battle.
Visual inspection complements automated progress/timing checks; a screenshot alone cannot prove
liveness, smoothness, or physical display FPS.
