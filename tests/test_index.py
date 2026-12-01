from __future__ import annotations

import json
from pathlib import Path

import polars as pl

from perf_data.index import build_index


def _meta(run_id: str, status: str = "valid") -> dict:
    return {
        "run_id": run_id,
        "experiment_key": "magi_tp/gcc/505.mcf_r/test/single_p/r01",
        "status": status,
        "quality_flags": [],
        "machine": {"name": "magi_tp", "hostname": "MAGI-tp"},
        "software": {
            "perf_version": "perf 1",
            "kernel_version": "6.0",
            "governor": "performance",
            "turbo": "on",
            "smt": "on",
        },
        "spec": {
            "suite": "SPEC CPU2017",
            "config_name": "gcc16_native_base",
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
        "run": {"affinity": [0], "profile": "single_p", "repeat": 1},
        "perf": {"event_group": "base", "enabled_min_pct": 100.0},
        "timing": {
            "start_utc": "2026-11-29T12:00:00Z",
            "end_utc": "2026-11-29T12:00:21Z",
            "duration_s": 21.0,
        },
    }


def test_build_index_writes_parquet(tmp_path: Path) -> None:
    run_dir = tmp_path / "data/raw/magi_tp/gcc/505.mcf_r/test/run-1"
    run_dir.mkdir(parents=True)
    (run_dir / "meta.json").write_text(json.dumps(_meta("run-1")), encoding="utf-8")
    broken = tmp_path / "data/raw/magi_tp/gcc/505.mcf_r/test/run-2"
    broken.mkdir(parents=True)
    (broken / "meta.json").write_text("{}", encoding="utf-8")

    output, count = build_index(tmp_path)
    assert count == 1
    frame = pl.read_parquet(output)
    assert frame.height == 1
    assert frame["run_id"][0] == "run-1"
    assert frame["affinity"][0] == "0"
    assert frame["workload_class"][0] == "rate_single"
    assert frame["threads"][0] == 1
    assert frame["raw_path"][0].endswith("run-1")
