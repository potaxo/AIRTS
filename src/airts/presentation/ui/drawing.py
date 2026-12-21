"""Font lifetime, text layout, and shared interface primitives."""

from functools import lru_cache

import pygame

from airts.presentation.palette import ENTITY_COLORS
from airts.presentation.ui import theme
from airts.presentation.visuals.assets import source_sprite
from airts.presentation.visuals.catalog import APPEARANCES, COMPOSITE_PATHS
from airts.world.units.catalog import EntityKind


@lru_cache(maxsize=128)
def portrait(kind: EntityKind, size: int) -> pygame.Surface:
    art = source_sprite(COMPOSITE_PATHS.get(kind, APPEARANCES[kind].body))
    image = pygame.transform.scale(art, (size, size))
    image.fill(ENTITY_COLORS[kind], special_flags=pygame.BLEND_RGB_MULT)
    return image


class UiPainter:
    def __init__(self) -> None:
        self.font: pygame.font.Font | None = None
        self.small_font: pygame.font.Font | None = None

    def button(
        self,
        screen: pygame.Surface,
        rectangle: pygame.Rect,
        label: str,
        *,
        active: bool = False,
        enabled: bool = True,
        kind: EntityKind | None = None,
    ) -> None:
        theme.frame(
            screen,
            rectangle,
            theme.BUTTON_ACTIVE if active else theme.BUTTON if enabled else theme.TRACK,
        )
        if active:
            theme.active_border(screen, rectangle)
        if self.small_font is None:
            raise RuntimeError("font not initialized")
        content = rectangle.inflate(-10, 0)
        if kind is not None:
            side = rectangle.height - 4
            screen.blit(portrait(kind, side), (content.left, rectangle.y + 2))
            content.x += side + 6
            content.width -= side + 6
        label = self.fit_small_text(label, content.width)
        width, height = self.small_font.size(label)
        self.small_text(
            screen,
            label,
            (content.x if kind else content.centerx - width // 2, rectangle.centery - height // 2),
            theme.ACCENT if active else theme.TEXT if enabled else theme.MUTED,
        )

    def text(
        self,
        screen: pygame.Surface,
        text: str,
        position: tuple[int, int],
        color: tuple[int, int, int],
    ) -> None:
        if self.font is None:
            raise RuntimeError("font not initialized")
        screen.blit(self.font.render(text, True, color), position)

    def small_text(
        self,
        screen: pygame.Surface,
        text: str,
        position: tuple[int, int],
        color: tuple[int, int, int],
    ) -> None:
        if self.small_font is None:
            raise RuntimeError("font not initialized")
        screen.blit(self.small_font.render(text, True, color), position)

    def fit_small_text(self, text: str, width: int) -> str:
        if self.small_font is None or self.small_font.size(text)[0] <= width:
            return text
        suffix = "..."
        available = max(0, width - self.small_font.size(suffix)[0])
        fitted = text
        while fitted and self.small_font.size(fitted)[0] > available:
            fitted = fitted[:-1]
        return fitted.rstrip() + suffix

    def wrap(self, text: str, width: int) -> list[str]:
        assert self.small_font is not None
        lines: list[str] = []
        current = ""
        for word in text.split():
            candidate = f"{current} {word}".strip()
            if current and self.small_font.size(candidate)[0] > width:
                lines.append(current)
                current = word
            else:
                current = candidate
        if current:
            lines.append(current)
        return lines
