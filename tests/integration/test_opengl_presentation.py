"""Renderer lifecycle, batching, feedback, and interpolation contracts."""

from __future__ import annotations

import gc
import os
from array import array
from collections.abc import Callable
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

import numpy as np
import pygame
import pytest
from tests.maps import placement, scenario_map
from tests.scout_scenario import head_on_scout_simulation

from airts.contracts.commands import MoveCommand
from airts.contracts.spatial import Point
from airts.presentation.app import AirtsApp
from airts.presentation.battle_compute import BattleCompute
from airts.presentation.gpu_shapes import SHAPE_FLOATS
from airts.presentation.metrics import PresentationMetrics
from airts.presentation.opengl_renderer import (
    OpenGLFrameBuilder,
    OpenGLRenderer,
    OpenGLRendererError,
)
from airts.presentation.palette import match_color
from airts.presentation.visuals.gpu import ENTITY_FLOATS, STYLE_ROWS, pack_entities
from airts.simulation import Simulation
from airts.world.map import GameMap, load_map_data
from airts.world.visibility import _visibility_words

DISPLAY_SIZE = (3840, 2160)
UNIT_COUNT = 1_000


@pytest.mark.performance
def test_compute_matches_exact_vision_and_stable_target_order_after_resize() -> None:
    renderer = OpenGLRenderer.from_standalone_context()
    try:
        if not renderer.supports_battle_compute:
            pytest.skip("OpenGL driver lacks battle compute extensions")
    finally:
        renderer.release()
    query = BattleCompute()
    try:
        # A closer ally, two enemies exactly at range, and an enemy outside it.
        # Exercise partial workgroups, both sides of a word, and buffer reuse.
        for n in (5, 4097, 7, 4097):
            rows = np.tile([129.5, 0.5, 1.0], (n, 1))
            rows[:5] = [
                [64.5, 5.5, 5],
                [67.5, 9.5, 0],
                [61.5, 1.5, 3],
                [64.5, 5.5, 4],
                [70, 5.5, 8],
            ]
            labels = np.zeros(n, dtype=np.int64)
            labels[:5] = [0, 2, 1, 3, 1]
            radii = np.full(n, -1.0)
            radii[0] = 5
            hostile = [[False] * 4 for _ in range(4)]
            hostile[0][1] = hostile[0][2] = True
            finish = query(130, 11, rows, labels, radii, hostile)
            with pytest.raises(RuntimeError, match="not been collected"):
                query(130, 11, rows, labels, radii, hostile)
            targets, masks = finish()
            assert targets[0] == 1 and (targets[1:] == -1).all()
            for group in range(4):
                expected = _visibility_words(rows[labels == group], 130, 11)
                np.testing.assert_array_equal(masks[group], expected)
            # Reuse the allocation with no shooters or visible enemy territory.
            labels.fill(0)
            radii.fill(-1)
            next_batch = query(130, 11, rows, labels, radii, hostile)
            with pytest.raises(RuntimeError, match="stale"):
                finish()
            targets, masks = next_batch()
            assert (targets == -1).all()
            assert not masks[1:].any()
    finally:
        query.close()


def _native_four_k_app(simulation: Simulation, entity_ids: tuple[str, ...]) -> AirtsApp:
    pygame.font.init()
    app = AirtsApp(simulation)
    app.resize_layout(DISPLAY_SIZE)
    app.ui.font = pygame.font.Font(None, round(24 * app.ui_scale))
    app.ui.small_font = pygame.font.Font(None, round(19 * app.ui_scale))
    app.selected_entities = set(entity_ids)
    return app


def test_wslg_opengl_prefers_wayland_unless_the_user_selected_a_video_driver(
    make_map: Callable[[int], GameMap],
) -> None:
    """Avoid WSLg's Xwayland GLX path while preserving explicit environment choices."""

    app = AirtsApp(Simulation(make_map(1)))
    with patch.dict(
        os.environ,
        {"WSL_DISTRO_NAME": "Ubuntu-24.04", "WAYLAND_DISPLAY": "wayland-0"},
        clear=True,
    ):
        app._configure_opengl_video_backend()
        assert os.environ["SDL_VIDEODRIVER"] == "wayland"

    with patch.dict(
        os.environ,
        {
            "WSL_DISTRO_NAME": "Ubuntu-24.04",
            "WAYLAND_DISPLAY": "wayland-0",
            "SDL_VIDEODRIVER": "x11",
        },
        clear=True,
    ):
        app._configure_opengl_video_backend()
        assert os.environ["SDL_VIDEODRIVER"] == "x11"


@pytest.mark.parametrize("compute", [False, True])
def test_default_runtime_submits_and_releases_the_opengl_renderer(
    make_map: Callable[[int], GameMap],
    compute: bool,
) -> None:
    """The normal app path must use OpenGL and release GPU objects before display shutdown."""

    app = AirtsApp(Simulation(make_map(1)))
    renderer = Mock(supports_battle_compute=compute)
    gc_thresholds = gc.get_threshold()
    gc_enabled = gc.isenabled()
    observed_thresholds = []
    renderer.render.side_effect = lambda *_: observed_thresholds.append(gc.get_threshold())
    clock = Mock()
    clock.tick.return_value = 0

    with (
        patch.object(app, "_configure_opengl_video_backend"),
        patch("airts.presentation.app.pygame.display.init"),
        patch("airts.presentation.app.pygame.font.init"),
        patch("airts.presentation.app.pygame.display.gl_set_attribute") as gl_set_attribute,
        patch("airts.presentation.app.pygame.display.set_mode", return_value=Mock()) as set_mode,
        patch("airts.presentation.app.OpenGLRenderer.from_active_context", return_value=renderer),
        patch("airts.presentation.app.BattleCompute") as query,
        patch("airts.presentation.app.pygame.display.set_caption"),
        patch("airts.presentation.app.pygame.font.Font", side_effect=(Mock(), Mock())),
        patch("airts.presentation.app.pygame.time.Clock", return_value=clock),
        patch("airts.presentation.app.pygame.event.get", return_value=()),
        patch("airts.presentation.app.pygame.event.clear"),
        patch("airts.presentation.app.pygame.font.quit"),
        patch("airts.presentation.app.pygame.display.quit"),
        patch("airts.presentation.app.pygame.quit"),
        patch("airts.presentation.app.pygame.display.flip") as flip,
        patch.object(app, "_draw") as software_draw,
    ):
        app.run(max_frames=1)

    set_mode.assert_called_once_with(app.WINDOW_SIZE, app.OPENGL_DISPLAY_FLAGS, vsync=0)
    flags = set_mode.call_args.args[1]
    assert flags & pygame.OPENGL
    assert flags & pygame.DOUBLEBUF
    assert flags & pygame.RESIZABLE
    assert not flags & pygame.SCALED
    assert gl_set_attribute.call_count == 4
    renderer.render.assert_called_once_with(app, app.WINDOW_SIZE)
    renderer.release.assert_called_once_with()
    assert query.call_count == query.return_value.close.call_count == int(compute)
    software_draw.assert_not_called()
    flip.assert_called_once_with()
    clock.tick.assert_called_once_with(1_000)
    assert app.FRAME_RATE_LIMIT == 1_000
    expected = (
        max(gc_thresholds[0], app.GC_ALLOCATION_THRESHOLD) if gc_thresholds[0] else 0,
        *gc_thresholds[1:],
    )
    assert observed_thresholds == [expected]
    assert gc.get_threshold() == gc_thresholds
    assert gc.isenabled() == gc_enabled


def test_opengl_context_failure_is_diagnostic_and_never_silently_falls_back(
    make_map: Callable[[int], GameMap],
) -> None:
    """Missing OpenGL capability is an actionable startup error, not hidden software rendering."""

    app = AirtsApp(Simulation(make_map(1)))
    gc_thresholds = gc.get_threshold()
    with (
        patch.object(app, "_configure_opengl_video_backend"),
        patch("airts.presentation.app.pygame.display.init"),
        patch("airts.presentation.app.pygame.font.init"),
        patch("airts.presentation.app.pygame.display.gl_set_attribute"),
        patch("airts.presentation.app.pygame.display.set_mode", return_value=Mock()),
        patch(
            "airts.presentation.app.OpenGLRenderer.from_active_context",
            side_effect=OpenGLRendererError("OpenGL 3.3 context failed"),
        ),
        patch("airts.presentation.app.pygame.event.clear"),
        patch("airts.presentation.app.pygame.font.quit"),
        patch("airts.presentation.app.pygame.display.quit"),
        patch("airts.presentation.app.pygame.quit"),
        patch("airts.presentation.app.pygame.display.flip") as flip,
        patch.object(app, "_draw") as software_draw,
    ):
        with pytest.raises(OpenGLRendererError, match="OpenGL 3.3 context failed"):
            app.run(max_frames=1)

    software_draw.assert_not_called()
    flip.assert_not_called()
    assert gc.get_threshold() == gc_thresholds


def test_standalone_opengl_context_uses_the_platform_backend_by_default() -> None:
    """Hardware verification must use WGL on Windows instead of forcing Linux EGL."""

    module = MagicMock()
    context = MagicMock()
    module.create_context.return_value = context

    with (
        patch("airts.presentation.opengl_renderer._load_moderngl", return_value=module),
        patch.object(OpenGLRenderer, "__init__", return_value=None) as initialize,
    ):
        renderer = OpenGLRenderer.from_standalone_context()

    module.create_context.assert_called_once_with(require=330, standalone=True)
    initialize.assert_called_once_with(module, context)
    assert isinstance(renderer, OpenGLRenderer)


def test_opengl_renderer_batches_scene_primitives_and_releases_gpu_resources() -> None:
    """A complete scene uses one instanced terrain draw, one entity draw, and bounded lines."""

    module = SimpleNamespace(
        BLEND=1,
        SRC_ALPHA=2,
        ONE_MINUS_SRC_ALPHA=3,
        TRIANGLE_STRIP=4,
        LINES=5,
        POINTS=8,
        LINEAR=6,
        NEAREST=7,
    )
    context = MagicMock()
    context.info = {
        "GL_VENDOR": "test vendor",
        "GL_RENDERER": "test renderer",
        "GL_VERSION": "3.3 test",
    }
    context.version_code = 330
    programs = [MagicMock() for _ in range(8)]
    uniforms: dict[str, SimpleNamespace] = {}
    programs[0].__getitem__.side_effect = lambda name: uniforms.setdefault(
        name, SimpleNamespace(value=None)
    )
    context.program.side_effect = programs
    buffers = [MagicMock() for _ in range(11)]
    context.buffer.side_effect = buffers
    vertex_arrays = [MagicMock() for _ in range(9)]
    context.vertex_array.side_effect = vertex_arrays
    texture = MagicMock()
    terrain_texture = MagicMock()
    sprite_texture = MagicMock()
    style_texture = MagicMock()
    context.texture.side_effect = (sprite_texture, style_texture, terrain_texture, texture)
    renderer = OpenGLRenderer(module, context)
    simulation, eastbound, westbound = head_on_scout_simulation()
    entity_ids = eastbound + westbound
    app = _native_four_k_app(simulation, entity_ids)
    app.resize_layout(app.WINDOW_SIZE)
    assert simulation.execute(MoveCommand(eastbound, Point(70.5, 30.5))).accepted
    assert simulation.execute(MoveCommand(westbound, Point(9.5, 30.5))).accepted

    app.render_alpha = 0.5
    with patch.object(app, "_draw_opengl_overlay"):
        frame = renderer.render(app, app.WINDOW_SIZE)
        renderer.render(app, app.WINDOW_SIZE)
    assert renderer.battlefield_frame == (frame.tick, 1.0)

    terrain_draw, shape_draw, line_draw, overlay_draw = vertex_arrays[:4]
    terrain_draw.render.assert_called_with(
        mode=module.TRIANGLE_STRIP,
        vertices=4,
        instances=frame.terrain_shape_count,
    )
    if frame.shape_count:
        shape_draw.render.assert_called_with(
            mode=module.TRIANGLE_STRIP,
            vertices=4,
            instances=frame.shape_count,
        )
    else:
        shape_draw.render.assert_not_called()
    line_draw.render.assert_called_with(
        mode=module.LINES,
        vertices=frame.line_vertex_count,
    )
    overlay_draw.render.assert_called_with(mode=module.TRIANGLE_STRIP, vertices=4)
    assert terrain_draw.render.call_count == 2
    assert shape_draw.render.call_count == (2 if frame.shape_count else 0)
    assert vertex_arrays[4].render.call_count == 8  # World, two contact groups, camera rectangle.
    assert line_draw.render.call_count == 2
    assert overlay_draw.render.call_count == 2
    assert buffers[1].write.call_count == 1
    assert buffers[2].write.call_count == bool(frame.shape_buffer)
    assert buffers[5].write.call_count == 1
    assert buffers[3].write.call_count == 1
    texture.write.assert_called_once()
    # Camera transforms change uniforms, preserving every terrain primitive and
    # its already-uploaded world-coordinate buffer.
    app.zoom_camera(4, app.canvas_rect.center)
    app.pan_camera(30, -20)
    with (
        patch.object(app, "_draw_opengl_overlay"),
        patch.object(app, "_draw_opengl_partial_overlay"),
    ):
        transformed = renderer.render(app, app.WINDOW_SIZE)
    assert transformed.terrain_buffer is frame.terrain_buffer
    assert transformed.terrain_count == frame.terrain_count
    assert buffers[1].write.call_count == 1
    assert buffers[2].write.call_count == bool(frame.shape_buffer)
    assert buffers[5].write.call_count == 1
    assert buffers[3].write.call_count == 1
    assert transformed.shape_buffer is frame.shape_buffer
    assert transformed.entity_buffer is frame.entity_buffer
    assert transformed.line_buffer is frame.line_buffer
    assert programs[0]["terrain_origin"].value == app.map_origin
    assert programs[0]["terrain_tile_size"].value == app.tile_size
    assert renderer.info["renderer"] == "test renderer"
    assert renderer.battlefield_frame == (frame.tick, 1.0)

    # An advancing world is never consulted by the worker-time draw path.
    # Every completed entity record and feedback buffer remains available.
    simulation.entities.clear()
    app.presentation_metrics = PresentationMetrics(battlefield_fps=4.0, simulation_tps=4.5)
    writes = texture.write.call_count
    renderer.refresh_metrics(app)
    renderer.refresh_metrics(app)
    assert texture.write.call_count == writes + 1
    assert texture.write.call_args.kwargs["viewport"][2:] == (
        app.left_panel_rect.right - 24,
        22,
    )
    assert renderer._feedback is not None
    with (
        patch.object(renderer._builder, "build", side_effect=AssertionError("live world read")),
        patch.object(
            renderer._feedback, "_build", side_effect=AssertionError("live feedback read")
        ),
    ):
        cached = renderer.render_cached(
            origin=app.map_origin,
            tile=app.tile_size,
            viewport=app.minimap.viewport_rect(app),
        )
    assert cached.entity_buffer is transformed.entity_buffer
    assert cached.unit_count == transformed.unit_count
    assert cached.building_count == transformed.building_count
    assert renderer.battlefield_frame == (frame.tick, 1.0)

    renderer.release()

    texture.release.assert_called_once_with()
    terrain_texture.release.assert_called_once_with()
    sprite_texture.release.assert_called_once_with()
    style_texture.release.assert_called_once_with()
    style_texture.write.assert_not_called()
    assert context.texture.call_count == 4
    assert all(resource.release.called for resource in (*vertex_arrays, *buffers, *programs))


def test_fps_sampling_does_not_invalidate_the_full_native_overlay(
    make_map: Callable[[int], GameMap],
) -> None:
    """Clock noise must not upload a 4K RGBA surface when no visible state changed."""

    app = _native_four_k_app(Simulation(make_map(1)), ("unit_01",))
    app.presentation_metrics = PresentationMetrics(battlefield_fps=96.0)
    initial_key = app._opengl_overlay_key()

    app.presentation_metrics = PresentationMetrics(battlefield_fps=104.0)

    assert app._opengl_overlay_key() == initial_key


def test_native_overlay_status_refreshes_in_bounded_tick_buckets() -> None:
    """CPU-rendered status text is coalesced while GPU world batches update every tick."""

    simulation = Simulation(
        scenario_map(
            "overlay_refresh",
            "Overlay Refresh",
            (4, 4),
            [placement("scout", "scout", 1.5, 1.5)],
        )
    )
    app = _native_four_k_app(simulation, ())
    initial_key = app._opengl_overlay_key()

    simulation.advance(AirtsApp.OPENGL_OVERLAY_REFRESH_TICKS - 1)
    assert app._opengl_overlay_key() == initial_key

    simulation.advance()
    assert app._opengl_overlay_key() != initial_key


def test_opengl_renderer_releases_partial_resources_when_initialization_fails() -> None:
    """A shader or vertex-array failure must not strand already-created GPU objects."""

    module = SimpleNamespace(
        BLEND=1,
        SRC_ALPHA=2,
        ONE_MINUS_SRC_ALPHA=3,
    )
    context = MagicMock()
    programs = [MagicMock() for _ in range(4)]
    context.program.side_effect = programs
    buffers = [MagicMock() for _ in range(5)]
    context.buffer.side_effect = buffers
    vertex_arrays = [MagicMock(), MagicMock()]
    context.vertex_array.side_effect = [
        *vertex_arrays,
        RuntimeError("vertex layout rejected"),
    ]

    with pytest.raises(OpenGLRendererError, match="failed to initialize OpenGL resources"):
        OpenGLRenderer(module, context)

    assert all(resource.release.called for resource in (*vertex_arrays, *buffers, *programs))
    context.release.assert_not_called()


def test_opengl_frame_contains_every_native_4k_scenario_element() -> None:
    """GPU submission must retain all units, buildings, terrain, selection, and routes."""

    simulation, eastbound, westbound = head_on_scout_simulation()
    entity_ids = eastbound + westbound
    app = _native_four_k_app(simulation, entity_ids)
    assert simulation.execute(MoveCommand(eastbound, Point(70.5, 30.5))).accepted
    assert simulation.execute(MoveCommand(westbound, Point(9.5, 30.5))).accepted

    frame = OpenGLFrameBuilder().build(app, DISPLAY_SIZE)

    assert frame.framebuffer_size == DISPLAY_SIZE
    assert frame.pixel_scale == 1.0
    assert frame.terrain_count == 80 * 60
    assert frame.unit_count == UNIT_COUNT
    assert frame.building_count == 4
    assert frame.selected_unit_count == UNIT_COUNT
    assert 1 <= frame.path_count <= AirtsApp.MAX_SELECTED_PATHS
    assert frame.entity_buffer
    assert frame.line_buffer


def test_opengl_normal_scene_preserves_full_health_bars_and_outer_selection_outline() -> None:
    """Small selections retain the detailed health and individual outline feedback."""

    simulation = Simulation(
        scenario_map(
            "opengl_detail_scene",
            "OpenGL Detail Scene",
            (12, 12),
            [
                placement("selected_scout", "scout", 3.5, 3.5),
                placement("enemy_scout", "scout", 7.5, 7.5, owner="enemy"),
                placement("factory", "factory", 8, 2),
            ],
        )
    )
    app = _native_four_k_app(simulation, ("selected_scout",))

    frame = OpenGLFrameBuilder().build(app, DISPLAY_SIZE)

    assert frame.unit_count == 2
    assert frame.building_count == 1
    assert frame.selected_unit_count == 1
    values = array("f")
    values.frombytes(frame.entity_buffer)
    records = [values[i : i + ENTITY_FLOATS] for i in range(0, len(values), ENTITY_FLOATS)]
    assert len(records) == 3
    assert len(frame.entity_buffer) == 3 * 48
    assert all(int(row[11]) & 4 == 0 for row in records)  # Show every health bar.
    assert sum(bool(int(row[11]) & 2) for row in records) == 1


@pytest.mark.parametrize("teams", [False, True], ids=["sandbox", "team-match"])
def test_large_enemy_selection_keeps_all_units_and_highlights_them(teams: bool) -> None:
    data = {
        "id": "enemy_highlights",
        "name": "Enemy highlights",
        "width": 32,
        "height": 32,
        "terrain": {"default": "grass"},
        "entities": [
            {
                "id": f"enemy_{i}",
                "kind": "scout",
                "owner": "enemy",
                "position": [1.5 + i % 16, 1.5 + i // 16],
            }
            for i in range(130)
        ]
        + [
            {"id": "player", "kind": "builder", "position": [30.5, 30.5]},
        ],
    }
    if teams:
        data["match_slots"] = [
            {"owner": "player", "controller": "player", "team": 1},
            {"owner": "enemy", "controller": "ai", "team": 2},
        ]
    app = AirtsApp(Simulation(load_map_data(data)))
    app.selected_entities = {f"enemy_{i}" for i in range(130)}
    packed, units, buildings, selected, _ = pack_entities(app)
    assert units == 131
    assert buildings == 0 and selected == 130
    values = array("f")
    values.frombytes(packed)
    base = match_color(app.simulation.game_map, "enemy") if teams else (218, 78, 78)
    expected = (*[component / 255 for component in base], 1)
    for i in range(130):
        code = int(values[i * ENTITY_FLOATS + 11])
        assert STYLE_ROWS[code >> 3][4:8] == pytest.approx(expected)
        assert code & 6 == 6  # Selected and in a large group.


def test_opengl_frame_batches_live_projectile_feedback_on_the_gpu() -> None:
    """OpenGL must not route active combat effects through the CPU overlay texture."""

    simulation = Simulation(
        scenario_map(
            "opengl_projectile_scene",
            "OpenGL Projectile Scene",
            (12, 12),
            [
                placement("player_scout", "scout", 3.5, 3.5),
                placement("enemy_scout", "scout", 6.5, 3.5, owner="enemy"),
            ],
        )
    )
    app = _native_four_k_app(simulation, ("player_scout",))
    builder = OpenGLFrameBuilder()
    initial = builder.build(app, DISPLAY_SIZE)

    simulation.advance()
    active_combat = builder.build(app, DISPLAY_SIZE)

    assert simulation.projectiles
    values = array("f")
    values.frombytes(active_combat.shape_buffer)
    filled_circles = [
        values[i : i + SHAPE_FLOATS]
        for i in range(0, len(values), SHAPE_FLOATS)
        if values[i + 18] == 1 and values[i + 17] > 0
    ]
    assert len(filled_circles) == 2 * len(simulation.projectiles)
    assert active_combat.line_vertex_count > initial.line_vertex_count


def test_gpu_interpolates_fixed_tick_motion_without_rebuilding_the_frame() -> None:
    """A 100+ FPS frontend must present distinct positions between 10 Hz simulation ticks."""

    simulation = Simulation(
        scenario_map(
            "gpu_interpolation",
            "GPU Interpolation",
            (20, 12),
            [placement("scout", "scout", 2.5, 5.5)],
        )
    )
    app = _native_four_k_app(simulation, ("scout",))
    assert simulation.execute(MoveCommand(("scout",), Point(17.5, 5.5))).accepted
    app._advance_presentation_tick()
    app.render_alpha = 0.5
    builder = OpenGLFrameBuilder()
    first = builder.build(app, DISPLAY_SIZE)
    second = builder.build(app, DISPLAY_SIZE)
    values = array("f")
    values.frombytes(first.entity_buffer)
    current_center = tuple(values[0:2])
    previous_center = tuple(values[2:4])

    assert first is second
    assert len(values) % ENTITY_FLOATS == 0
    assert current_center != previous_center
    midpoint = tuple(
        previous + (current - previous) * app.render_alpha
        for previous, current in zip(previous_center, current_center, strict=True)
    )
    assert midpoint != previous_center
    assert midpoint != current_center

    module = SimpleNamespace(
        BLEND=1,
        SRC_ALPHA=2,
        ONE_MINUS_SRC_ALPHA=3,
        TRIANGLE_STRIP=4,
        LINES=5,
        POINTS=8,
        LINEAR=6,
        NEAREST=7,
    )
    context = MagicMock()
    programs = [MagicMock() for _ in range(8)]
    uniforms = [{} for _ in programs]
    for program, program_uniforms in zip(programs, uniforms, strict=True):
        program.__getitem__.side_effect = lambda key, values=program_uniforms: values.setdefault(
            key, SimpleNamespace(value=None)
        )
    context.program.side_effect = programs
    context.buffer.side_effect = [MagicMock() for _ in range(11)]
    context.vertex_array.side_effect = [MagicMock() for _ in range(9)]
    context.texture.return_value = MagicMock()
    renderer = OpenGLRenderer(module, context)
    try:
        with patch.object(app, "_draw_opengl_overlay"):
            rendered = renderer.render(app, DISPLAY_SIZE)
            assert renderer.battlefield_frame == (rendered.tick, 0.5)
            app.render_alpha = 0.9
            rerendered = renderer.render(app, DISPLAY_SIZE)
            assert renderer.battlefield_frame == (rendered.tick, 0.9)
    finally:
        renderer.release()

    assert rendered is rerendered
    assert uniforms[0]["interpolation_alpha"].value == pytest.approx(0.9)


def test_immutable_projectile_traces_reuse_world_geometry_and_expire() -> None:
    simulation = Simulation(
        scenario_map(
            "trace_cache",
            "Trace cache",
            (12, 12),
            [
                placement("scout", "scout", 3.5, 3.5),
                placement("enemy", "scout", 6.5, 3.5, owner="enemy"),
            ],
        )
    )
    simulation.advance(4)
    assert simulation.projectile_traces
    app = _native_four_k_app(simulation, ())
    builder = OpenGLFrameBuilder()
    first = builder.build(app, DISPLAY_SIZE)
    cached = dict(builder._trace_buffers)
    assert cached
    app.inspected_entity_id = "scout"
    inspected = builder.build(app, DISPLAY_SIZE)
    assert inspected is not first
    assert inspected.line_buffer == first.line_buffer
    assert all(builder._trace_buffers[key] is value for key, value in cached.items())
    for entity in simulation.entities.values():
        entity.attack_cooldown = 1000
    expires = max(trace.expires_tick for trace in simulation.projectile_traces)
    simulation.advance(expires - simulation.tick + 1)
    assert not simulation.projectile_traces
    expired = builder.build(app, DISPLAY_SIZE)
    assert not builder._trace_buffers
    assert not expired.line_buffer
