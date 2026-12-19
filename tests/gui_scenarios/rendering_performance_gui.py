r"""Live-window counterparts for visual rendering performance workloads.

Normal pytest discovery ignores this file because its name does not start with ``test_``. Run all
windows explicitly with:

    .\.venv\Scripts\python -m pytest -n 0 -s tests\gui_scenarios\rendering_performance_gui.py

Use ``-k`` to select one scenario. Close a window to finish that scenario.
"""

from __future__ import annotations

from tests.army_scenarios import battle_simulation, thousand_tank_simulation
from tests.scout_scenario import head_on_scout_simulation

from airts.contracts.commands import CreateDefendCommand, CreatePatrolCommand, MoveCommand
from airts.contracts.spatial import Point, PolylineTarget, rectangle_region
from airts.presentation.app import AirtsApp
from airts.simulation import Simulation
from airts.world.map import load_map_data

DISPLAY_SIZE = (3840, 2160)


def _show(
    simulation: Simulation,
    selected_ids: tuple[str, ...],
    notice: str,
    *,
    display_size: tuple[int, int] | None = None,
    inspected_entity_id: str | None = None,
    active_target: PolylineTarget | None = None,
) -> None:
    app = AirtsApp(simulation)
    if display_size is not None:
        app.resize_layout(display_size)
    app.selected_entities.update(selected_ids)
    app.inspected_entity_id = inspected_entity_id
    app.active_target = active_target
    app.notice = f"{notice} Close the window to finish."
    app.run()


def test_thousand_selected_units_move_in_gui() -> None:
    simulation, entity_ids = thousand_tank_simulation()
    assert simulation.execute(MoveCommand(entity_ids, Point(70.5, 50.5))).accepted
    _show(simulation, entity_ids, "1,000 selected tanks execute one move order.")


def test_thousand_selected_units_patrol_in_gui() -> None:
    simulation, entity_ids = thousand_tank_simulation()
    target = rectangle_region(Point(56, 5), Point(76, 55))
    assert simulation.execute(CreatePatrolCommand(entity_ids, target)).accepted
    _show(simulation, entity_ids, "1,000 selected tanks patrol a large region.")


def test_thousand_selected_units_defend_in_gui() -> None:
    simulation, entity_ids = thousand_tank_simulation()
    target = rectangle_region(Point(56, 5), Point(76, 55))
    assert simulation.execute(CreateDefendCommand(entity_ids, target)).accepted
    _show(simulation, entity_ids, "1,000 selected tanks defend a large region.")


def test_native_four_k_thousand_scout_head_on_collision_in_gui() -> None:
    simulation, eastbound, westbound = head_on_scout_simulation()
    assert simulation.execute(MoveCommand(eastbound, Point(70.5, 30.5))).accepted
    assert simulation.execute(MoveCommand(westbound, Point(9.5, 30.5))).accepted
    _show(
        simulation,
        eastbound + westbound,
        "Native-4K OpenGL head-on movement with 1,000 scouts.",
        display_size=DISPLAY_SIZE,
    )


def test_opengl_detailed_health_and_selection_feedback_in_gui() -> None:
    simulation = Simulation(
        load_map_data(
            {
                "id": "opengl_detail_gui",
                "name": "OpenGL Detail GUI",
                "width": 12,
                "height": 12,
                "terrain": {"default": "grass", "rectangles": []},
                "entities": [
                    {
                        "id": "selected_scout",
                        "kind": "scout",
                        "owner": "player",
                        "position": [3.5, 3.5],
                    },
                    {
                        "id": "enemy_scout",
                        "kind": "scout",
                        "owner": "enemy",
                        "position": [7.5, 7.5],
                    },
                    {
                        "id": "factory",
                        "kind": "factory",
                        "owner": "player",
                        "position": [8, 2],
                    },
                ],
            }
        )
    )
    _show(
        simulation,
        ("selected_scout",),
        "Inspect health bars and the selected-unit outline.",
        display_size=DISPLAY_SIZE,
        inspected_entity_id="enemy_scout",
    )


def test_opengl_projectile_feedback_in_gui() -> None:
    simulation = Simulation(
        load_map_data(
            {
                "id": "opengl_projectile_gui",
                "name": "OpenGL Projectile GUI",
                "width": 12,
                "height": 12,
                "terrain": {"default": "grass", "rectangles": []},
                "entities": [
                    {
                        "id": "player_scout",
                        "kind": "scout",
                        "owner": "player",
                        "position": [3.5, 3.5],
                    },
                    {
                        "id": "enemy_scout",
                        "kind": "scout",
                        "owner": "enemy",
                        "position": [6.5, 3.5],
                    },
                ],
            }
        )
    )
    _show(
        simulation,
        ("player_scout",),
        "Two scouts exchange live GPU-batched projectiles.",
        display_size=DISPLAY_SIZE,
        inspected_entity_id="enemy_scout",
    )


def test_gpu_interpolated_scout_motion_in_gui() -> None:
    simulation = Simulation(
        load_map_data(
            {
                "id": "gpu_interpolation_gui",
                "name": "GPU Interpolation GUI",
                "width": 20,
                "height": 12,
                "terrain": {"default": "grass", "rectangles": []},
                "entities": [
                    {
                        "id": "scout",
                        "kind": "scout",
                        "owner": "player",
                        "position": [2.5, 5.5],
                    }
                ],
            }
        )
    )
    assert simulation.execute(MoveCommand(("scout",), Point(17.5, 5.5))).accepted
    _show(
        simulation,
        ("scout",),
        "Inspect smooth GPU interpolation between fixed simulation ticks.",
        display_size=DISPLAY_SIZE,
    )


def test_sustained_mixed_thousand_unit_battle_in_gui() -> None:
    simulation, player_ids, enemy_ids = battle_simulation()
    target = PolylineTarget((Point(36, 18), Point(44, 42)))
    defended = simulation.execute(
        CreateDefendCommand(
            player_ids,
            target,
            title="Hold the center against the enemy army",
            original_instruction="Defend this line with the selected army.",
        )
    )
    assert defended.accepted
    assert simulation.execute(MoveCommand(enemy_ids, Point(17.5, 30.5), "enemy")).accepted
    _show(
        simulation,
        player_ids,
        "Sustained 500-vs-500 mixed-unit battle.",
        display_size=DISPLAY_SIZE,
        inspected_entity_id="enemy_0000",
        active_target=target,
    )
