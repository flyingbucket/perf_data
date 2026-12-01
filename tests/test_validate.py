from __future__ import annotations

from pathlib import Path

from perf_data.config import Profile
from perf_data.stat import StatRow, write_stat_csv
from perf_data.validate import validate_run

EVENTS = ["cpu_core/cycles/", "cpu_core/instructions/"]


def _profile() -> Profile:
    return Profile.model_validate(
        {
            "name": "single_p",
            "workload": {
                "kind": "rate",
                "parallel": "single",
                "copies": 1,
            },
            "run": {"size": "test", "affinity": [0]},
            "perf": {"groups": ["base"], "interval_ms": 100},
        }
    )


def _meta(
    enabled_pct: float = 100.0, exit_code: int = 0, timed_out: bool = False
) -> dict:
    return {
        "validation": {
            "exit_code": exit_code,
            "timed_out": timed_out,
            "output_match": True,
            "enabled_min_pct": enabled_pct,
            "cpu_migrations": None,
        },
        "perf": {"events": EVENTS, "enabled_min_pct": enabled_pct},
        "timing": {"start_mono_ns": 0},
        "software": {"governor": "performance"},
        "machine": {"governor": "performance"},
    }


def _write_run(tmp_path: Path, enabled_pct: float = 100.0) -> Path:
    rows = [
        StatRow(
            timestamp_mono_ns=100,
            event="cpu_core/cycles/u",
            value=1000,
            unit="",
            enabled_ns=100,
            running_ns=100,
            enabled_pct=enabled_pct,
        ),
        StatRow(
            timestamp_mono_ns=100,
            event="cpu_core/instructions/u",
            value=800,
            unit="",
            enabled_ns=100,
            running_ns=100,
            enabled_pct=enabled_pct,
        ),
    ]
    write_stat_csv(tmp_path / "stat.csv", rows)
    (tmp_path / "system.csv").write_text(
        "timestamp_mono_ns,metric,value,unit\n1,mem.total,1,KiB\n",
        encoding="utf-8",
    )
    return tmp_path


def test_valid_run(tmp_path: Path) -> None:
    run_dir = _write_run(tmp_path)
    result = validate_run(_meta(), _profile(), run_dir, EVENTS)
    assert result.status == "valid"
    assert result.quality_flags == []


def test_user_only_event_names_are_matched(tmp_path: Path) -> None:
    rows = [
        StatRow(
            timestamp_mono_ns=100,
            event="cycles:u",
            value=1000,
            unit="",
            enabled_ns=100,
            running_ns=100,
            enabled_pct=100.0,
        ),
        StatRow(
            timestamp_mono_ns=100,
            event="instructions:u",
            value=800,
            unit="",
            enabled_ns=100,
            running_ns=100,
            enabled_pct=100.0,
        ),
    ]
    write_stat_csv(tmp_path / "stat.csv", rows)
    (tmp_path / "system.csv").write_text(
        "timestamp_mono_ns,metric,value,unit\n1,mem.total,1,KiB\n",
        encoding="utf-8",
    )
    result = validate_run(_meta(), _profile(), tmp_path, ["cycles", "instructions"])
    assert result.status == "valid"
    assert result.quality_flags == []


def test_multiplexing_warns(tmp_path: Path) -> None:
    run_dir = _write_run(tmp_path, enabled_pct=95.0)
    result = validate_run(_meta(enabled_pct=95.0), _profile(), run_dir, EVENTS)
    assert result.status == "warn"
    assert "multiplexing" in result.quality_flags


def test_heavy_multiplexing_is_invalid(tmp_path: Path) -> None:
    run_dir = _write_run(tmp_path, enabled_pct=80.0)
    result = validate_run(_meta(enabled_pct=80.0), _profile(), run_dir, EVENTS)
    assert result.status == "invalid"
    assert "heavy_multiplexing" in result.quality_flags


def test_missing_event_is_invalid(tmp_path: Path) -> None:
    run_dir = _write_run(tmp_path)
    result = validate_run(_meta(), _profile(), run_dir, EVENTS + ["cpu_core/branches/"])
    assert result.status == "invalid"
    assert "missing_events" in result.quality_flags


def test_nonzero_exit_is_invalid(tmp_path: Path) -> None:
    run_dir = _write_run(tmp_path)
    result = validate_run(_meta(exit_code=1), _profile(), run_dir, EVENTS)
    assert result.status == "invalid"
    assert "nonzero_exit" in result.quality_flags


def test_tail_not_counted_rows_are_ignored(tmp_path: Path) -> None:
    run_dir = _write_run(tmp_path)
    with (run_dir / "stat.csv").open("a", encoding="utf-8") as handle:
        handle.write("200,cpu_core/cycles/u,,,0,0,100.00\n")
    result = validate_run(_meta(), _profile(), run_dir, EVENTS)
    assert result.status == "valid"
    assert "event_not_counted" not in result.quality_flags


def test_event_with_no_values_warns(tmp_path: Path) -> None:
    run_dir = _write_run(tmp_path)
    with (run_dir / "stat.csv").open("a", encoding="utf-8") as handle:
        handle.write("200,cpu_core/branches/u,,,0,0,100.00\n")
    result = validate_run(_meta(), _profile(), run_dir, EVENTS + ["cpu_core/branches/"])
    assert "event_not_counted" in result.quality_flags
