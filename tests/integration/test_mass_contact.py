"""Mass-weighted contact through ordinary commands, Hold, saves, and current replay."""

from pathlib import Path

import numpy as np
from tests.integration.recovery_checks import RecoveryChecks
from tests.maps import placement, scenario_map

from airts.adapters.persistence import load_simulation, save_simulation
from airts.adapters.replay import capture_replay, run_replay
from airts.contracts.commands import HoldPositionCommand, MoveCommand
from airts.contracts.spatial import Point
from airts.simulation import Simulation
from airts.world.entities import UnitState


def test_heavy_traffic_moves_a_light_holder_more_than_light_traffic_moves_a_heavy_holder(
    tmp_path: Path,
) -> None:
    displacements = []
    for mover, holder in (("heavy_tank", "scout"), ("scout", "heavy_tank")):
        simulation = Simulation(
            scenario_map(
                "mass-contact",
                "Mass contact",
                (16, 12),
                [
                    placement("mover", mover, 5.25, 5.0),
                    placement("holder", holder, 6.0, 5.0),
                ],
            )
        )
        anchor = Point(6.0, 5.0)
        assert simulation.execute(HoldPositionCommand(("holder",))).accepted
        assert simulation.execute(MoveCommand(("mover",), Point(11, 5))).accepted
        oracle = RecoveryChecks(simulation, ("mover", "holder"))
        before = np.array([[5.25, 5.0], [6.0, 5.0]])
        maximum = 0.0
        restored: Simulation | None = None
        for tick in range(15):
            old = before
            before, _ = oracle.advance(before)
            oracle.assert_passive_half_steps(("holder",), old, before)
            maximum = max(maximum, simulation.entities["holder"].position.distance_to(anchor))
            if restored is not None:
                restored.advance()
                assert restored.export_state() == simulation.export_state()
            if tick == 2:
                path = tmp_path / f"{mover}-contact.json"
                save_simulation(simulation, path)
                restored = load_simulation(path)
                assert restored.export_state() == simulation.export_state()
            assert simulation.entities["holder"].hold_anchor == anchor
            assert simulation.entities["holder"].state is UnitState.HOLDING
        assert run_replay(capture_replay(simulation)).export_state() == simulation.export_state()
        assert maximum > 0.01
        displacements.append(maximum)
    assert displacements[0] > displacements[1] * 2
