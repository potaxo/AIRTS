r"""Live-window counterparts for visual large-army simulation workloads.

Normal pytest discovery ignores this file because its name does not start with ``test_``. Run it
explicitly, optionally with ``-k`` to select one scenario:

    .\.venv\Scripts\python -m pytest -n 0 -s tests\gui_scenarios\large_army_gui.py

Close a window to finish that scenario.
"""

from __future__ import annotations

from tests.army_scenarios import (
    assembled_simulation,
    choke_simulation,
    head_on_armies,
    large_enemy_building_simulation,
    large_line_simulation,
    large_simulation,
)

from airts.contracts.commands import (
    AttackCommand,
    CreateDefendCommand,
    CreatePatrolCommand,
    CreateRepairAndReturnCommand,
    MoveCommand,
)
from airts.contracts.spatial import Point, rectangle_region
from airts.presentation.app import AirtsApp
from airts.simulation import Simulation
from airts.world.map import load_map_data


def _show(
    simulation: Simulation,
    selected_ids: tuple[str, ...],
    notice: str,
    *,
    inspected_entity_id: str | None = None,
) -> None:
    app = AirtsApp(simulation)
    app.selected_entities.update(selected_ids)
    app.inspected_entity_id = inspected_entity_id
    app.notice = f"{notice} Close the window to finish."
    app.run()


def _delayed_mover_simulation() -> Simulation:
    blockers = [
        {
            "id": f"blocker_{index:03d}",
            "kind": "heavy_tank",
            "owner": "player",
            "position": [20.5 + index % 25, 5.5 + index // 25],
        }
        for index in range(499)
    ]
    return Simulation(
        load_map_data(
            {
                "id": "large_stalled_repath_gui",
                "name": "Large Stalled Repath GUI",
                "width": 60,
                "height": 32,
                "terrain": {"default": "grass", "rectangles": []},
                "entities": [
                    {
                        "id": "mover",
                        "kind": "scout",
                        "owner": "player",
                        "position": [2.5, 15.5],
                    },
                    *blockers,
                ],
            }
        )
    )


def test_thousand_unit_repair_selection_in_gui() -> None:
    simulation, entity_ids = large_simulation(1_000, with_repair_hub=True)
    for entity_id in entity_ids[::100]:
        simulation.entities[entity_id].health = 17
    assert simulation.execute(CreateRepairAndReturnCommand(entity_ids)).accepted
    _show(simulation, entity_ids, "Only ten damaged tanks travel for repair.")


def test_thousand_unit_patrol_in_gui() -> None:
    simulation, entity_ids = large_simulation(1_000)
    target = rectangle_region(Point(60, 5), Point(75, 25))
    assert simulation.execute(CreatePatrolCommand(entity_ids, target)).accepted
    _show(simulation, entity_ids, "1,000 tanks patrol through shared bounded routes.")


def test_thousand_unit_move_cluster_in_gui() -> None:
    simulation, entity_ids = large_simulation(1_000)
    assert simulation.execute(MoveCommand(entity_ids, Point(70.5, 50.5))).accepted
    _show(simulation, entity_ids, "1,000 tanks move into distinct clustered destinations.")


def test_thousand_unit_gathering_point_in_gui() -> None:
    simulation, entity_ids, target = assembled_simulation(1_000)
    assert simulation.execute(
        CreateDefendCommand(entity_ids, target, gathering_point=True)
    ).accepted
    _show(simulation, entity_ids, "1,000 tanks settle into an expanded gathering point.")


def test_thousand_unit_gathering_radius_contraction_in_gui() -> None:
    simulation, entity_ids, target = assembled_simulation(1_000)
    assert simulation.execute(
        CreateDefendCommand(entity_ids, target, gathering_point=True)
    ).accepted
    assert simulation.execute(
        CreateDefendCommand(
            entity_ids[::2],
            rectangle_region(Point(4, 4), Point(6, 6)),
            gathering_point=True,
        )
    ).accepted
    _show(simulation, entity_ids, "Half the army is reassigned and both radii contract.")


def test_five_hundred_unit_line_defense_in_gui() -> None:
    simulation, entity_ids, target = large_line_simulation()
    assert simulation.execute(CreateDefendCommand(entity_ids, target)).accepted
    _show(simulation, entity_ids, "500 tanks distribute evenly across a long defense line.")


def test_five_hundred_unit_line_patrol_in_gui() -> None:
    simulation, entity_ids, target = large_line_simulation()
    assert simulation.execute(CreatePatrolCommand(entity_ids, target)).accepted
    _show(simulation, entity_ids, "500 tanks patrol across a long shared line.")


def test_five_hundred_unit_repair_travel_in_gui() -> None:
    simulation, entity_ids = large_simulation(500, with_repair_hub=True)
    for entity_id in entity_ids:
        simulation.entities[entity_id].health = 17
    assert simulation.execute(CreateRepairAndReturnCommand(entity_ids)).accepted
    _show(simulation, entity_ids, "500 damaged tanks share bounded repair routing.")


def test_delayed_unit_behind_large_blocker_group_in_gui() -> None:
    simulation = _delayed_mover_simulation()
    assert simulation.execute(MoveCommand(("mover",), Point(55.5, 15.5))).accepted
    _show(
        simulation,
        ("mover",),
        "One scout routes through 499 heavy-tank blockers without a repath storm.",
    )


def test_thousand_unit_enemy_focus_attack_in_gui() -> None:
    simulation, entity_ids = large_simulation(1_000)
    enemy_id = entity_ids[-1]
    simulation.entities[enemy_id].owner_id = "enemy"
    attackers = entity_ids[:-1]
    simulation.entities[enemy_id].health = 1_000_000
    assert simulation.execute(AttackCommand(attackers, enemy_id)).accepted
    _show(
        simulation,
        attackers,
        "999 tanks focus one durable enemy with a generous visible hit area.",
        inspected_entity_id=enemy_id,
    )


def test_five_hundred_unit_choke_in_gui() -> None:
    simulation, entity_ids = choke_simulation()
    assert simulation.execute(MoveCommand(entity_ids, Point(70.5, 20.5))).accepted
    _show(simulation, entity_ids, "500 tanks maintain flow through a narrow choke.")


def test_deterministic_hundred_unit_choke_in_gui() -> None:
    simulation, entity_ids = choke_simulation(100)
    assert simulation.execute(MoveCommand(entity_ids, Point(70.5, 20.5))).accepted
    _show(simulation, entity_ids, "Seeded 100-tank choke run for deterministic inspection.")


def test_thousand_unit_enemy_factory_focus_attack_in_gui() -> None:
    simulation, entity_ids = large_enemy_building_simulation()
    simulation.entities["enemy_factory"].health = 1_000_000
    assert simulation.execute(AttackCommand(entity_ids, "enemy_factory")).accepted
    _show(
        simulation,
        entity_ids,
        "999 tanks focus the durable enemy factory footprint.",
        inspected_entity_id="enemy_factory",
    )


def test_two_large_head_on_armies_in_gui() -> None:
    simulation, eastbound, westbound = head_on_armies()
    assert simulation.execute(MoveCommand(eastbound, Point(70.5, 20.5))).accepted
    assert simulation.execute(MoveCommand(westbound, Point(9.5, 20.5))).accepted
    _show(
        simulation,
        eastbound + westbound,
        "Two 150-tank armies pass head-on without a global freeze.",
    )
