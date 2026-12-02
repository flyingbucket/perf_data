from __future__ import annotations

from pathlib import Path

from perf_data.features import extract_features
from perf_data.stat import StatRow, write_stat_csv


def _row(event: str, value: int) -> StatRow:
    return StatRow(
        timestamp_mono_ns=100,
        event=event,
        value=value,
        unit="",
        enabled_ns=100,
        running_ns=100,
        enabled_pct=100.0,
    )


def test_extract_features(tmp_path: Path) -> None:
    rows = [
        _row("cpu_core/cycles/u", 2000),
        _row("cpu_core/instructions/u", 3000),
        _row("cpu_core/branches/u", 1000),
        _row("cpu_core/branch-misses/u", 50),
        _row("cpu_core/L1-dcache-loads/u", 4000),
        _row("cpu_core/L1-dcache-load-misses/u", 200),
    ]
    write_stat_csv(tmp_path / "stat.csv", rows)
    meta = {"timing": {"duration_s": 10.0}}

    features = extract_features(tmp_path, meta)
    assert features["cycles"] == 2000
    assert features["ipc"] == 1.5
    assert features["branch_miss_rate"] == 0.05
    assert features["l1_miss_rate"] == 0.05
    assert features["llc_miss_rate"] is None
    assert features["cycles_per_s"] == 200
    assert features["intervals"] == 1


def test_extract_features_accepts_lowercase_amd_events(tmp_path: Path) -> None:
    rows = [
        _row("cycles:u", 1000),
        _row("instructions:u", 2000),
        _row("l1-dcache-loads:u", 400),
        _row("l1-dcache-load-misses:u", 20),
        _row("cache-references:u", 100),
        _row("cache-misses:u", 10),
    ]
    write_stat_csv(tmp_path / "stat.csv", rows)

    features = extract_features(tmp_path, {"timing": {"duration_s": 10.0}})
    assert features["ipc"] == 2.0
    assert features["l1_miss_rate"] == 0.05
    assert features["cache_misses"] == 10
    assert features["cache_miss_rate"] == 0.1
