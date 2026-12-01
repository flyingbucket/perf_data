"""Build the run index parquet from raw metadata."""

from __future__ import annotations

from pathlib import Path

import polars as pl

from .config import benchmark_kind, repo_root, workload_class
from .features import FEATURE_COLUMNS, extract_features
from .util import read_json

INDEX_SCHEMA: dict[str, pl.DataType] = {
    "run_id": pl.String,
    "experiment_key": pl.String,
    "machine": pl.String,
    "spec_config": pl.String,
    "benchmark": pl.String,
    "suite": pl.String,
    "size": pl.String,
    "tune": pl.String,
    "workload_kind": pl.String,
    "workload_parallel": pl.String,
    "workload_class": pl.String,
    "copies": pl.Int64,
    "threads": pl.Int64,
    "affinity": pl.String,
    "profile": pl.String,
    "event_group": pl.String,
    "batch_id": pl.String,
    "repeat": pl.Int64,
    "status": pl.String,
    "quality_flags": pl.String,
    "enabled_min_pct": pl.Float64,
    "start_utc": pl.String,
    "end_utc": pl.String,
    "duration_s": pl.Float64,
    "cycles": pl.Float64,
    "instructions": pl.Float64,
    "ipc": pl.Float64,
    "branches": pl.Float64,
    "branch_misses": pl.Float64,
    "branch_miss_rate": pl.Float64,
    "l1_loads": pl.Float64,
    "l1_misses": pl.Float64,
    "l1_miss_rate": pl.Float64,
    "llc_loads": pl.Float64,
    "llc_misses": pl.Float64,
    "llc_miss_rate": pl.Float64,
    "cache_references": pl.Float64,
    "cache_misses": pl.Float64,
    "cache_miss_rate": pl.Float64,
    "cycles_per_s": pl.Float64,
    "intervals": pl.Int64,
    "perf_version": pl.String,
    "kernel_version": pl.String,
    "governor": pl.String,
    "turbo": pl.String,
    "smt": pl.String,
    "raw_path": pl.String,
}


def collect_rows(root: Path | None = None) -> list[dict[str, object]]:
    root = root or repo_root()
    raw_root = root / "data" / "raw"
    rows: list[dict[str, object]] = []
    if raw_root.is_dir():
        for meta_path in sorted(raw_root.rglob("meta.json")):
            try:
                meta = read_json(meta_path)
                rows.append(_row(meta, meta_path, root))
            except (OSError, KeyError, TypeError, ValueError):
                continue
    return rows


def build_index(root: Path | None = None) -> tuple[Path, int]:
    root = root or repo_root()
    rows = collect_rows(root)
    frame = pl.DataFrame(rows, schema=INDEX_SCHEMA, orient="row")
    output = root / "data" / "index.parquet"
    output.parent.mkdir(parents=True, exist_ok=True)
    frame.write_parquet(output)
    return output, len(rows)


def _row(meta: dict, meta_path: Path, root: Path) -> dict[str, object]:
    software = meta.get("software", {})
    spec = meta.get("spec", {})
    run = meta.get("run", {})
    perf = meta.get("perf", {})
    timing = meta.get("timing", {})
    machine = meta.get("machine", {})
    kind, parallel, copies, threads = _workload(meta, spec, run)
    features = extract_features(meta_path.parent, meta)
    return {
        "run_id": meta["run_id"],
        "experiment_key": meta["experiment_key"],
        "machine": machine.get("name") or machine.get("hostname"),
        "spec_config": spec.get("config_name"),
        "benchmark": spec.get("benchmark"),
        "suite": spec.get("suite"),
        "size": spec.get("size"),
        "tune": spec.get("tune"),
        "workload_kind": kind,
        "workload_parallel": parallel,
        "workload_class": workload_class(kind, parallel),
        "copies": copies,
        "threads": threads,
        "affinity": ",".join(str(cpu) for cpu in run.get("affinity", [])),
        "profile": run.get("profile"),
        "event_group": perf.get("event_group"),
        "batch_id": run.get("batch_id") or "legacy",
        "repeat": run.get("repeat"),
        "status": meta.get("status"),
        "quality_flags": ";".join(meta.get("quality_flags", [])),
        "enabled_min_pct": perf.get("enabled_min_pct"),
        "start_utc": timing.get("start_utc"),
        "end_utc": timing.get("end_utc"),
        "duration_s": timing.get("duration_s"),
        **{name: features[name] for name in FEATURE_COLUMNS},
        "perf_version": software.get("perf_version"),
        "kernel_version": software.get("kernel_version"),
        "governor": software.get("governor"),
        "turbo": software.get("turbo"),
        "smt": software.get("smt"),
        "raw_path": str(meta_path.parent.relative_to(root)),
    }


def _workload(
    meta: dict, spec: dict, run: dict
) -> tuple[str | None, str | None, int | None, int | None]:
    """Read schema v2 workload fields, deriving them for legacy runs."""

    workload = meta.get("workload")
    if isinstance(workload, dict):
        kind = workload.get("kind")
        parallel = workload.get("parallel")
        copies = workload.get("copies")
        threads = workload.get("threads")
        return kind, parallel, copies, threads

    kind = benchmark_kind(str(spec.get("benchmark") or ""))
    copies = run.get("copies") or 1
    threads = run.get("threads") or 1
    if kind == "speed":
        parallel = "multi" if threads > 1 else "single"
    elif kind == "rate":
        parallel = "multi" if copies > 1 else "single"
    else:
        parallel = None
    return kind, parallel, copies, threads
