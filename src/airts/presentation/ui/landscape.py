"""Pixel-art river valley for the opening screen, at a fixed design resolution."""

from functools import lru_cache
from random import Random

import pygame


def _armor(scene: pygame.Surface) -> None:
    """Foreground silhouette, with the sunset catching the upper armor plates."""
    dark, iron, steel, rim = "#0d191f", "#20343a", "#415253", "#e99b56"
    polygon, line, rect = pygame.draw.polygon, pygame.draw.line, pygame.draw.rect
    polygon(scene, dark, [(312, 232), (335, 220), (456, 220), (478, 231), (455, 253), (334, 253)])
    for x in range(339, 463, 17):
        pygame.draw.circle(scene, iron, (x, 242), 9)
        pygame.draw.circle(scene, dark, (x, 242), 7)
        pygame.draw.circle(scene, iron, (x, 242), 3)
    polygon(scene, iron, [(302, 231), (326, 216), (433, 211), (473, 216), (481, 232)])
    polygon(scene, steel, [(302, 231), (326, 216), (375, 215), (350, 222)])
    line(scene, rim, (304, 229), (326, 216))
    for x in range(348, 468, 20):
        polygon(scene, dark, [(x, 222), (x + 18, 222), (x + 16, 235), (x - 3, 235)])
        line(scene, steel, (x, 222), (x + 18, 222))
    for x in (396, 429):
        line(scene, dark, (x, 192), (x + 3, 145 if x == 429 else 164))
        rect(scene, dark, (x - 2, 187, 6, 10))
    rect(scene, dark, (379, 184, 24, 9))
    rect(scene, steel, (378, 183, 24, 2))
    rect(scene, dark, (412, 181, 4, 12))
    rect(scene, dark, (400, 179, 23, 3))
    line(scene, dark, (400, 179), (383, 179))
    polygon(scene, dark, [(332, 205), (365, 190), (431, 190), (453, 198), (448, 214), (350, 217)])
    polygon(scene, iron, [(335, 204), (365, 190), (426, 190), (445, 198), (366, 200), (361, 212)])
    polygon(scene, steel, [(335, 204), (365, 190), (388, 190), (366, 197)])
    line(scene, rim, (335, 204), (365, 190))
    line(scene, rim, (365, 190), (393, 190))
    for x in range(409, 448, 10):
        rect(scene, iron, (x, 201, 8, 10))
    for x in (387, 392):
        line(scene, rim, (x, 203), (x - 3, 209), 2)
    for x in range(352, 370, 5):
        line(scene, dark, (x, 204), (x + 2, 210), 3)
    polygon(scene, dark, [(340, 202), (340, 210), (243, 189), (243, 185)])
    line(scene, steel, (245, 185), (337, 203))
    for x, y, w in [(237, 183, 14), (297, 195, 13), (323, 200, 16)]:
        polygon(scene, iron, [(x, y), (x + w, y + 2), (x + w - 1, y + 9), (x - 1, y + 7)])
        line(scene, rim, (x, y), (x + w, y + 2))
    rect(scene, rim, (319, 224, 5, 2))


@lru_cache(maxsize=1)
def valley() -> pygame.Surface:
    scene = pygame.Surface((512, 320))
    rng = Random(73)
    line, polygon = pygame.draw.line, pygame.draw.polygon
    for y in range(320):
        color = pygame.Color("#254759").lerp("#ffa05c", min(1, y / 130))
        line(scene, color, (0, y), (511, y))
    pygame.draw.circle(scene, "#ffdf91", (342, 114), 48)
    pygame.draw.circle(scene, "#fff2bb", (342, 114), 45)
    for _ in range(45):
        x, y = rng.randrange(512), rng.randrange(26, 135)
        w = rng.randrange(8, 60)
        color = pygame.Color("#584e58").lerp("#ffb964", y / 135)
        polygon(scene, color, [(x - w, y), (x, y - rng.randrange(1, 5)), (x + w, y)])
    for x, y in [(307, 80), (315, 85), (295, 88), (304, 92), (328, 81)]:
        pygame.draw.lines(scene, "#533f42", False, [(x - 3, y - 1), (x, y), (x + 3, y - 2)])
    for layer, ridge in enumerate(("#ba7361", "#865962", "#524859", "#303c4a", "#1b303a")):
        step = 32 - layer * 4
        last = 120
        for x in range(0, 512, step):
            peak = 149 + layer * 15 - int(abs(x - 315) * 0.25) + rng.randrange(-19, 19)
            for i in range(step):
                top = last + (peak - last) * i // step + rng.randrange(-2, 3)
                if layer >= 3:
                    top -= rng.randrange(0, layer + 1)
                line(scene, ridge, (x + i, top), (x + i, 319))
            last = peak
    # Water and broken vertical reflection between the receding headlands.
    for y in range(186, 282):
        width = y - 175
        mid = 281 - (y - 186) // 2
        left = mid - width * 2 + rng.randrange(-6, 6)
        right = mid + width + rng.randrange(-4, 4)
        line(scene, pygame.Color("#ed9661").lerp("#264558", (y - 186) / 96), (left, y), (right, y))
        for _ in range(5):
            x = rng.randrange(left, right)
            line(
                scene,
                "#ffce75" if abs(x - 306) < rng.randrange(8, 40) else "#83595b",
                (x, y),
                (x + rng.randrange(1, 13), y),
            )
    dark = "#0d191f"
    for x, h in [(210, 51), (258, 29)]:
        y = 192 - h
        line(scene, dark, (x, y - 10), (x, y + h))
        for i in range(0, h, 7):
            span = 1 + i // 9
            for side in (-1, 1):
                line(scene, dark, (x + side * span, y + i), (x + side * (span + 1), y + i + 7))
                line(scene, dark, (x - side * span, y + i), (x + side * span, y + i + 7))
        for i in (0, 7):
            line(scene, dark, (x - 5, y + i), (x + 5, y + i))
        scene.set_at((x, y - 11), "#ff8b52")
    for offset in (0, 7):
        pygame.draw.lines(
            scene,
            dark,
            False,
            [(210 + i, 141 + offset + i * 22 // 48 + i * (48 - i) // 72) for i in range(49)],
        )
    _armor(scene)
    for x in range(512):
        y = 247 + max(0, 376 - x) // 4 + rng.randrange(-3, 4)
        line(scene, dark, (x, y), (x, 319))
        if rng.random() < 0.33:
            line(scene, dark, (x, y), (x + rng.randrange(-4, 4), y - rng.randrange(3, 13)))
    for x, y, h in [
        (498, 262, 155),
        (477, 222, 68),
        (510, 250, 113),
        (171, 270, 113),
        (190, 272, 74),
        (216, 280, 66),
        (237, 283, 55),
    ]:
        line(scene, dark, (x, y - h), (x, y), 2)
        for i in range(4, h, 3):
            w = rng.randrange(1, 5) + i // 6
            polygon(
                scene, dark, [(x, y - h + i - 5), (x - w, y - h + i + 5), (x + w, y - h + i + 4)]
            )
    for x in range(310):
        opacity = max(0, min(1, (310 - x) / 145))
        tint = 255 - round(opacity * 228)
        scene.fill((tint, tint, tint), (x, 0, 1, 320), pygame.BLEND_RGB_MULT)
        scene.fill(
            (8, 17, 21) if x < 165 else tuple(round(c * opacity) for c in (8, 17, 21)),
            (x, 0, 1, 320),
            pygame.BLEND_RGB_ADD,
        )
    return scene
