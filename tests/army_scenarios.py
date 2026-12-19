"""Fresh armies shared by live inspection and automated workload tests."""

from tests.maps import placement, scenario_map

from airts.contracts.spatial import Point, PolygonRegion, PolylineTarget, rectangle_region
from airts.simulation import Simulation
from airts.world.units.catalog import EntityKind

UNIT_COUNT = 1_000
UNITS_PER_OWNER = 500


def large_simulation(
    unit_count: int, *, with_repair_hub: bool = False
) -> tuple[Simulation, tuple[str, ...]]:
    ids = tuple(f"unit_{index:04d}" for index in range(unit_count))
    entities: list[dict[str, object]] = [
        placement(key, "light_tank", index % 50 + 0.5, index // 50 + 0.5)
        for index, key in enumerate(ids)
    ]
    if with_repair_hub:
        entities.append(placement("repair", "repair_hub", 60, 40))
    simulation = Simulation(
        scenario_map(f"large_{unit_count}", "Large Army Performance", (80, 60), entities)
    )

    return simulation, ids


def assembled_simulation(
    unit_count: int,
) -> tuple[Simulation, tuple[str, ...], PolygonRegion]:
    width = 50
    height = 50
    center = Point(width / 2, height / 2)
    cells = sorted(
        ((x, y) for y in range(height) for x in range(width)),
        key=lambda cell: (
            (cell[0] + 0.5 - center.x) ** 2 + (cell[1] + 0.5 - center.y) ** 2,
            cell[1],
            cell[0],
        ),
    )[:unit_count]
    entity_ids = tuple(f"unit_{index:04d}" for index in range(unit_count))
    simulation = Simulation(
        scenario_map(
            f"assembled_{unit_count}",
            "Large Gathering Point",
            (width, height),
            [
                placement(entity_id, "light_tank", cell[0] + 0.5, cell[1] + 0.5)
                for entity_id, cell in zip(entity_ids, cells, strict=True)
            ],
        )
    )
    return simulation, entity_ids, rectangle_region(Point(24, 24), Point(26, 26))


def choke_simulation(unit_count: int = 500) -> tuple[Simulation, tuple[str, ...]]:
    columns = 25
    entity_ids = tuple(f"unit_{index:04d}" for index in range(unit_count))
    return (
        Simulation(
            scenario_map(
                "generic_mass_choke",
                "Generic Mass Choke",
                (80, 40),
                [
                    placement(
                        entity_id, "light_tank", 15.5 + index % columns, 10.5 + index // columns
                    )
                    for index, entity_id in enumerate(entity_ids)
                ],
                terrain={
                    "default": "grass",
                    "rectangles": [
                        [40, 0, 10, 19, "water"],
                        [40, 22, 10, 18, "water"],
                    ],
                },
            ),
            random_seed=41,
        ),
        entity_ids,
    )


def large_enemy_building_simulation() -> tuple[Simulation, tuple[str, ...]]:
    entity_ids = tuple(f"unit_{index:04d}" for index in range(999))
    simulation = Simulation(
        scenario_map(
            "large_enemy_building",
            "Large Enemy Building Focus",
            (80, 60),
            [
                placement(entity_id, "light_tank", index % 50 + 0.5, index // 50 + 0.5)
                for index, entity_id in enumerate(entity_ids)
            ]
            + [placement("enemy_factory", "factory", 70, 45, owner="enemy")],
        )
    )
    return simulation, entity_ids


def head_on_armies(per_group: int = 150) -> tuple[Simulation, tuple[str, ...], tuple[str, ...]]:
    eastbound = tuple(f"east_{index:03d}" for index in range(per_group))
    westbound = tuple(f"west_{index:03d}" for index in range(per_group))
    entities = [
        placement(entity_id, "light_tank", 20.5 + index % 10, 5.5 + index // 10)
        for index, entity_id in enumerate(eastbound)
    ] + [
        placement(entity_id, "light_tank", 50.5 + index % 10, 5.5 + index // 10)
        for index, entity_id in enumerate(westbound)
    ]
    simulation = Simulation(
        scenario_map("large_head_on_armies", "Large Head On Armies", (80, 40), entities)
    )
    return simulation, eastbound, westbound


def large_line_simulation(
    unit_count: int = 500,
) -> tuple[Simulation, tuple[str, ...], PolylineTarget]:
    entity_ids = tuple(f"line_{index:04d}" for index in range(unit_count))
    simulation = Simulation(
        scenario_map(
            "large_line_automation",
            "Large Line Automation",
            (520, 16),
            [
                placement(entity_id, "light_tank", index + 10.5, 3.5)
                for index, entity_id in enumerate(entity_ids)
            ],
        )
    )
    return (
        simulation,
        entity_ids,
        PolylineTarget((Point(10.5, 10.5), Point(509.5, 10.5))),
    )


def crowd_simulation(
    unit_count: int,
    *,
    enemy_position: Point | None = None,
    bridge: bool = False,
) -> tuple[Simulation, tuple[str, ...]]:
    if bridge:
        columns = 20
        start_x = 8.5
        start_y = 30.5
        map_width = 120
        map_height = 80
        terrain_rectangles = [[58, 0, 5, 35, "water"], [58, 44, 5, 36, "water"]]
    else:
        columns = 40
        start_x = 2.5
        start_y = 2.5
        map_width = 80
        map_height = 60
        terrain_rectangles = []
    entity_ids = tuple(f"scout_{index:04d}" for index in range(unit_count))
    entities: list[dict[str, object]] = [
        placement(entity_id, "scout", start_x + index % columns, start_y + index // columns)
        for index, entity_id in enumerate(entity_ids)
    ]
    if enemy_position is not None:
        entities.append(
            placement("focus_target", "scout", enemy_position.x, enemy_position.y, owner="enemy")
        )
    simulation = Simulation(
        scenario_map(
            f"crowd_congestion_{unit_count}",
            "Crowd Congestion Performance",
            (map_width, map_height),
            entities,
            terrain={
                "default": "grass",
                "rectangles": terrain_rectangles,
            },
        ),
        random_seed=73,
    )
    if enemy_position is not None:
        simulation.entities["focus_target"].health = 1_000_000
    return simulation, entity_ids


def thousand_tank_simulation() -> tuple[Simulation, tuple[str, ...]]:
    entity_ids = tuple(f"unit_{index:04d}" for index in range(UNIT_COUNT))
    simulation = Simulation(
        scenario_map(
            "thousand_unit_100fps",
            "Thousand Unit 100 Real FPS",
            (80, 60),
            [
                placement(entity_id, "light_tank", index % 50 + 0.5, index // 50 + 0.5)
                for index, entity_id in enumerate(entity_ids)
            ],
            terrain={
                "default": "grass",
                "rectangles": [
                    [0, 23, 80, 4, "road"],
                    [24, 30, 14, 14, "forest"],
                    [48, 42, 20, 4, "road"],
                ],
            },
        ),
        random_seed=73,
    )
    return simulation, entity_ids


def _unit_kind(index: int) -> str:
    """Return a stable 70/20/10 scout, light-tank, and heavy-tank mix."""

    remainder = index % 10
    if remainder < 7:
        return EntityKind.SCOUT.value
    if remainder < 9:
        return EntityKind.LIGHT_TANK.value
    return EntityKind.HEAVY_TANK.value


def battle_simulation() -> tuple[Simulation, tuple[str, ...], tuple[str, ...]]:
    player_ids = tuple(f"player_{index:04d}" for index in range(UNITS_PER_OWNER))
    enemy_ids = tuple(f"enemy_{index:04d}" for index in range(UNITS_PER_OWNER))
    units = [
        placement(entity_id, _unit_kind(index), 8.5 + index % 25, 20.5 + index // 25)
        for index, entity_id in enumerate(player_ids)
    ] + [
        placement(
            entity_id, _unit_kind(index), 47.5 + index % 25, 20.5 + index // 25, owner="enemy"
        )
        for index, entity_id in enumerate(enemy_ids)
    ]
    simulation = Simulation(
        scenario_map(
            "sustained_complex_thousand_unit_battle",
            "Sustained Complex Thousand Unit Battle",
            (80, 60),
            units
            + [
                placement("player_factory", "factory", 2, 4),
                placement("player_repair_hub", "repair_hub", 2, 50),
                placement("enemy_factory", "factory", 74, 4, owner="enemy"),
                placement("enemy_repair_hub", "repair_hub", 74, 50, owner="enemy"),
            ],
            terrain={
                "default": "grass",
                "rectangles": [
                    [0, 14, 80, 4, "road"],
                    [0, 42, 80, 4, "road"],
                    [37, 0, 6, 18, "forest"],
                    [37, 42, 6, 18, "forest"],
                ],
            },
        ),
        random_seed=211,
    )
    return simulation, player_ids, enemy_ids
