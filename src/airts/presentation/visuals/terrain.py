"""Deterministic pixel terrain, shared by software tiles and the GPU shader.

The authoritative map remains one RGB texel per cell. Fine detail is display-only,
static in world coordinates, and hidden below one screen pixel per detail pixel.
"""

from functools import lru_cache

import numpy as np
import pygame

from airts.presentation.palette import TERRAIN_COLORS
from airts.world.map import GameMap, Terrain

DETAIL_SIDE = 8
DETAIL_MIN_TILE = 8
VARIANTS = 17
GRID_OPACITY = 0.15
SHORE_COLOR = (130, 153, 121)
SHALLOWS = (58, 120, 139)

# The two zoom bands share a set of 8x8 stamps. The distant band paints
# one sample per world cell, the near band a complete stamp per cell.
_PATTERNS = {
    Terrain.GRASS: "(grain == 0 ? 9 : grain == 1 ? -7 : (x + 2*y + v)%11 < 5 ? 3 : -2)",
    Terrain.ROAD: "(grain < 2 ? 7 : grain == 3 ? -10 : y%5 == 1 ? -4 : 0)",
    Terrain.FOREST: "(crown <= 2 ? 23 : crown <= 4 ? 10 : crown <= 6 ? -5 : -15)",
    Terrain.WATER: "(y%4 == 0 && (x+v)%8 < 4 ? 15 : y%4 == 1 && (x+v)%8 < 4 ? -6 : 0)",
    Terrain.ROCK: "(crown <= 2 ? 22 : crown <= 5 ? 6 : grain < 5 ? -22 : -11)",
    Terrain.BRIDGE: "(x%4 == 0 ? -21 : x%4 == 1 ? 8 : y%8 == 0 ? -9 : 0)",
}


def detail_offset(terrain: Terrain, x: int, y: int, variant: int) -> int:
    """Small material-specific marks; central pixels preserve the palette reference."""
    if 3 <= x <= 4 and 3 <= y <= 4:
        return 0
    grain = (x * 3 + y * 5 + variant) % 17
    crown = abs((x + variant) % 8 - 3) + abs((y + variant // 2) % 8 - 3)
    match terrain:
        case Terrain.GRASS:
            return (
                9
                if grain == 0
                else -7
                if grain == 1
                else 3
                if (x + 2 * y + variant) % 11 < 5
                else -2
            )
        case Terrain.ROAD:
            return 7 if grain < 2 else -10 if grain == 3 else -4 if y % 5 == 1 else 0
        case Terrain.FOREST:
            return 23 if crown <= 2 else 10 if crown <= 4 else -5 if crown <= 6 else -15
        case Terrain.WATER:
            return (
                15
                if y % 4 == 0 and (x + variant) % 8 < 4
                else -6
                if y % 4 == 1 and (x + variant) % 8 < 4
                else 0
            )
        case Terrain.ROCK:
            return 22 if crown <= 2 else 6 if crown <= 5 else -22 if grain < 5 else -11
        case Terrain.BRIDGE:
            return -21 if x % 4 == 0 else 8 if x % 4 == 1 else -9 if y % 8 == 0 else 0


@lru_cache(maxsize=1)
def _tiles() -> np.ndarray:
    tiles = np.empty((len(Terrain), VARIANTS, DETAIL_SIDE, DETAIL_SIDE, 3), dtype=np.uint8)
    for index, terrain in enumerate(Terrain):
        for variant in range(VARIANTS):
            for y in range(DETAIL_SIDE):
                for x in range(DETAIL_SIDE):
                    offset = detail_offset(terrain, x, y, variant)
                    tiles[index, variant, y, x] = [
                        channel + offset for channel in TERRAIN_COLORS[terrain]
                    ]
    return tiles


def terrain_surface(game_map: GameMap, *, detailed: bool) -> pygame.Surface:
    """Build one of the two fixed-resolution sources independently of camera zoom."""
    indices = {terrain: index for index, terrain in enumerate(Terrain)}
    cells = np.array([[indices[terrain] for terrain in row] for row in game_map.terrain])
    y, x = np.indices(cells.shape)
    bx, by = (x, y) if detailed else (x // 8, y // 8)
    variants = (bx * 3 + by * 7 + bx * by) % VARIANTS
    if detailed:
        tiles = _tiles()[cells, variants]
    else:
        tiles = _tiles()[cells, variants, y % 8, x % 8][:, :, None, None, :]
    water = cells == indices[Terrain.WATER]
    # A one-detail-pixel bank belongs inside water, so gameplay cells do not change.
    top = water.copy()
    top[0] = False
    top[1:] &= ~water[:-1]
    bottom = water.copy()
    bottom[-1] = False
    bottom[:-1] &= ~water[1:]
    left = water.copy()
    left[:, 0] = False
    left[:, 1:] &= ~water[:, :-1]
    right = water.copy()
    right[:, -1] = False
    right[:, :-1] &= ~water[:, 1:]
    edge = SHORE_COLOR if detailed else SHALLOWS
    tiles[:, :, 0, :, :][top] = edge
    tiles[:, :, -1, :, :][bottom] = edge
    tiles[:, :, :, 0, :][left] = edge
    tiles[:, :, :, -1, :][right] = edge
    side = DETAIL_SIDE if detailed else 1
    pixels = tiles.transpose(0, 2, 1, 3, 4).tobytes()
    return pygame.image.frombytes(pixels, (game_map.width * side, game_map.height * side), "RGB")


def fragment_shader() -> str:
    cases = []
    for terrain, expression in _PATTERNS.items():
        color = ", ".join(str(channel) for channel in TERRAIN_COLORS[terrain])
        cases.append(f"if (all(equal(base, ivec3({color})))) return {expression};")
    water = ", ".join(str(channel) for channel in TERRAIN_COLORS[Terrain.WATER])
    shore = ", ".join(str(channel) for channel in SHORE_COLOR)
    return (
        """
int terrainDetail(ivec3 base, ivec2 cell, ivec2 p) {
    int x = p.x; int y = p.y;
    if (x >= 3 && x <= 4 && y >= 3 && y <= 4) return 0;
    int v = (cell.x*3 + cell.y*7 + cell.x*cell.y)%17;
    int grain = (x*3+y*5+v)%17;
    int crown = abs((x+v)%8-3) + abs((y+v/2)%8-3);
    CASES
    return 0;
}
vec3 terrainPixel(vec3 base, ivec2 cell, vec2 position, bool detailed) {
    ivec3 material = ivec3(round(base * 255.0));
    ivec2 p = detailed ? clamp(ivec2(floor(fract(position)*8.0)),ivec2(0),ivec2(7)) : cell%8;
    if (all(equal(material, ivec3(WATER_COLOR)))) {
        bool shore = false;
        if ((!detailed || p.x == 0) && cell.x > 0) shore = any(notEqual(ivec3(round(texelFetch(terrain_texture, cell-ivec2(1,0), 0).rgb*255.0)), material));
        if ((!detailed || p.x == 7) && cell.x < terrain_size.x-1) shore = shore || any(notEqual(ivec3(round(texelFetch(terrain_texture, cell+ivec2(1,0), 0).rgb*255.0)), material));
        if ((!detailed || p.y == 0) && cell.y > 0) shore = shore || any(notEqual(ivec3(round(texelFetch(terrain_texture, cell-ivec2(0,1), 0).rgb*255.0)), material));
        if ((!detailed || p.y == 7) && cell.y < terrain_size.y-1) shore = shore || any(notEqual(ivec3(round(texelFetch(terrain_texture, cell+ivec2(0,1), 0).rgb*255.0)), material));
        if (shore) return (detailed ? vec3(SHORE_COLOR) : vec3(SHALLOWS))/255.0;
    }
    return base + vec3(float(terrainDetail(material, detailed ? cell : cell/8, p))/255.0);
}
""".replace("CASES", "\n    ".join(cases))
        .replace("WATER_COLOR", water)
        .replace("SHORE_COLOR", shore)
        .replace("SHALLOWS", ", ".join(str(channel) for channel in SHALLOWS))
    )
