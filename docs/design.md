# AIRTS design

AIRTS is a Windows RTS with human-supervised automation. Players issue orders and can inspect,
interrupt and correct automated tasks. The default skirmish uses a mirrored 320 × 320 river map,
four configurable slots and rule-based opponents. The sandbox remains available.

## Product priorities

Prioritize responsive single-player controls, smooth presentation, safe simulation and reliable
saves. Measure representative battles, including late-game saves. Research is secondary.

## Invariants

- `airts.Simulation` is the public facade. One writer commits complete ticks at 10 Hz in game time.
- Players, automation and opponents use the same validated commands. Reject unauthorized actions.
  Preserve identity, resource accounting, control precedence and collision safety.
- Keep the headless core independent of rendering and providers. Presentation reads committed
  state. It cannot change gameplay through interpolation, camera motion or frame rate.
- Restore current saves with coherent world state and ongoing intent. Retain useful replay
  diagnostics. Exact trajectories across implementations, machines or worker counts may differ.

## Document owners

Read the relevant contract. Code owns implementation choices. Tests own executable examples.

| Question | Owner |
| --- | --- |
| Setup, controls, packaging | [README](../README.md) and [dependencies](../pyproject.toml) |
| Contributor workflow and validation | [AGENTS](../AGENTS.md) |
| Boundaries, native code, test ownership | [Engineering](architecture/engineering.md) |
| Orders, automation, resources, construction, UI | [Runtime](milestones/runtime.md) |
| Routes, collisions, combat, repair | [Movement](milestones/movement.md) |
| Teams, AI and results | [Opponents](milestones/opponents.md) |
| Formats, restoration and diagnostics | [Persistence](milestones/persistence.md) |
| Real-save benchmarks, FPS and acceptance | [Performance](milestones/performance.md) |
| Sprites, terrain and interface style | [Appearance](architecture/appearance.md) |
| Optional research and deferred work | [Roadmap](roadmap.md) |
