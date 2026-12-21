"""Entity values remain authoritative across copies, world changes and movement."""

from copy import deepcopy
from dataclasses import replace

import pytest

from airts import _native
from airts.contracts.spatial import Point
from airts.world.entities import Entity
from airts.world.units.catalog import EntityKind


def test_entity_values_survive_world_growth_replacement_and_transfer() -> None:
    world = _native.WorldState()
    units = {
        str(i): Entity(str(i), EntityKind.SCOUT, "player", Point(3, 4), 1, route_ticks=i)
        for i in range(1100)
    }
    first = units["0"]
    _native.observe(world, {"0": first})
    first.health = 23
    first.progress_distance = 0.0
    _native.observe(world, units)
    old = units["700"]
    units["700"] = replace(old, health=17)
    for key in ("2", "101", "999"):
        del units[key]
    _native.observe(world, units)
    assert first.health == 23 and old.health == 1 and units["700"].health == 17
    assert all(unit.route_ticks == int(key) for key, unit in units.items())
    _native.observe(_native.WorldState(), {"0": first})
    del world, units
    first.health -= 1
    assert first.health == 22 and old.route_ticks == 700
    assert first.progress_distance == 0.0
    first.progress_distance = None
    assert first.to_dict()["progress_distance"] is None
    with pytest.raises(OverflowError):
        first.health = 2**63
    assert first.health == 22


def test_entity_counters_keep_full_width_through_copy_and_replacement() -> None:
    unit = Entity("test", EntityKind.SCOUT, "player", Point(3, 4), 1, route_ticks=2**33)
    unit.no_progress_ticks = 12
    unit.contact_wait_ticks = 4
    unit.progress_distance = 5.125
    unit.collision_pressure = 1
    unit.attack_cooldown = 3
    _native.observe(_native.WorldState(), {"test": unit})
    duplicate = deepcopy(unit)
    assert duplicate == replace(unit) == unit
    duplicate.progress_distance = None
    assert unit.progress_distance == 5.125
    duplicate.route_ticks += 1
    assert duplicate.route_ticks == 2**33 + 1
    assert unit.route_ticks == 2**33


@pytest.mark.parametrize("kind", (EntityKind.SCOUT, EntityKind.FACTORY))
def test_selection_center_reuses_immutable_geometry_and_refreshes_without_saved_state(
    kind: EntityKind,
) -> None:
    unit = Entity("test", kind, "player", Point(3, 4), kind.profile.max_health)
    saved = unit.to_dict()
    center = unit.selection_position
    assert unit.selection_position is center
    assert unit.to_dict() == saved
    assert unit == replace(unit)
    unit.position = Point(8, 9)
    fresh = replace(unit)
    assert unit.selection_position == fresh.selection_position
    assert unit.selection_position != center
    # Same origin, different footprint/category must invalidate the cache.
    unit.kind = EntityKind.RESOURCE_GENERATOR
    assert unit.selection_position == replace(unit).selection_position
    unit.kind = EntityKind.SCOUT
    assert unit.selection_position is unit.position
