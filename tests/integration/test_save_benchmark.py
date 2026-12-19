"""Exercise the local benchmark without requiring a player's save or fast hardware."""

import gc
import json
import sys
from pathlib import Path

import pytest
from tools import benchmark_save

from airts import Simulation, load_example_map
from airts.adapters.persistence import save_simulation


def test_window_restores_save_and_rejects_incomparable_results(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    save = tmp_path / "player.json"
    world = Simulation(load_example_map())
    world.advance(2)
    save_simulation(world, save)
    original = save.read_bytes()
    thresholds = gc.get_threshold()
    command = ["benchmark_save", str(save), "--ticks", "3", "--warmup", "1"]
    monkeypatch.setattr(sys, "argv", command)
    benchmark_save.main()

    reports = tmp_path / "outputs" / "benchmarks"
    (baseline,) = reports.glob("*.json")
    data = json.loads(baseline.read_text(encoding="utf-8"))
    assert data["start_tick"] == 2
    assert [row["tick"] for row in data["trace"]] == [3, 4, 5]
    assert data["end_tick"] == 5
    assert data["restored_through_tick"] == 6
    assert data["summary"]["max_ms"] == max(row["ms"] for row in data["trace"])

    compare = [*command, "--baseline", str(baseline)]
    monkeypatch.setattr(sys, "argv", compare)
    benchmark_save.main()
    (second,) = set(reports.glob("*.json")) - {baseline}
    result = json.loads(second.read_text(encoding="utf-8"))
    assert result["comparison"]["delta"]["mean_ms"] == pytest.approx(
        result["summary"]["mean_ms"] - data["summary"]["mean_ms"]
    )
    monkeypatch.setattr(sys, "argv", [*compare, "--ticks", "4"])
    with pytest.raises(SystemExit) as rejected:
        benchmark_save.main()
    assert rejected.value.code == 2
    assert gc.get_threshold() == thresholds
    assert save.read_bytes() == original


def test_tail_latency_is_visible_even_when_mean_is_under_budget() -> None:
    stats = benchmark_save.summary([110, 120, *([50] * 18)])
    assert stats["mean_ms"] < benchmark_save.BUDGET_MS
    assert stats["p50_ms"] == 50
    assert stats["p95_ms"] == 110
    assert stats["p99_ms"] == 120
    assert stats["over_budget"] == 2
