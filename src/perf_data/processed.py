"""Organize raw stat.csv series into flat per-benchmark parquet datasets.

Read-only over ``data/raw``: values and event names are preserved verbatim.
Only valid runs with complete meta.json and stat.csv are exported; when an
event group has several valid runs, the newest one wins.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

EXCLUDED_BENCHMARKS = {"605.mcf_s"}

GroupKey = tuple[str, str, str, str]


class ProcessedError(RuntimeError):
    """Raised when raw data cannot be organized unambiguously."""


@dataclass(frozen=True)
class RunRecord:
    machine: str
    spec_config: str
    benchmark: str
    size: str
    run_id: str
    event_group: str
    start_utc: str
    run_dir: Path


@dataclass
class ScanResult:
    runs: list[RunRecord] = field(default_factory=list)
    pending: dict[tuple[str, str, str], int] = field(default_factory=dict)
    benchmarks: set[str] = field(default_factory=set)


def scan_raw(raw_root: Path) -> ScanResult:
    """Walk raw/<machine>/<config>/<bench>/<size>/<run> directories.

    Runs without a readable meta.json or without stat.csv are counted as
    pending (unfinished collection or transfer). Invalid runs are dropped.
    """

    result = ScanResult()
    for run_dir in sorted(raw_root.glob("*/*/*/*/*")):
        if not run_dir.is_dir():
            continue
        machine, config, bench, size, _run = run_dir.relative_to(raw_root).parts
        if bench in EXCLUDED_BENCHMARKS:
            continue
        result.benchmarks.add(bench)
        key = (machine, bench, size)
        try:
            meta = json.loads((run_dir / "meta.json").read_text())
        except (OSError, json.JSONDecodeError):
            meta = None
        if not isinstance(meta, dict) or not (run_dir / "stat.csv").is_file():
            result.pending[key] = result.pending.get(key, 0) + 1
            continue
        if meta.get("status") != "valid":
            continue
        result.runs.append(
            RunRecord(
                machine=machine,
                spec_config=config,
                benchmark=bench,
                size=size,
                run_id=meta.get("run_id") or run_dir.name,
                event_group=meta.get("perf", {}).get("event_group", ""),
                start_utc=meta.get("timing", {}).get("start_utc", ""),
                run_dir=run_dir,
            )
        )
    return result


def select_latest(runs: list[RunRecord]) -> dict[GroupKey, list[RunRecord]]:
    """Keep the newest valid run per event group within each dataset group.

    Raises ProcessedError when one machine/benchmark/size spans several
    spec configs: mixing them into one parquet would be silent corruption.
    """

    configs: dict[tuple[str, str, str], set[str]] = {}
    for record in runs:
        configs.setdefault(
            (record.machine, record.benchmark, record.size), set()
        ).add(record.spec_config)
    for (machine, bench, size), cfgs in sorted(configs.items()):
        if len(cfgs) > 1:
            raise ProcessedError(
                f"multiple spec configs for {machine}/{bench}/{size}: "
                f"{sorted(cfgs)}"
            )

    groups: dict[GroupKey, dict[str, RunRecord]] = {}
    for record in runs:
        key: GroupKey = (
            record.machine, record.spec_config, record.benchmark, record.size
        )
        by_group = groups.setdefault(key, {})
        current = by_group.get(record.event_group)
        if current is None or (record.start_utc, record.run_id) > (
            current.start_utc, current.run_id
        ):
            by_group[record.event_group] = record
    return {
        key: sorted(by_group.values(), key=lambda r: r.event_group)
        for key, by_group in sorted(groups.items())
    }
