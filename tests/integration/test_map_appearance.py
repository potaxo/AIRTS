"""Terrain detail, camera cache lifetime and shared hardware/software pixels."""

import pygame
import pytest
from tests.maps import placement, scenario_map

from airts.presentation.app import AirtsApp, InputMode
from airts.presentation.opengl_renderer import OpenGLRenderer
from airts.presentation.palette import TERRAIN_COLORS
from airts.presentation.ui import automations, menus, theme
from airts.presentation.visuals.terrain import DETAIL_SIDE, SHALLOWS, SHORE_COLOR, terrain_surface
from airts.simulation import Simulation
from airts.world.map import Terrain
from airts.world.skirmish import create_skirmish_map


def terrain_app() -> AirtsApp:
    return AirtsApp(
        Simulation(
            scenario_map(
                "terrain-appearance",
                "Terrain appearance",
                (24, 20),
                [placement("scout", "scout", 1.5, 1.5)],
                terrain={
                    "default": "grass",
                    "rectangles": [
                        [index * 4, 0, 4, 20, terrain.value]
                        for index, terrain in enumerate(Terrain)
                    ],
                },
            )
        )
    )


def set_tile(app: AirtsApp, tile: int) -> None:
    fit = min(app.canvas_rect.width / 24, app.canvas_rect.height / 20)
    app.camera.zoom = tile / fit


def test_terrain_detail_is_lazy_reused_and_reset_without_changing_world() -> None:
    app = terrain_app()
    app.resize_layout((1280, 720))
    renderer = app._software_renderer
    screen = pygame.Surface(app.window_size)
    screen.set_clip(app.canvas_rect)
    before = app.simulation.export_state()
    set_tile(app, 4)
    renderer.draw_map(app, screen)
    assert renderer._map_detail_surface is None
    base = renderer._map_surface
    set_tile(app, 16)
    renderer.draw_map(app, screen)
    detail = renderer._map_detail_surface
    assert detail is not None and detail.get_size() == (24 * DETAIL_SIDE, 20 * DETAIL_SIDE)
    viewport = renderer._scaled_map_surface
    renderer.draw_map(app, screen)
    assert renderer._scaled_map_surface is viewport
    for tile in (32, 4, 16):
        set_tile(app, tile)
        renderer.draw_map(app, screen)
        assert renderer._map_surface is base
        assert renderer._map_detail_surface is detail
        crop = renderer._scaled_map_surface
        assert crop is not None
        assert crop.get_width() <= app.canvas_rect.width + tile * 2
        assert crop.get_height() <= app.canvas_rect.height + tile * 2
    assert app.simulation.export_state() == before
    renderer.reset_map()
    assert renderer._map_surface is renderer._map_detail_surface is None


def test_water_banks_follow_real_neighbors_and_keep_cell_centers() -> None:
    app = terrain_app()
    game_map = app.simulation.game_map
    image = terrain_surface(game_map, detailed=True)
    water_x = list(Terrain).index(Terrain.WATER) * 4
    assert tuple(image.get_at((water_x * 8, 2 * 8 + 3))[:3]) == SHORE_COLOR
    assert tuple(image.get_at(((water_x + 4) * 8 - 1, 2 * 8 + 3))[:3]) == SHORE_COLOR
    assert tuple(image.get_at(((water_x + 1) * 8, 2 * 8 + 3))[:3]) != SHORE_COLOR
    for y, row in enumerate(game_map.terrain):
        for x, terrain in enumerate(row):
            assert tuple(image.get_at((x * 8 + 4, y * 8 + 4))[:3]) == TERRAIN_COLORS[terrain]


def test_overview_preserves_water_and_shows_material_variation() -> None:
    game_map = terrain_app().simulation.game_map
    image = terrain_surface(game_map, detailed=False)
    water_x = list(Terrain).index(Terrain.WATER) * 4
    assert image.get_at((water_x, 2))[:3] == SHALLOWS
    for index, terrain in enumerate(Terrain):
        samples = {
            image.get_at((index * 4 + dx, y))[:3] for dx in range(4) for y in range(game_map.height)
        }
        assert len(samples) > 1, terrain
        assert TERRAIN_COLORS[terrain] in samples


@pytest.mark.parametrize("size", [(760, 520), (1280, 720), (3840, 2160)])
def test_lobby_and_battle_controls_fit_and_route_clicks(size: tuple[int, int]) -> None:
    pygame.font.init()
    try:
        app = AirtsApp(Simulation(create_skirmish_map()), show_lobby=True)
        app.resize_layout(size)
        app._set_fonts()
        screen = pygame.Surface(size, pygame.SRCALPHA)
        lobby = app.lobby
        assert lobby is not None
        for action in ("configure", "start"):
            app._draw_interface(screen)
            assert all(screen.get_rect().contains(r) for r, _, _ in lobby.buttons)
            button = next(r for r, key, _ in lobby.buttons if key == action)
            lobby.click(app, button.center)
        assert app.lobby is None
        app.selected_entities = {"a_scout"}
        app._selection_changed()
        app._draw_interface(screen)
        roster = automations.roster_rect(app)
        assert app.left_panel_rect.contains(roster)
        assert roster.top >= app.automation_panel.content_bottom
        assert all(not r.colliderect(roster) for r, _ in app._command_buttons)
        tools = [r for r, key in app._command_buttons if key.startswith("mode:")]
        assert len(tools) == 4
        before = app.simulation.export_state()
        for rect, mode in zip(
            tools,
            (InputMode.SELECT, InputMode.LINE, InputMode.RECTANGLE, InputMode.FREEHAND),
            strict=True,
        ):
            assert app.command_bar_rect.contains(rect)
            app._handle_mouse_down(1, rect.center)
            assert app.mode is mode
            app._draw_interface(screen)
            assert screen.get_at((rect.x + 2, rect.bottom - 1))[:3] == theme.ACCENT
        app.help_open = True
        app._handle_mouse_down(1, menus.help_rect(app).center)
        assert not app.help_open
        assert not app.freehand_points
        assert app.simulation.export_state() == before
    finally:
        pygame.font.quit()


@pytest.mark.performance
def test_native_terrain_detail_matches_software_through_zoom_without_reupload() -> None:
    """Full material/variant/shore readback catches drift between CPU and GLSL patterns."""
    pygame.font.init()
    app = terrain_app()
    app.resize_layout((1280, 720))
    app.ui.font = pygame.font.Font(None, 22)
    app.ui.small_font = pygame.font.Font(None, 16)
    source = terrain_surface(app.simulation.game_map, detailed=True)
    overview = terrain_surface(app.simulation.game_map, detailed=False)
    before = app.simulation.export_state()
    renderer = OpenGLRenderer.from_standalone_context()
    target = renderer.create_offscreen_target(app.window_size)
    texture = None
    try:
        for tile in (16, 4, 16):
            set_tile(app, tile)
            frame = renderer.render(app, app.window_size, framebuffer=target.framebuffer)
            renderer.finish()
            if texture is None:
                texture = frame.terrain_pixels
            assert frame.terrain_pixels is texture
            image = pygame.image.frombytes(
                target.framebuffer.read(components=3), app.window_size, "RGB", True
            )
            origin_x, origin_y = app.map_origin
            for y, row in enumerate(app.simulation.game_map.terrain):
                for x, _terrain in enumerate(row):
                    if x < 3 and y < 3:
                        continue  # The map's initial scout and its health bar overlay terrain.
                    for py in range(8) if tile == 16 else (4,):
                        for px in range(8) if tile == 16 else (4,):
                            sx = int(origin_x + (x + (px + 0.5) / 8) * tile)
                            sy = int(origin_y + (y + (py + 0.5) / 8) * tile)
                            # Eight-cell grid primitives intentionally overlay detail.
                            if (
                                min(
                                    abs(sx + 0.5 - (origin_x + grid * tile))
                                    for grid in (0, 8, 16, 24)
                                )
                                < 1.5
                            ):
                                continue
                            if (
                                min(abs(sy + 0.5 - (origin_y + grid * tile)) for grid in (0, 8, 16))
                                < 1.5
                            ):
                                continue
                            expected = (
                                tuple(source.get_at((x * 8 + px, y * 8 + py))[:3])
                                if tile == 16
                                else tuple(overview.get_at((x, y))[:3])
                            )
                            assert tuple(image.get_at((sx, sy))[:3]) == expected, (
                                tile,
                                x,
                                y,
                                px,
                                py,
                            )
        assert app.simulation.export_state() == before
    finally:
        target.release()
        renderer.release()
