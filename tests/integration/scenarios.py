"""Fresh scenario constructors shared by integration contracts."""

from __future__ import annotations

from dataclasses import replace
from math import ceil, sqrt

from tests.maps import placement, scenario_map

from airts.adapters.persistence import MATCH_SAVE_SCHEMA, SAVE_SCHEMA
from airts.contracts.commands import CreateProductionCommand
from airts.contracts.spatial import Point, rectangle_region
from airts.simulation import Simulation
from airts.world.map import EntitySpec, GameMap, load_example_map
from airts.world.units.catalog import EntityKind


def save_document(
    world: Simulation, *, state: dict[str, object] | None = None
) -> dict[str, object]:
    """Build current-format input, optionally with deliberately altered state."""
    return {
        "schema": MATCH_SAVE_SCHEMA if world.game_map.match_slots else SAVE_SCHEMA,
        "map": world.game_map.to_dict(),
        "state": world.export_state() if state is None else state,
    }


def gated_attack_simulation(
    blocked_count: int = 16, reachable_count: int = 1
) -> tuple[Simulation, tuple[str, ...], tuple[str, ...]]:
    blocked = tuple(f"blocked_{index:03d}" for index in range(blocked_count))
    reachable = tuple(f"reachable_{index:03d}" for index in range(reachable_count))
    entities = [
        {"id": key, "kind": "scout", "position": [2.5 + index, 1.5]}
        for index, key in enumerate(blocked)
    ] + [
        {"id": key, "kind": "scout", "position": [24.5 + index % 3, 1.5 + index // 3]}
        for index, key in enumerate(reachable)
    ]
    return (
        Simulation(
            scenario_map(
                "gated_attack",
                "Gated attack",
                (40, 20),
                entities
                + [
                    placement("gate", "factory", 20, 8),
                    placement("target", "factory", 32, 8, owner="enemy"),
                ],
                terrain={
                    "default": "grass",
                    "rectangles": [[20, 0, 1, 8, "water"], [20, 12, 1, 8, "water"]],
                },
            )
        ),
        blocked,
        reachable,
    )


def injected_overlap_simulation(
    unit_count: int = 100,
    spacing_ratio: float = 0.5,
    *,
    selected_count: int = 9,
) -> tuple[Simulation, tuple[str, ...], tuple[str, ...]]:
    """Inject a dense body lattice after legal map creation, only for recovery tests.

    The map retained by save/replay starts with separated scouts. Injection updates
    authoritative body positions and occupancy; it is deliberately not a replayable
    player operation or evidence of a normally produced overlap.
    """
    columns = ceil(sqrt(unit_count))
    rows = ceil(unit_count / columns)
    entity_ids = tuple(f"scout_{index:04d}" for index in range(unit_count))
    simulation = Simulation(
        scenario_map(
            f"injected_overlap_{unit_count}_{spacing_ratio}",
            "Injected overlap recovery",
            (96, 96),
            [
                placement(entity_id, "scout", 3.5 + index % columns, 3.5 + index // columns)
                for index, entity_id in enumerate(entity_ids)
            ],
        ),
        random_seed=191,
    )
    center = Point(48, 48)
    spacing = 0.6 * spacing_ratio
    allowed_conflicts = frozenset(entity_ids)
    for index, entity_id in enumerate(entity_ids):
        entity = simulation.entities[entity_id]
        entity.position = Point(
            center.x + (index % columns - (columns - 1) / 2) * spacing,
            center.y + (index // columns - (rows - 1) / 2) * spacing,
        )
        simulation.occupancy.move(entity_id, entity.occupied_cells, allowed_conflicts)
    selected = tuple(
        sorted(
            entity_ids,
            key=lambda entity_id: (
                simulation.entities[entity_id].position.distance_to(center),
                entity_id,
            ),
        )[:selected_count]
    )
    return simulation, entity_ids, selected


def hold_contact_simulation() -> Simulation:
    """A single-file throat opens into enough space for contact yielding and return."""
    return Simulation(
        scenario_map(
            "hold_contact",
            "Hold contact and recovery",
            (20, 12),
            [
                placement("holder", "scout", 5.5, 5.5),
                placement("mover", "scout", 4.5, 5.5),
            ],
            terrain={
                "default": "grass",
                "rectangles": [[0, 0, 7, 5, "rock"], [0, 6, 7, 6, "rock"]],
            },
        ),
        random_seed=113,
    )


def runtime_map() -> GameMap:
    return scenario_map(
        "runtime",
        "Runtime",
        (24, 16),
        [
            placement("unit_01", "scout", 1.5, 2.5),
            placement("unit_02", "light_tank", 1.5, 4.5),
            placement("unit_03", "heavy_tank", 1.5, 6.5),
            placement("factory", "factory", 7, 8),
            placement("repair", "repair_hub", 4, 9),
            placement("command", "command_center", 15, 8),
        ],
    )


def economy_combat_simulation() -> Simulation:
    return Simulation(
        scenario_map(
            "phase5_test",
            "Phase 5 Test",
            (16, 16),
            [
                placement("tank", "light_tank", 2.5, 2.5),
                placement("enemy", "scout", 4.5, 2.5, owner="enemy"),
                placement("factory", "factory", 2, 8),
                placement("repair", "repair_hub", 8, 8),
                placement("generator", "resource_generator", 12, 9),
            ],
        ),
        random_seed=41,
    )


def builder_factory_simulation() -> Simulation:
    game_map = scenario_map(
        "builder_factory_milestone",
        "Builder and factory test map",
        (24, 24),
        [
            placement("factory", "factory", 1, 1),
            placement("factory_2", "factory", 17, 1),
            placement("builder", "builder", 8.5, 8.5),
            placement("builder_2", "builder", 9.5, 8.5),
            placement("scout", "scout", 10.5, 8.5),
            placement("tank", "light_tank", 11.5, 8.5),
        ],
        terrain={
            "default": "grass",
            "rectangles": [[20, 20, 2, 2, "water"]],
        },
    )
    simulation = Simulation(game_map)
    simulation.resources["player"] = 10_000
    return simulation


def interaction_simulation() -> Simulation:
    return Simulation(
        scenario_map(
            "interaction",
            "Interaction",
            (16, 16),
            [
                placement("unit", "scout", 2.5, 2.5),
                placement("tank", "light_tank", 4.5, 2.5),
                placement("factory", "factory", 3, 3),
                placement("enemy", "scout", 12.5, 12.5, owner="enemy"),
                placement("generator", "resource_generator", 10, 3),
            ],
        ),
        random_seed=7,
    )


def growing_factory_simulation(*, enemies: bool = False) -> tuple[Simulation, tuple[str, ...]]:
    game_map = load_example_map()
    game_map = replace(
        game_map,
        entities=tuple(
            entity for entity in game_map.entities if enemies or entity.owner_id == "player"
        )
        + tuple(
            EntitySpec(f"factory_{index}", EntityKind.FACTORY, "player", Point(11, 48 + index * 5))
            for index in range(3)
        ),
    )
    simulation = Simulation(game_map, ambient_enemy_spawns=enemies)
    simulation.resources["player"] = 1_000_000
    production_ids = []
    factories = tuple(
        entity for entity in simulation.entities.values() if entity.kind is EntityKind.FACTORY
    )
    for index, factory in enumerate(factories):
        result = simulation.execute(
            CreateProductionCommand(
                factory.entity_id,
                EntityKind.HEAVY_TANK if enemies and index % 2 else EntityKind.LIGHT_TANK,
                1,
                continuous=True,
                defend_target=rectangle_region(Point(46, 28), Point(52, 35)),
            )
        )
        assert result.accepted and result.automation_id is not None
        production_ids.append(result.automation_id)
    return simulation, tuple(production_ids)
