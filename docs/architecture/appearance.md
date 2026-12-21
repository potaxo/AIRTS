# Battle appearance, terrain and interface

This document owns battle art, terrain detail, interface styling, authoring and visual facing. The
[performance contract](../milestones/performance.md#fps-and-rendering) owns batching,
frame staging, latency and workload gates.

## Ownership and files

- [world/units](../../src/airts/world/units/catalog.py) owns gameplay profiles, collision, mass,
  prices and production relationships. It imports no presentation or image code.
- [visuals/catalog.py](../../src/airts/presentation/visuals/catalog.py) explicitly maps every
  entity kind to its body/optional weapon PNG, displayed size in world units and optional work-tool
  port relative to the centered source image. A drawing's
  size does not alter footprint, movement, collision radius or mass.
- [data/sprites](../../src/airts/data/sprites) contains shipped art, grouped as
  `units/<kind>/body.png`, `units/<kind>/weapon.png` and `buildings/<kind>/...`.
  These are canonical game resources, not experiment outputs. `pyproject.toml` includes them
  in packages; the existing Windows package job collects AIRTS data.
- [visuals/assets.py](../../src/airts/presentation/visuals/assets.py) loads and validates packaged
  resources, makes the atlas and owns bounded software variants. Missing or invalid images
  fail with their resource name; no silent replacement circles are drawn.
- [visuals/facing.py](../../src/airts/presentation/visuals/facing.py) owns display-only facing;
  [visuals/gpu.py](../../src/airts/presentation/visuals/gpu.py) encodes sprite instances through
  its compact [native batch writer](../../src/native/render.cpp). [GPU shapes](../../src/airts/presentation/gpu_shapes.py) defines
  the separate terrain and feedback shape layout.
- [visuals/terrain.py](../../src/airts/presentation/visuals/terrain.py) owns deterministic material
  patterns, water banks, software detail sources and the matching GLSL functions.
- [ui/theme.py](../../src/airts/presentation/ui/theme.py) owns semantic interface colors and pixel
  frames. [ui/drawing.py](../../src/airts/presentation/ui/drawing.py) paints shared buttons and text;
  scoped panels own layout and actions.

The tactical overview fixed at the top of the right sidebar belongs to
[ui/minimap.py](../../src/airts/presentation/ui/minimap.py). It uses the terrain palette, team-colored
unit dots/building squares, gold resource rings, selected-contact outlines and a pale camera frame.
The aspect-correct map has only a thin border, without title/help bars or letterboxing.
It stays outside the battlefield, above the compact, independently scrollable selection details.
It follows the current full-visibility battlefield;
it introduces no observation history or fog rules. README owns its camera controls.

## Shared style

The battlefield uses sage grass, warm gravel roads, blue water, stone and timber decks.
Both renderers use deterministic 8 × 8 material patterns in world coordinates. Below eight
screen pixels per cell a pattern spans eight cells per axis, with blue shallows marking the
water boundary. At higher zoom each cell contains one pattern, with a one-sample bank inside
water and the central four samples in the reference palette color. Grid lines darken the
underlying terrain. Site rings have red edges and gold centers. Building selection brackets
sit three screen pixels outside the footprint, keeping health and production tracks clear.

The opening uses a cached, code-drawn [river valley](../../src/airts/presentation/ui/landscape.py).
The lobby and battle panels share dark blue-gray frames, light text, cyan navigation cues,
amber active controls and green resources. The match roster stays below the task list, clear
of all starting positions. Text uses antialiasing. Buttons emit their drawn hit rectangles.
Selection, construction and production icons reuse the north-facing sprite composites in
a bounded cache with per-kind colors. These icons identify types, while battlefield tints
show ownership. The selection rail also displays aggregate health.

Selected direct orders show a connected sequence: red attack segments, white gathering/movement
segments and green repair segments. Active and queued target segments follow the referenced
entity's current position. Both renderers share the same read-only geometry and retain the
representative-unit limit for large selections; displaying a queue performs no pathfinding.

Change terrain/entity/team colors in [palette.py](../../src/airts/presentation/palette.py), material
patterns in `visuals/terrain.py` and panel/button/text roles in `ui/theme.py`. This separation keeps
appearance out of gameplay profiles. Terrain and chrome use code-native drawing with existing
dependencies.

Artillery feedback uses shared [projectile effects](../../src/airts/presentation/projectile_effects.py)
in both backends: a larger orange shell with a pale rim follows a display-only parabolic arc above
its ground shadow. Impact shows a 0.3-second full damage-radius outline, expanding shockwave,
central flash and radial embers, even when no enemy is hit. Radius follows the combat profile;
expiry follows the saved trace and freezes with simulation pause. Ordinary projectiles keep their
small fixed-pixel cores. OpenGL packs these effects into existing world shape batches.

## Art conventions

Each source is a 64x64 RGBA PNG, facing north, with its rotation pivot at the exact image center.
Transparent pixels have alpha 0 and opaque pixels 255; soft alpha is rejected. The neutral
material ramp is tinted by the shared entity/team palette at display time. Black is reserved
for software transparency; shipped palette colors keep all opaque material pixels nonblack.

Scouts have narrow wheeled hulls, light tanks narrow tracks, heavy tanks wide reinforced hulls,
builders an asymmetric claw and heavy artillery a long barrel/rear stabilizers. Light artillery
uses a compact open cradle and a long slim barrel; tank destroyers have a wedge hull and long narrow cannon.
Heavy artillery has a visibly thicker barrel and broad muzzle brake. Both artillery barrels extend
into the sprite tile's forward transparent margin; hull images, display sizes, collision radii,
footprints and mass stay independent of this visual overhang. Turret pedestals,
factory bays, repair crosses, command antennas, extractor plumbing and synthesis cores provide
building silhouettes. Armor highlights, corner bolts, vents and warning stripes are authored
in the offline generator. Vehicle/turret weapons have separate centered layers. Display sizes preserve
a smaller scout/light tank and a broader heavy tank without imposing different grid occupancies.
Health bars sit above visual extents rather than inside large building roofs.
Active unit production and building upgrades show blue progress tracks below the building's
visual extent in both renderers, independent of selection. Each track follows the current item;
queued/preempted items do not replace it and completed work waiting for spawn space stays full.
Production rows and upgrade controls use the same blue feedback. When several selected producers
work on the same kind, its row shows the least advanced current item. Tracks disappear on completion
or cancellation; paused work retains its progress.

Authoring is offline and uses the existing Pygame dependency:

```powershell
.\.venv\Scripts\python tools/art/generate_sprites.py
.\.venv\Scripts\python tools/art/generate_sprites.py --check
```

The generator owns deterministic source shapes; edit it when changing authored pixels, then
regenerate the PNGs. Edit the appearance catalog for resource bindings/display sizes and the
palette for entity/team colors. The runtime imports no generator and writes no images.
Adding a kind requires its gameplay definition and explicit appearance binding; coverage tests
identify missing bindings. New art can replace these files while respecting the image contract.

## Facing and lifecycle

Headings are clockwise radians from north in positive-Y-down map coordinates. Body heading follows
voluntary path movement, including its final step; a parked body's collision displacement does not
rotate it. Stopping retains the last heading. Armed mobile weapons aim at their current target;
fixed turret bodies remain still while their weapons turn. With no target an aligned weapon follows
its body; an independently aimed weapon returns toward it.

Builders turn their integrated claw and body toward the building they are actively repairing or
constructing in range. Both renderers use the same read-only
[work connections](../../src/airts/presentation/visuals/work.py) for facing and green beams.
Builder beams start at the claw opening, following the displayed rotation and minimum sprite size;
stationary repair sources retain their center origin. OpenGL interpolates the tool port with the
sprite using cached endpoints, so turning and camera changes do not rebuild beam geometry each
frame. Completion, removal or cancellation clears the beam and retains the current idle heading.

Visual turning is bounded per simulation tick, uses the shortest angular arc and retains adjacent
unwrapped endpoints for GPU interpolation. Facing records are reused, synchronize once per changed
tick/command/membership and prune removed entities. App load/reset discards history and initializes
from current path/target; otherwise idle facing starts north. Facing is not an authoritative save
field, changes no gameplay or events, and is not guaranteed to retain an idle direction after load.

## Render resource policy

Sources load once into bounded caches. One RGBA atlas includes body/weapon layers and derived
aligned composites; aligned parts share one draw record without losing either image. The atlas
and a floating-point style table upload once per GPU context and release with that renderer.
The vertex shader uses a style code to fetch dimensions, colors and sprite IDs. Position,
headings, health, progress and the flagged style code occupy 48 bytes per entity.
Camera changes are uniforms and reuse world buffers. The geometry shader interpolates
positions and angles and expands each entity into visible quads. Pixel sampling
is nearest and does not bleed between atlas tiles.

Software uses 32 heading bins and a 512-entry LRU for scale/tint/rotation variants. Variants use
the target's RGB format and binary transparency/RLE, avoiding per-entity RGBA conversion during
scene drawing. Software renders cached scene transforms at tick boundaries; the default GPU
backend provides continuous angle interpolation. Neither renderer changes simulation state.

GPU terrain keeps the one-RGB-texel-per-cell map upload, uses procedural material detail in the
existing world rectangle and samples neighbors for water banks and shallows. No extra texture or
per-frame world geometry is introduced. Software retains a coarse cell map and lazily builds one
fixed-resolution eight-pixels-per-cell detail surface (18.75 MiB in its RGB surface storage for
a 320x320 map). Zoom scales only visible crops; map reset releases both sources. Detail and UI
pixels are covered by [map appearance integration](../../tests/integration/test_map_appearance.py),
including native readback across all materials/variants/shorelines and zoom-time texture reuse.

Source/atlas/cache and angle tests live in [visual assets](../../tests/unit/test_visual_assets.py).
[Visual integration](../../tests/integration/test_unit_visuals.py) covers movement, passive pushes,
independent aiming, scene staging and native texture/rotation pixel readback.
