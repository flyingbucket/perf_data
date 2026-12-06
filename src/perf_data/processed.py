"""Organize raw stat.csv series into flat per-benchmark parquet datasets.

Read-only over ``data/raw``: values and event names are preserved verbatim.
Only valid runs with complete meta.json and stat.csv are exported; when an
event group has several valid runs, the newest one wins.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import polars as pl

from .config import repo_root
from .stat import CSV_HEADER, read_stat_csv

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
        if meta.get("workload", {}).get("parallel") != "single":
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


ID_COLUMNS = [
    "machine", "spec_config", "benchmark", "size", "run_id", "event_group",
]
PAIRING_COLUMNS = [
    "benchmark", "machine",
    "ref_groups", "test_groups", "ref_pending", "test_pending", "paired",
]


def write_group_parquet(records: list[RunRecord], out_path: Path) -> int:
    """Write one dataset group (machine/config/bench/size) to a parquet file.

    stat.csv values are preserved verbatim; only identity columns are added.
    Returns the number of rows written.
    """

    frames: list[pl.DataFrame] = []
    for record in records:
        rows = read_stat_csv(record.run_dir / "stat.csv")
        data = {col: [getattr(r, col) for r in rows] for col in CSV_HEADER}
        for name, value in zip(
            ID_COLUMNS,
            [record.machine, record.spec_config, record.benchmark,
             record.size, record.run_id, record.event_group],
        ):
            data[name] = [value] * len(rows)
        frames.append(pl.DataFrame(data))
    combined = pl.concat(frames, how="vertical")
    combined = (
        combined.select(ID_COLUMNS + list(CSV_HEADER))
        .sort(["run_id", "timestamp_mono_ns", "event"])
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    combined.write_parquet(out_path, compression="zstd")
    return combined.height


def pairing_table(
    selected: dict[GroupKey, list[RunRecord]],
    pending: dict[tuple[str, str, str], int],
    benchmarks: set[str],
    machines: set[str],
) -> pl.DataFrame:
    """ref/test pairing per benchmark and machine.

    Groups count distinct event groups after dedup; pending counts runs that
    are not yet usable (missing meta or stat). A benchmark is paired when both
    sizes have at least one run.
    """

    by_triple: dict[tuple[str, str, str], list[RunRecord]] = {}
    for key, records in selected.items():
        machine, _config, bench, size = key
        by_triple.setdefault((machine, bench, size), []).extend(records)

    rows: list[dict[str, object]] = []
    for bench in sorted(benchmarks):
        for machine in sorted(machines):
            ref = {r.event_group for r in by_triple.get((machine, bench, "ref"), [])}
            test = {r.event_group for r in by_triple.get((machine, bench, "test"), [])}
            rows.append({
                "benchmark": bench,
                "machine": machine,
                "ref_groups": len(ref),
                "test_groups": len(test),
                "ref_pending": pending.get((machine, bench, "ref"), 0),
                "test_pending": pending.get((machine, bench, "test"), 0),
                "paired": bool(ref) and bool(test),
            })
    return pl.DataFrame(
        rows,
        schema={
            "benchmark": pl.Utf8, "machine": pl.Utf8,
            "ref_groups": pl.Int64, "test_groups": pl.Int64,
            "ref_pending": pl.Int64, "test_pending": pl.Int64,
            "paired": pl.Boolean,
        },
    )


def process_raw(root: Path) -> Path:
    """Organize root/data/raw into root/data/processed and return the latter."""

    raw_root = root / "data" / "raw"
    processed_root = root / "data" / "processed"
    result = scan_raw(raw_root)
    selected = select_latest(result.runs)
    machines = {r.machine for r in result.runs}
    machines |= {key[0] for key in result.pending}

    expected: dict[str, set[str]] = {}
    for key, records in selected.items():
        machine, _config, bench, size = key
        out_path = processed_root / machine / f"{bench}_{size}.parquet"
        write_group_parquet(records, out_path)
        expected.setdefault(machine, set()).add(out_path.name)

    for machine_dir in processed_root.glob("*"):
        if not machine_dir.is_dir():
            continue
        keep = expected.get(machine_dir.name, set())
        for stale in machine_dir.glob("*.parquet"):
            if stale.name not in keep:
                stale.unlink()

    table = pairing_table(selected, result.pending, result.benchmarks, machines)
    table.write_csv(processed_root / "pairing.csv")
    _print_report(table, machines)
    return processed_root


def _print_report(table: pl.DataFrame, machines: set[str]) -> None:
    total = table.height
    complete = table.filter(pl.col("paired")).height
    print(f"pairing: {complete}/{total} benchmark-machine pairs complete")
    for machine in sorted(machines):
        subset = table.filter(pl.col("machine") == machine)
        unpaired = (
            subset.filter(~pl.col("paired"))
            .select("benchmark").to_series().to_list()
        )
        print(f"  {machine}: {subset.filter(pl.col('paired')).height}/"
              f"{subset.height} paired; unpaired: {unpaired}")
    print(table)


def main() -> int:
    process_raw(repo_root())
    return 0
