"""Building-line geometry respects drag bounds and building footprints."""

import pytest

from airts.contracts.spatial import Point
from airts.presentation.build_placement import building_line
from airts.world.map import footprint_cells
from airts.world.units.catalog import EntityKind


@pytest.mark.parametrize(
    ("kind", "end", "count", "last"),
    [
        pytest.param(EntityKind.TURRET, Point(29, 8), 22, Point(29, 8), id="horizontal"),
        pytest.param(EntityKind.FACTORY, Point(8, 29), 6, Point(8, 28), id="vertical"),
        pytest.param(EntityKind.REPAIR_HUB, Point(29, 24), 8, Point(29, 24), id="diagonal"),
        pytest.param(EntityKind.RESOURCE_GENERATOR, Point(1, 2), 4, Point(2, 3), id="reverse"),
        pytest.param(EntityKind.MATTER_SYNTHESIZER, Point(8, 8), 1, Point(8, 8), id="single"),
    ],
)
def test_building_line_is_aligned_inside_drag_bounds_and_nonoverlapping(
    kind: EntityKind, end: Point, count: int, last: Point
) -> None:
    start = Point(8, 8)
    positions = building_line(kind, start, end)
    assert len(positions) == count
    assert positions[0] == start
    assert positions[-1] == last
    occupied: set[tuple[int, int]] = set()
    for position in positions:
        assert position.x.is_integer() and position.y.is_integer()
        assert min(start.x, end.x) <= position.x <= max(start.x, end.x)
        assert min(start.y, end.y) <= position.y <= max(start.y, end.y)
        cells = footprint_cells(kind, position)
        assert not occupied.intersection(cells)
        occupied.update(cells)
