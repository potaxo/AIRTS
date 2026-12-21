"""Shared military pixel chrome; layout and input remain with each panel."""

import pygame

from airts.presentation.palette import Color

BACKGROUND: Color = (10, 19, 25)
PANEL: Color = (16, 29, 36)
HEADER: Color = (24, 43, 51)
EDGE: Color = (54, 80, 88)
HIGHLIGHT: Color = (81, 111, 117)
SHADOW: Color = (7, 16, 21)
BUTTON: Color = (32, 54, 64)
BUTTON_ACTIVE: Color = (70, 59, 38)
TEXT: Color = (238, 244, 239)
MUTED: Color = (161, 186, 195)
ACCENT: Color = (255, 191, 89)
SUCCESS: Color = (99, 225, 173)
TRACK: Color = (11, 23, 30)
CYAN: Color = (103, 208, 223)


def insignia(screen: pygame.Surface, x: int, y: int) -> None:
    for i in (0, 7):
        pygame.draw.polygon(
            screen,
            ACCENT,
            [
                (x, y + i + 6),
                (x + 10, y + i),
                (x + 20, y + i + 6),
                (x + 20, y + i + 10),
                (x + 10, y + i + 4),
                (x, y + i + 10),
            ],
        )


def brackets(
    screen: pygame.Surface, rect: pygame.Rect, color: Color, length: int = 7, width: int = 1
) -> None:
    for x, edge_x in ((rect.left, rect.left), (rect.right - length, rect.right - width)):
        for y, edge_y in ((rect.top, rect.top), (rect.bottom - length, rect.bottom - width)):
            screen.fill(color, (x, edge_y, length, width))
            screen.fill(color, (edge_x, y, width, length))


def frame(screen: pygame.Surface, rectangle: pygame.Rect, color: Color) -> None:
    screen.fill(color, rectangle)
    pygame.draw.rect(screen, EDGE, rectangle, 1)
    if color == BUTTON:
        pygame.draw.line(screen, HIGHLIGHT, rectangle.topleft, (rectangle.right - 1, rectangle.top))
        pygame.draw.line(
            screen,
            SHADOW,
            (rectangle.left, rectangle.bottom - 1),
            (rectangle.right - 1, rectangle.bottom - 1),
        )


def panel(screen: pygame.Surface, rectangle: pygame.Rect) -> None:
    frame(screen, rectangle, PANEL)
    header = rectangle.inflate(-2, -2)
    header.height = min(37, header.height)
    screen.fill(HEADER, header)
    screen.fill(ACCENT, (header.left, header.top + 7, 3, header.height - 14))
    for offset in range(10, 29, 6):
        x = header.right - offset
        pygame.draw.line(screen, EDGE, (x, header.y + 13), (x - 5, header.y + 22), 2)


def active_border(screen: pygame.Surface, rectangle: pygame.Rect, color: Color = ACCENT) -> None:
    pygame.draw.rect(screen, color, rectangle, 1)
    pygame.draw.rect(screen, color, (rectangle.x, rectangle.bottom - 3, rectangle.width, 3))
