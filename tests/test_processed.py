"""processed 整理测试：扫描、去重、保真输出与配对。"""
from __future__ import annotations

import json
from pathlib import Path

import polars as pl
import pytest

from perf_data.processed import (
    ProcessedError,
    pairing_table,
    process_raw,
    scan_raw,
    select_latest,
    write_group_parquet,
)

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
    parallel: str = "single",
) -> Path:
    run_dir = raw / machine / config / bench / size / run_id
    run_dir.mkdir(parents=True)
    if meta:
        (run_dir / "meta.json").write_text(json.dumps({
            "run_id": run_id,
            "status": status,
            "perf": {"event_group": group},
            "timing": {"start_utc": start},
            "workload": {"kind": "rate", "parallel": parallel},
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


def test_scan_excludes_multi_workloads(tmp_path):
    raw = tmp_path / "raw"
    make_run(raw, "m1", "505.mcf_r", "ref", "r_single", "base", parallel="single")
    make_run(raw, "m1", "505.mcf_r", "ref", "r_multi", "base", parallel="multi")
    result = scan_raw(raw)
    assert [r.run_id for r in result.runs] == ["r_single"]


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


def test_parquet_verbatim_and_columns(tmp_path):
    raw = tmp_path / "raw"
    make_run(raw, "m1", "505.mcf_r", "ref", "r1", "base")
    selected = select_latest(scan_raw(raw).runs)
    out = tmp_path / "out" / "m1" / "505.mcf_r_ref.parquet"
    n = write_group_parquet(list(selected.values())[0], out)
    df = pl.read_parquet(out)
    assert n == 2
    assert df.columns == [
        "machine", "spec_config", "benchmark", "size", "run_id",
        "event_group", "timestamp_mono_ns", "event", "value", "unit",
        "enabled_ns", "running_ns", "enabled_pct",
    ]
    assert df["event"].to_list() == [
        "cpu_core/cycles/u", "cpu_core/instructions/u",
    ]
    assert df["value"].to_list() == [100, None]
    assert df["machine"].unique().to_list() == ["m1"]


def test_pairing_table_flags_gaps(tmp_path):
    raw = tmp_path / "raw"
    make_run(raw, "m1", "505.mcf_r", "ref", "r1", "base")
    make_run(raw, "m1", "505.mcf_r", "test", "r2", "base")
    make_run(raw, "m2", "505.mcf_r", "ref", "r3", "base")
    make_run(raw, "m2", "523.xalancbmk_r", "ref", "r4", "base", meta=False)
    result = scan_raw(raw)
    selected = select_latest(result.runs)
    table = pairing_table(selected, result.pending, result.benchmarks,
                          {"m1", "m2"})
    row = table.filter(
        (pl.col("benchmark") == "505.mcf_r") & (pl.col("machine") == "m2")
    ).to_dicts()[0]
    assert row["ref_groups"] == 1 and row["test_groups"] == 0
    assert row["paired"] is False
    row523 = table.filter(
        (pl.col("benchmark") == "523.xalancbmk_r")
        & (pl.col("machine") == "m2")
    ).to_dicts()[0]
    assert row523["ref_pending"] == 1


def test_v1_stat_csv_core_columns(tmp_path):
    raw = tmp_path / "raw"
    run = make_run(raw, "m1", "505.mcf_r", "ref", "r1", "base")
    (run / "stat.csv").write_text(
        "schema_version,run_id,timestamp_mono_ns,event,value,unit,"
        "cpu,pid,tid,enabled_ns,running_ns,enabled_pct\n"
        "1,r1,1000,cycles,100,,0,1,1,1000,1000,100.00\n"
    )
    selected = select_latest(scan_raw(raw).runs)
    out = tmp_path / "o.parquet"
    write_group_parquet(list(selected.values())[0], out)
    df = pl.read_parquet(out)
    assert df["event"].to_list() == ["cycles"]
    assert df["value"].to_list() == [100]


def test_process_raw_idempotent_and_cleans_stale(tmp_path):
    raw = tmp_path / "raw"
    make_run(raw, "m1", "505.mcf_r", "ref", "r1", "base")
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "raw").symlink_to(raw)
    out1 = process_raw(tmp_path)
    assert (out1 / "m1" / "505.mcf_r_ref.parquet").is_file()
    assert (out1 / "pairing.csv").is_file()
    first = (out1 / "m1" / "505.mcf_r_ref.parquet").read_bytes()
    process_raw(tmp_path)
    assert (out1 / "m1" / "505.mcf_r_ref.parquet").read_bytes() == first
    import shutil
    shutil.rmtree(raw / "m1" / "gcc16_native_base" / "505.mcf_r")
    process_raw(tmp_path)
    assert not (out1 / "m1" / "505.mcf_r_ref.parquet").exists()
