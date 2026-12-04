from __future__ import annotations

import json
from pathlib import Path

import polars as pl

from perf_data.index import build_index
from perf_data.stat import StatRow, write_stat_csv
from perf_data.summary import build_summary


def _meta(run_id: str, repeat: int, affinity: list[int] | None = None) -> dict:
    return {
        "run_id": run_id,
        "experiment_key": f"magi_tp/gcc/505.mcf_r/test/single_p/batch-1/r{repeat:02d}",
        "status": "valid",
        "quality_flags": [],
        "machine": {"name": "magi_tp"},
        "software": {"perf_version": "perf 1", "kernel_version": "6.0"},
        "spec": {
            "suite": "SPEC CPU2017",
            "config_name": "gcc",
            "benchmark": "505.mcf_r",
            "size": "test",
            "tune": "base",
        },
        "workload": {
            "kind": "rate",
            "parallel": "single",
            "class": "rate_single",
            "copies": 1,
            "threads": 1,
        },
        "run": {
            "affinity": affinity if affinity is not None else [0],
            "profile": "single_p",
            "repeat": repeat,
            "batch_id": "batch-1",
        },
        "perf": {"event_group": "base", "enabled_min_pct": 100.0},
        "timing": {"duration_s": float(10 + repeat)},
    }


def _run(tmp_path: Path, repeat: int, affinity: list[int] | None = None) -> Path:
    run_dir = tmp_path / f"data/raw/magi_tp/gcc/505.mcf_r/test/run-{repeat}"
    run_dir.mkdir(parents=True)
    run_id = f"run-{repeat}"
    (run_dir / "meta.json").write_text(
        json.dumps(_meta(run_id, repeat, affinity)), encoding="utf-8"
    )
    rows = [
        StatRow(
            timestamp_mono_ns=1,
            event="cpu_core/cycles/u",
            value=1000,
            unit="",
            enabled_ns=1,
            running_ns=1,
            enabled_pct=100.0,
        ),
        StatRow(
            timestamp_mono_ns=1,
            event="cpu_core/instructions/u",
            value=1000 + repeat * 100,
            unit="",
            enabled_ns=1,
            running_ns=1,
            enabled_pct=100.0,
        ),
    ]
    write_stat_csv(run_dir / "stat.csv", rows)
    return run_dir


def test_summary_aggregates_repeats(tmp_path: Path) -> None:
    _run(tmp_path, 1)
    _run(tmp_path, 2)
    build_index(tmp_path)
    output, groups = build_summary(tmp_path)

    assert groups == 1
    frame = pl.read_parquet(output)
    assert frame["runs"][0] == 2
    assert frame["valid_runs"][0] == 2
    assert frame["mean_ipc"][0] == 1.15
    assert frame["std_ipc"][0] is not None
    assert abs(frame["var_ipc"][0] - 0.005) < 1e-12
    assert frame["batch_id"][0] == "batch-1"


def test_summary_aggregates_parallel_repeats_across_cores(tmp_path: Path) -> None:
    for repeat, cpu in ((1, 0), (2, 2), (3, 4)):
        _run(tmp_path, repeat, affinity=[cpu])
    build_index(tmp_path)
    output, groups = build_summary(tmp_path)

    assert groups == 1
    frame = pl.read_parquet(output)
    assert frame["runs"][0] == 3
    assert frame["valid_runs"][0] == 3
    assert frame["std_ipc"][0] is not None
    assert abs(frame["var_ipc"][0] - 0.01) < 1e-12
    assert frame["affinity"][0] == "0,2,4"
