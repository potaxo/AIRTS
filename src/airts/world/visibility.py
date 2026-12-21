"""Authoritative player-specific visibility and explored-cell state."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from functools import lru_cache
from math import ceil, floor, sqrt

import numpy as np

from airts.world._numeric import FloatArray, WordArray, compile_numeric
from airts.world.entities import Entity
from airts.world.map import Cell, GameMap


class VisibilityState(StrEnum):
    UNEXPLORED = "unexplored"
    EXPLORED = "explored"
    VISIBLE = "visible"


class _ObservationTicks(Mapping[Cell, int]):
    """Visible cells share one clock; only cells losing sight need a stored timestamp."""

    def __init__(
        self, visible: set[Cell], explored: set[Cell], previous: Mapping[Cell, int]
    ) -> None:
        self.visible = visible
        self.explored = explored
        self.previous = dict(previous)
        self.tick: int | None = None

    def __getitem__(self, cell: Cell) -> int:
        if self.tick is not None and cell in self.visible:
            return self.tick
        return self.previous[cell]

    def __iter__(self) -> Iterator[Cell]:
        return iter(self.explored)

    def __len__(self) -> int:
        return len(self.explored)


@dataclass(slots=True)
class PlayerVisibility:
    width: int
    height: int
    visible: set[Cell] = field(default_factory=set)
    explored: set[Cell] = field(default_factory=set)
    last_observed_tick: Mapping[Cell, int] = field(default_factory=dict)
    _visible_row_masks: tuple[int, ...] = field(
        default_factory=tuple,
        repr=False,
        compare=False,
    )

    def __post_init__(self) -> None:
        # Rebuild once during restore, outside the first live tick.
        masks = [0] * self.height
        for x, y in self.visible:
            masks[y] |= 1 << x
        self._visible_row_masks = tuple(masks)
        self.last_observed_tick = _ObservationTicks(
            self.visible, self.explored, self.last_observed_tick
        )

    def state_at(self, cell: Cell) -> VisibilityState:
        if cell in self.visible:
            return VisibilityState.VISIBLE
        if cell in self.explored:
            return VisibilityState.EXPLORED
        return VisibilityState.UNEXPLORED

    def update_combined_masks(
        self,
        row_masks: list[int],
        tick: int,
    ) -> tuple[int, int, int]:
        current_row_masks = tuple(row_masks)
        observations = self.last_observed_tick
        assert isinstance(observations, _ObservationTicks)
        if current_row_masks == self._visible_row_masks:
            observations.tick = tick
            return 0, 0, 0
        newly_visible: set[Cell] = set()
        no_longer_visible: set[Cell] = set()
        previous_masks = self._visible_row_masks
        for y, mask in enumerate(row_masks):
            previous = previous_masks[y]
            if mask == previous:
                continue
            newly_visible.update(_cells_for_row(y, mask & ~previous))
            no_longer_visible.update(_cells_for_row(y, previous & ~mask))
        if observations.tick is not None:
            observations.previous.update(dict.fromkeys(no_longer_visible, observations.tick))
        self.visible.difference_update(no_longer_visible)
        self.visible.update(newly_visible)
        self._visible_row_masks = current_row_masks
        newly_explored = newly_visible.difference(self.explored)
        self.explored.update(newly_visible)
        observations.tick = tick
        return len(newly_visible), len(newly_explored), len(no_longer_visible)

    def to_dict(self) -> dict[str, object]:
        ordered_explored = sorted(self.explored, key=lambda cell: (cell[1], cell[0]))
        ordered_visible = sorted(self.visible, key=lambda cell: (cell[1], cell[0]))
        return {
            "visible": [[x, y] for x, y in ordered_visible],
            "explored": [[x, y] for x, y in ordered_explored],
            "last_observed_tick": [
                [x, y, self.last_observed_tick[(x, y)]] for x, y in ordered_explored
            ],
        }


class VisibilitySystem:
    def __init__(self, game_map: GameMap) -> None:
        self.game_map = game_map
        _visibility_words(np.empty((0, 3), dtype=np.float64), game_map.width, game_map.height)
        self.players: dict[str, PlayerVisibility] = {}
        self._grouped_masks: dict[str, tuple[bytes, list[int]]] = {}

    def source_masks(self, owner: str, sources: FloatArray) -> list[int]:
        signature = sources.tobytes()
        cached = self._grouped_masks.get(owner)
        if cached is not None and cached[0] == signature:
            return cached[1]
        words = _visibility_words(sources, self.game_map.width, self.game_map.height)
        masks = unpack_masks(words)
        self._grouped_masks[owner] = signature, masks
        return masks

    def update(
        self,
        entities: dict[str, Entity],
        tick: int,
        *,
        masks: dict[str, list[int]] | None = None,
    ) -> dict[str, tuple[int, int, int]]:
        if masks is None:
            # Construction, restoration and single-owner worlds have no combat batch.
            rows: dict[str, list[tuple[float, float, float]]] = {}
            for entity in entities.values():
                center = entity.selection_position
                rows.setdefault(entity.owner_id, []).append(
                    (center.x, center.y, entity.vision_range)
                )
            masks = {
                owner: self.source_masks(owner, np.asarray(points, dtype=np.float64))
                for owner, points in rows.items()
            }
        changes: dict[str, tuple[int, int, int]] = {}
        for owner in sorted(self.players.keys() | masks.keys()):
            row_masks = masks.get(owner)
            if row_masks is None:
                self._grouped_masks.pop(owner, None)
                row_masks = [0] * self.game_map.height
            changes[owner] = self.for_player(owner).update_combined_masks(row_masks, tick)
        return changes

    def for_player(self, player_id: str) -> PlayerVisibility:
        if player_id not in self.players:
            self.players[player_id] = PlayerVisibility(self.game_map.width, self.game_map.height)
        return self.players[player_id]

    def to_dict(self) -> dict[str, object]:
        return {player_id: state.to_dict() for player_id, state in sorted(self.players.items())}


def unpack_masks(words: WordArray) -> list[int]:
    """CPU and GPU both return little-endian rows padded to 64 bits."""
    packed = words.astype("<u8", copy=False).tobytes()
    stride = words.shape[1] * words.itemsize
    return [
        int.from_bytes(packed[offset : offset + stride], "little")
        for offset in range(0, len(packed), stride)
    ]


@lru_cache(maxsize=8_192)
def _cells_for_row(y: int, row_mask: int) -> tuple[Cell, ...]:
    cells: list[Cell] = []
    while row_mask:
        bit = row_mask & -row_mask
        cells.append((bit.bit_length() - 1, y))
        row_mask ^= bit
    return tuple(cells)


@compile_numeric
def _visibility_words(sources: FloatArray, width: int, height: int) -> WordArray:
    """OR exact cell-center circle intervals into 64-bit row chunks at any map width."""
    words = np.zeros((height, (width + 63) // 64), dtype=np.uint64)
    for source in sources:
        x, y, radius = source
        for row in range(max(0, int(y - radius)), min(height - 1, ceil(y + radius)) + 1):
            offset = y - (row + 0.5)
            remaining = radius * radius - offset * offset
            if remaining < 0:
                continue
            extent = sqrt(remaining)
            left = max(0, ceil(x - extent - 0.5))
            right = min(width - 1, floor(x + extent - 0.5))
            if left > right:
                continue
            for column in range(left // 64, right // 64 + 1):
                low = max(left, column * 64) - column * 64
                high = min(right, column * 64 + 63) - column * 64
                count = high - low + 1
                mask = ~np.uint64(0) if count == 64 else (np.uint64(1) << count) - np.uint64(1)
                words[row, column] |= mask << low
    return words
