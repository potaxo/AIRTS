"""Menus interface reads a scoped view and emits clickable actions."""

from __future__ import annotations

from typing import Protocol

import pygame

from airts.presentation.metrics import PresentationMetrics
from airts.presentation.ui import theme
from airts.presentation.ui.drawing import UiPainter
from airts.simulation import Simulation

_SETTINGS_HEIGHT = 308
_SETTINGS_WIDTH = 360


def _settings_rect(view: MenusView) -> pygame.Rect:
    panel = pygame.Rect(0, 0, _SETTINGS_WIDTH, _SETTINGS_HEIGHT)
    panel.bottomright = (view.command_bar_rect.right - 10, view.command_bar_rect.top - 8)
    panel.clamp_ip(pygame.Rect((0, 0), view.window_size))
    return panel


class MenusView(Protocol):
    _settings_buttons: list[tuple[pygame.Rect, str]]
    canvas_rect: pygame.Rect
    command_bar_rect: pygame.Rect
    presentation_metrics: PresentationMetrics
    ui: UiPainter
    window_size: tuple[int, int]
    developer_settings_open: bool
    show_ai_income: bool
    game_speed: float
    paused: bool

    @property
    def ai_income_multiplier(self) -> int: ...

    @property
    def developer_mode(self) -> bool: ...


def draw_performance_metrics(view: MenusView, screen: pygame.Surface) -> pygame.Rect:
    panel = _settings_rect(view)
    x, y = panel.x + 16, panel.y + 91
    region = pygame.Rect(x, y, panel.width - 32, 80)
    screen.fill(theme.TRACK, region)
    metrics = view.presentation_metrics
    view.ui.small_text(
        screen,
        f"Frame p95 {metrics.frame_p95_ms:5.1f} ms  Present {metrics.present_p95_ms:5.1f} ms",
        (x, y),
        theme.MUTED,
    )
    view.ui.small_text(
        screen,
        f"Render {metrics.render_p95_ms:5.1f} ms  Sim {metrics.simulation_p95_ms:5.1f} ms",
        (x, y + 20),
        theme.MUTED,
    )
    real_fps = "--" if view.paused else f"{metrics.battlefield_fps:.0f}"
    view.ui.small_text(
        screen,
        f"Real FPS {real_fps}  Submit FPS {metrics.submit_fps:.0f}",
        (x, y + 40),
        theme.SUCCESS,
    )
    tps = metrics.simulation_tps
    speed = (
        "Paused"
        if view.paused
        else f"World {tps:.1f} TPS ({tps / Simulation.TICKS_PER_SECOND:.0%} of 1x)"
    )
    view.ui.small_text(screen, speed, (x, y + 60), theme.MUTED)
    return region


def draw_settings(view: MenusView, screen: pygame.Surface) -> None:
    if view.developer_settings_open:
        draw_developer_settings(view, screen)
        return
    panel = _settings_rect(view)
    x, y = panel.topleft
    view._settings_buttons.clear()
    theme.panel(screen, panel)
    view.ui.text(
        screen,
        f"Resolution   {view.window_size[0]} x {view.window_size[1]}",
        (x + 14, y + 9),
        theme.TEXT,
    )
    lower = pygame.Rect(x + 10, y + 46, 166, 30)
    higher = lower.move(174, 0)
    theme.frame(screen, pygame.Rect(x + 10, y + 84, 340, 94), theme.TRACK)
    view.ui.button(screen, lower, "Lower")
    view.ui.button(screen, higher, "Higher")
    view._settings_buttons.extend(((lower, "resolution_lower"), (higher, "resolution_higher")))
    draw_performance_metrics(view, screen)
    y += 188
    for action, label in (
        ("developer_settings", "Developer settings >"),
        ("saves", "Save manager"),
        ("new", "New game"),
    ):
        rectangle = pygame.Rect(x + 10, y, 340, 32)
        view.ui.button(screen, rectangle, label)
        view._settings_buttons.append((rectangle, action))
        y += 38


def draw_developer_settings(view: MenusView, screen: pygame.Surface) -> None:
    panel = _settings_rect(view).inflate(-24, -24)
    x, y = panel.topleft
    theme.panel(screen, panel)
    view._settings_buttons.clear()
    view.ui.text(screen, "Developer settings", (x + 12, y + 8), theme.TEXT)
    toggle = pygame.Rect(x + 8, y + 36, 320, 26)
    state = "ON" if view.developer_mode else "OFF"
    view.ui.button(screen, toggle, f"Player resource bonus: {state}", active=view.developer_mode)
    view._settings_buttons.append((toggle, "developer_mode"))
    view.ui.small_text(
        screen, "+2000 player resources / game second", (x + 12, y + 66), theme.MUTED
    )
    view.ui.small_text(screen, "Game speed", (x + 12, y + 88), theme.TEXT)
    for index, speed in enumerate((0.5, 1, 2, 4)):
        rectangle = pygame.Rect(x + 8 + index * 82, y + 108, 74, 26)
        view.ui.button(screen, rectangle, f"{speed:g}x", active=view.game_speed == speed)
        view._settings_buttons.append((rectangle, f"speed:{speed:g}"))
    ai_toggle = pygame.Rect(x + 8, y + 144, 320, 28)
    boosted = view.ai_income_multiplier == 5
    view.ui.button(screen, ai_toggle, f"AI income 5x: {'ON' if boosted else 'OFF'}", active=boosted)
    view._settings_buttons.append((ai_toggle, "ai_income"))
    view.ui.small_text(
        screen, "All AI building income; OFF restores 1x", (x + 12, y + 176), theme.MUTED
    )
    observe = pygame.Rect(x + 8, y + 204, 320, 26)
    view.ui.button(
        screen,
        observe,
        f"Show AI income: {'ON' if view.show_ai_income else 'OFF'}",
        active=view.show_ai_income,
    )
    view._settings_buttons.append((observe, "show_ai_income"))
    back = pygame.Rect(x + 8, y + 240, 320, 26)
    view.ui.button(screen, back, "< Back to settings")
    view._settings_buttons.append((back, "settings_back"))


def help_rect(view: MenusView) -> pygame.Rect:
    rectangle = pygame.Rect(0, 0, 552, 410)
    rectangle.center = view.canvas_rect.center
    rectangle.clamp_ip(pygame.Rect((0, 0), view.window_size))
    return rectangle


def draw_help(view: MenusView, screen: pygame.Surface) -> None:
    rectangle = help_rect(view)
    theme.panel(screen, rectangle)
    x, y = rectangle.x + 16, rectangle.y
    view.ui.text(screen, "Controls", (x, y + 9), theme.TEXT)
    view.ui.small_text(screen, "Click to close", (rectangle.right - 159, y + 11), theme.ACCENT)
    rows = (
        ("1   2   3   4", "Select, line, rectangle, freehand"),
        ("WASD  /  Middle drag", "Pan the camera"),
        ("Wheel  /  Minimap", "Zoom  /  Click or drag to center"),
        ("Right-click", "Move, gather, attack or finish a line"),
        ("Shift + Right-click", "Queue a move"),
        ("Shift + Click or drag", "Add to the selection"),
        ("Keep formation", "Toggle strict move and attack formation"),
        ("T  /  Y  /  R", "Patrol  /  Defend  /  Repair"),
        ("X  /  H  /  Space", "Stop  /  Hold  /  Pause"),
        ("N  /  E  /  U", "Name  /  Edit  /  Retarget"),
        ("[   ]", "Change priority"),
        ("Selection panel", "Choose a type to see its actions"),
    )
    for index, (keys, action) in enumerate(rows):
        top = y + 48 + index * 29
        if index % 2 == 0:
            screen.fill(theme.TRACK, (x - 5, top, rectangle.width - 22, 29))
        view.ui.small_text(screen, keys, (x, top + 6), theme.CYAN)
        view.ui.small_text(
            screen,
            action,
            (x + 172, top + 6),
            theme.MUTED,
        )
