"""Time a fixed window of a local AIRTS save without changing that file."""

import argparse
import gc
import hashlib
import json
import platform
import sys
from datetime import UTC, datetime
from math import ceil
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from typing import Any

from airts import Simulation
from airts.adapters.persistence import load_simulation, save_simulation

GC_THRESHOLDS = (20_000, 10, 10)
BUDGET_MS = 1000 / Simulation.TICKS_PER_SECOND


def summary(samples: list[float]) -> dict[str, float]:
    ordered = sorted(samples)
    average = mean(samples)
    return {
        "mean_ms": average,
        "p50_ms": ordered[ceil(len(samples) * 0.50) - 1],
        "p95_ms": ordered[ceil(len(samples) * 0.95) - 1],
        "p99_ms": ordered[ceil(len(samples) * 0.99) - 1],
        "max_ms": ordered[-1],
        "ticks_per_second": 1000 / average,
        "over_budget": sum(ms > BUDGET_MS for ms in samples),
    }


def advance(world: Simulation) -> float:
    tick = world.tick
    start = perf_counter_ns()
    world.advance()
    elapsed = (perf_counter_ns() - start) / 1_000_000
    if world.tick != tick + 1:
        raise ValueError(f"Simulation stopped at tick {tick}. Choose a shorter window.")
    return elapsed


def measure(save: Path, ticks: int, warmup: int, output: Path) -> dict[str, object]:
    if warmup:
        warm = load_simulation(save, record_history=False)
        for _ in range(warmup):
            advance(warm)
        del warm
    gc.collect()
    world = load_simulation(save, record_history=False)
    start = world.tick
    initial_count = len(world.entities)
    samples = []
    trace = []
    for _ in range(ticks):
        cells = world.navigation_expanded_cell_count
        ms = advance(world)
        samples.append(ms)
        trace.append(
            {
                "tick": world.tick,
                "ms": ms,
                "entities": len(world.entities),
                "movement_attempts": world.movement_step_attempt_count,
                "replans": world.movement_replan_count,
                "expanded_cells": world.navigation_expanded_cell_count - cells,
                "collision_checks": world.collision_pair_check_count,
                "contact_candidates": world.contact_candidate_count,
                "coordination_work": world.contact_coordination_work,
            }
        )
    stats = summary(samples)
    # Validate restoration outside the timing window. Never overwrite a user save.
    with TemporaryDirectory(dir=output) as directory:
        copy = Path(directory) / "roundtrip.json"
        save_simulation(world, copy)
        restored = load_simulation(copy, record_history=False)
        state = world.export_state()
        if state != restored.export_state():
            raise ValueError("Exported state changed across save and load")
        if restored.match_result is None:
            advance(restored)
    return {
        "start_tick": start,
        "end_tick": world.tick,
        "initial_entities": initial_count,
        "final_entities": len(world.entities),
        "restored_through_tick": restored.tick,
        "state_sha256": hashlib.sha256(json.dumps(state, sort_keys=True).encode()).hexdigest(),
        "summary": stats,
        "p95_under_budget": stats["p95_ms"] < BUDGET_MS,
        "trace": trace,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("save", type=Path)
    parser.add_argument("--ticks", type=int, default=240)
    parser.add_argument("--warmup", type=int, default=5)
    parser.add_argument("--baseline", type=Path, help="Compare with a previous JSON report")
    parser.add_argument("--require-realtime", action="store_true", help="Fail if p95 >= 100 ms")
    args = parser.parse_args()
    if args.ticks < 1 or args.warmup < 0:
        parser.error("ticks must be positive and warmup cannot be negative")
    with args.save.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    settings = {
        "save_sha256": digest,
        "ticks": args.ticks,
        "warmup": args.warmup,
        "budget_ms": BUDGET_MS,
        "history": False,
        "gc": list(GC_THRESHOLDS),
    }
    baseline = None
    if args.baseline:
        baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
        if baseline.get("settings") != settings or "summary" not in baseline:
            parser.error("Baseline must be a completed run with the same save and settings")
    output = Path("outputs/benchmarks")
    output.mkdir(parents=True, exist_ok=True)
    report = output / datetime.now(UTC).strftime("save-%Y%m%d-%H%M%S-%f.json")
    print(report, flush=True)
    data: dict[str, Any] = {
        "settings": settings,
        "python": sys.version,
        "os": platform.platform(),
        "cpu": platform.processor(),
    }
    previous = gc.get_threshold()
    try:
        gc.set_threshold(*GC_THRESHOLDS)
        data.update(measure(args.save, args.ticks, args.warmup, output))
        with args.save.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                raise ValueError("Source save changed during measurement")
        if baseline:
            data["comparison"] = {
                "baseline": args.baseline.name,
                "same_end_state": baseline["state_sha256"] == data["state_sha256"],
                "delta": {k: v - baseline["summary"][k] for k, v in data["summary"].items()},
            }
    except Exception as error:
        data["error"] = str(error)
        raise
    finally:
        gc.set_threshold(*previous)
        with report.open("x", encoding="utf-8") as stream:
            json.dump(data, stream, indent=2, allow_nan=False)
    print(json.dumps(data["summary"], indent=2))
    print("P95 under budget:", data["p95_under_budget"])
    if baseline:
        print(json.dumps(data["comparison"], indent=2))
    if args.require_realtime and not data["p95_under_budget"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
