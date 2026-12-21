"""Opening cover and four-slot setup; configuration cannot change during a match."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pygame

from airts.presentation.palette import TEAM_COLORS
from airts.presentation.ui import theme
from airts.presentation.ui.landscape import valley
from airts.world.skirmish import DEFAULT_SETUP

if TYPE_CHECKING:
    from airts.presentation.app import AirtsApp


class Lobby:
    def __init__(self) -> None:
        self.page = "cover"
        self.setup = list(DEFAULT_SETUP)
        self.buttons: list[tuple[pygame.Rect, str, int]] = []

    def draw(self, app: AirtsApp, screen: pygame.Surface) -> None:
        width, height = screen.get_size()
        scale = min(width / 1160, height / 710)
        art_width = min(width, round(height * 1.85))
        art_height = max(round(art_width * 320 / 512), min(height, round(art_width * 0.7)))
        screen.fill(theme.BACKGROUND)
        screen.blit(
            pygame.transform.scale(valley(), (art_width, art_height)),
            (width - art_width, (height - art_height) // 2),
        )
        self.buttons.clear()
        if self.page == "cover":
            self._cover(app, screen, scale)
            return
        scale = max(1, min(1.6, scale))
        w, h = round(620 * scale), round(484 * scale)
        panel = pygame.Rect((width - w) // 2, (height - h) // 2, w, h)
        theme.panel(screen, panel)
        x, y = panel.x + 24, panel.y
        app.ui.text(screen, "Four Corners River", (x, y + 9), theme.TEXT)
        app.ui.small_text(
            screen,
            "320 x 320    /    Symmetric map    /    No fog of war",
            (x, y + round(55 * scale)),
            theme.CYAN,
        )
        app.ui.small_text(
            screen,
            "Click to cycle controllers and teams. Choose one human player.",
            (x, y + round(79 * scale)),
            theme.MUTED,
        )
        col = (w - 48) // 3
        for i, label in enumerate(("START POSITION", "CONTROLLER", "ALLIANCE")):
            app.ui.small_text(screen, label, (x + i * col, y + round(118 * scale)), theme.MUTED)
        for index, ((role, team), location) in enumerate(
            zip(self.setup, ("Bottom left", "Top right", "Top left", "Bottom right"), strict=True)
        ):
            row_y = y + round((144 + index * 49) * scale)
            controller = pygame.Rect(x + col, row_y, col - 12, round(36 * scale))
            alliance = controller.move(col, 0)
            color = theme.MUTED if role == "closed" else TEAM_COLORS[team]
            screen.fill(color, (x, row_y, 4, controller.height))
            app.ui.text(screen, "ABCD"[index], (x + 15, row_y + round(9 * scale)), color)
            app.ui.small_text(screen, location, (x + 44, row_y + round(10 * scale)), theme.TEXT)
            app.ui.button(
                screen, controller, "AI" if role == "ai" else role.title(), active=role == "player"
            )
            app.ui.button(screen, alliance, f"Team {team}")
            pygame.draw.circle(screen, color, (alliance.x + 16, alliance.centery), 5)
            self.buttons.extend(((controller, "controller", index), (alliance, "team", index)))
        self._draw_debug_option(app, screen, x, y + round(346 * scale), w - 48)
        back = pygame.Rect(x, y + round(393 * scale), col - 12, round(40 * scale))
        begin = pygame.Rect(x + col, back.y, col * 2 - 12, back.height)
        app.ui.button(screen, back, "Back")
        self._primary(app, screen, begin, "Begin match")
        self.buttons.extend(((back, "back", 0), (begin, "start", 0)))
        app.ui.small_text(
            screen,
            app.ui.fit_small_text(app.notice, w - 48),
            (x, y + round(449 * scale)),
            theme.ACCENT,
        )

    def _cover(self, app: AirtsApp, screen: pygame.Surface, scale: float) -> None:
        x = round(screen.get_width() * 0.078)
        y = screen.get_height() // 2 - round(184 * scale)
        w = round(342 * scale)
        theme.insignia(screen, x, y)
        app.ui.small_text(
            screen, "F O U R   C O R N E R S   /   R I V E R", (x + 30, y + 1), theme.ACCENT
        )
        title = pygame.font.Font(None, round(145 * scale)).render("AIRTS", True, theme.TEXT)
        title = pygame.transform.smoothscale(title, (w, round(118 * scale)))
        screen.blit(title, (x, y + round(35 * scale)))
        line_y = y + round(145 * scale)
        screen.fill(theme.ACCENT, (x, line_y, w // 5, 3))
        screen.fill(theme.EDGE, (x + w // 5 + 5, line_y, w - w // 5 - 5, 3))
        app.ui.small_text(
            screen,
            "Build your base. Control the crossings.",
            (x, line_y + round(19 * scale)),
            theme.MUTED,
        )
        start = pygame.Rect(x, y + round(223 * scale), w, round(49 * scale))
        load = start.move(0, round(60 * scale))
        self._primary(app, screen, start, "Start game")
        theme.frame(screen, load, theme.BUTTON)
        self._label(app, screen, load, "Load saved game", theme.TEXT)
        self.buttons.extend(((start, "configure", 0), (load, "saves", 0)))
        self._draw_debug_option(app, screen, x, load.bottom + round(18 * scale), w)

    def _primary(
        self, app: AirtsApp, screen: pygame.Surface, rect: pygame.Rect, label: str
    ) -> None:
        screen.fill(theme.ACCENT, rect)
        self._label(app, screen, rect, label, theme.BACKGROUND)
        x, y = rect.right - 24, rect.centery
        pygame.draw.lines(
            screen, theme.BACKGROUND, False, [(x - 5, y - 6), (x + 1, y), (x - 5, y + 6)], 3
        )

    @staticmethod
    def _label(
        app: AirtsApp,
        screen: pygame.Surface,
        rect: pygame.Rect,
        label: str,
        color: tuple[int, int, int],
    ) -> None:
        assert app.ui.font is not None
        font = (
            pygame.font.Font(None, round(rect.height * 0.48)) if rect.height > 62 else app.ui.font
        )
        image = font.render(label, True, color)
        screen.blit(
            image, (rect.x + max(16, rect.height // 3), rect.centery - image.get_height() // 2)
        )

    def _draw_debug_option(
        self, app: AirtsApp, screen: pygame.Surface, x: int, y: int, width: int
    ) -> None:
        rectangle = pygame.Rect(x, y, width, 30)
        box = pygame.Rect(x, y + 5, 20, 20)
        theme.frame(screen, box, theme.TRACK)
        if app.debug_mode:
            pygame.draw.lines(
                screen,
                theme.SUCCESS,
                False,
                [(x + 4, y + 14), (x + 9, y + 19), (x + 16, y + 10)],
                3,
            )
        app.ui.small_text(screen, "Debug mode (record full history)", (x + 30, y + 7), theme.MUTED)
        self.buttons.append((rectangle, "debug", 0))

    def click(self, app: AirtsApp, position: tuple[int, int]) -> None:
        for rectangle, action, index in self.buttons:
            if not rectangle.collidepoint(position):
                continue
            if action == "debug":
                app.debug_mode = not app.debug_mode
            elif action == "configure":
                self.page = "setup"
                app.notice = "Configure players and teams before starting."
            elif action == "back":
                self.page = "cover"
            elif action == "saves":
                app._open_save_manager()
            elif action == "start":
                app.start_match(tuple(self.setup))
            elif action == "team":
                role, team = self.setup[index]
                self.setup[index] = role, team % 4 + 1
            elif action == "controller":
                role, team = self.setup[index]
                roles = ("closed", "ai", "player")
                role = roles[(roles.index(role) + 1) % len(roles)]
                if role == "player":
                    self.setup = [
                        ("ai" if old_role == "player" else old_role, old_team)
                        for old_role, old_team in self.setup
                    ]
                self.setup[index] = role, team
            return
