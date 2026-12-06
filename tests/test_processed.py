"""processed 整理测试：扫描、去重、保真输出与配对。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from perf_data.processed import ProcessedError, scan_raw, select_latest

STAT_HEADER = (
    "timestamp_mono_ns,event,value,unit,enabled_ns,running_ns,enabled_pct\n"
)
STAT_ROWS = (
    "1000,cpu_core/cycles/u,100,,1000,1000,100.00\n"
    "1000,cpu_core/instructions/u,,,1000,1000,100.00\n"
)


def make_run(
    raw: Path,
    machine: str,
    bench: str,
    size: str,
    run_id: str,
    group: str,
    *,
    status: str = "valid",
    start: str = "2026-12-01T00:00:00Z",
    meta: bool = True,
    stat: bool = True,
    config: str = "gcc16_native_base",
) -> Path:
    run_dir = raw / machine / config / bench / size / run_id
    run_dir.mkdir(parents=True)
    if meta:
        (run_dir / "meta.json").write_text(json.dumps({
            "run_id": run_id,
            "status": status,
            "perf": {"event_group": group},
            "timing": {"start_utc": start},
        }))
    if stat:
        (run_dir / "stat.csv").write_text(STAT_HEADER + STAT_ROWS)
    return run_dir


def test_scan_skips_incomplete_and_counts_pending(tmp_path):
    raw = tmp_path / "raw"
    make_run(raw, "m1", "505.mcf_r", "ref", "r1", "base")
    make_run(raw, "m1", "523.xalancbmk_r", "ref", "r2", "base", meta=False)
    make_run(raw, "m1", "505.mcf_r", "ref", "r3", "tlb", stat=False)
    make_run(raw, "m1", "505.mcf_r", "ref", "r4", "cache", status="invalid")
    result = scan_raw(raw)
    assert [r.run_id for r in result.runs] == ["r1"]
    assert result.pending[("m1", "523.xalancbmk_r", "ref")] == 1
    assert result.pending[("m1", "505.mcf_r", "ref")] == 1
    assert "523.xalancbmk_r" in result.benchmarks


def test_scan_excludes_605(tmp_path):
    raw = tmp_path / "raw"
    make_run(raw, "m1", "605.mcf_s", "test", "r1", "base")
    result = scan_raw(raw)
    assert result.runs == []
    assert "605.mcf_s" not in result.benchmarks


def test_select_keeps_latest_per_group(tmp_path):
    raw = tmp_path / "raw"
    make_run(raw, "m1", "505.mcf_r", "ref", "20261201T000000Z_base_r01",
             "base", start="2026-12-01T00:00:00Z")
    make_run(raw, "m1", "505.mcf_r", "ref", "20261205T000000Z_base_r01",
             "base", start="2026-12-05T00:00:00Z")
    make_run(raw, "m1", "505.mcf_r", "ref", "20261205T000000Z_base_r02",
             "base", start="2026-12-05T00:00:00Z")
    make_run(raw, "m1", "505.mcf_r", "ref", "20261205T000000Z_tlb_r01",
             "tlb", start="2026-12-05T00:00:00Z")
    selected = select_latest(scan_raw(raw).runs)
    key = ("m1", "gcc16_native_base", "505.mcf_r", "ref")
    kept = {r.event_group: r.run_id for r in selected[key]}
    assert kept == {
        "base": "20261205T000000Z_base_r02",
        "tlb": "20261205T000000Z_tlb_r01",
    }


def test_select_rejects_mixed_configs(tmp_path):
    raw = tmp_path / "raw"
    make_run(raw, "m1", "505.mcf_r", "ref", "r1", "base", config="cfg_a")
    make_run(raw, "m1", "505.mcf_r", "ref", "r2", "base", config="cfg_b")
    with pytest.raises(ProcessedError):
        select_latest(scan_raw(raw).runs)
