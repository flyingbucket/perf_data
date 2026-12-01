from __future__ import annotations

from pathlib import Path

from perf_data.stat import (
    event_leaf,
    parse_perf_stat,
    read_stat_csv,
    summarize,
    write_stat_csv,
)

SAMPLE = """\
# started on Sun Nov 29 20:57:13 2026

0.100225824,99233244,,cpu_core/cycles/u,98528618,100.00,,
0.100225824,259608590,,cpu_core/instructions/u,98528618,100.00,,
0.200451648,<not counted>,,cpu_core/cycles/u,0,100.00,,
"""


def test_parse_perf_stat(tmp_path: Path) -> None:
    path = tmp_path / "stat.perf.csv"
    path.write_text(SAMPLE, encoding="utf-8")
    rows = parse_perf_stat(path, start_mono_ns=1000)
    assert len(rows) == 3
    assert rows[0].event == "cpu_core/cycles/u"
    assert rows[0].value == 99233244
    assert rows[0].timestamp_mono_ns == 1000 + 100_225_824
    assert rows[1].running_ns == 98_528_618
    assert rows[2].value is None


def test_event_leaf_handles_modifier_syntaxes() -> None:
    assert event_leaf("cycles") == "cycles"
    assert event_leaf("cycles:u") == "cycles"
    assert event_leaf("cycles:k") == "cycles"
    assert event_leaf("cpu_core/cycles/u") == "cycles"
    assert event_leaf("cpu_core/cycles/") == "cycles"
    assert event_leaf("cpu_core/cycles:u") == "cycles"
    assert event_leaf("dTLB-load-misses:u") == "dTLB-load-misses"


def test_summarize_accepts_colon_modifiers(tmp_path: Path) -> None:
    sample = """\
0.1,2000,,cycles:u,100,100.00,,
0.1,3000,,instructions:u,100,100.00,,
0.2,1500,,cycles:u,100,100.00,,
"""
    summary = summarize(parse_perf_stat(_write(tmp_path, sample), 0))
    assert summary["cycles"] == 3500
    assert summary["instructions"] == 3000


def test_write_and_read_roundtrip(tmp_path: Path) -> None:
    source = tmp_path / "stat.perf.csv"
    source.write_text(SAMPLE, encoding="utf-8")
    rows = parse_perf_stat(source, start_mono_ns=0)
    output = tmp_path / "stat.csv"
    write_stat_csv(output, rows)

    header = output.read_text(encoding="utf-8").splitlines()[0]
    assert header == (
        "timestamp_mono_ns,event,value,unit,enabled_ns,running_ns,enabled_pct"
    )
    loaded = read_stat_csv(output)
    assert [row.event for row in loaded] == [row.event for row in rows]
    assert loaded[0].value == rows[0].value
    assert loaded[2].value is None


def test_reads_legacy_v1_header(tmp_path: Path) -> None:
    path = tmp_path / "stat.csv"
    path.write_text(
        "schema_version,run_id,timestamp_mono_ns,event,value,unit,cpu,pid,tid,"
        "enabled_ns,running_ns,enabled_pct\n"
        "1,run-1,100,cpu_core/cycles/u,10,,0,0,0,100,100,100.00\n",
        encoding="utf-8",
    )
    rows = read_stat_csv(path)
    assert len(rows) == 1
    assert rows[0].value == 10


def test_summarize_rates(tmp_path: Path) -> None:
    rows = parse_perf_stat(_write(tmp_path, SAMPLE), 0)
    summary = summarize(rows)
    assert summary["cycles"] == 99233244
    assert summary["instructions"] == 259608590
    assert summary["ipc"] is not None
    assert summary["enabled_min_pct"] == 100.0
    assert summary["intervals"] == 2


def _write(directory: Path, text: str) -> Path:
    path = directory / "sample.csv"
    path.write_text(text, encoding="utf-8")
    return path


def test_event_leaf_normalizes_modifiers() -> None:
    assert event_leaf("cpu_core/cycles/u") == "cycles"
    assert event_leaf("cpu_core/L1-dcache-loads/") == "L1-dcache-loads"
    assert event_leaf("task-clock:u") == "task-clock"
    assert event_leaf("cpu-migrations:u") == "cpu-migrations"
