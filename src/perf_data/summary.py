"""Aggregate repeat runs into per-experiment summary statistics."""

from __future__ import annotations

from pathlib import Path

import polars as pl

from .config import repo_root
from .index import INDEX_SCHEMA, collect_rows

GROUP_COLUMNS = [
    "machine",
    "spec_config",
    "benchmark",
    "size",
    "tune",
    "workload_kind",
    "workload_parallel",
    "workload_class",
    "copies",
    "threads",
    "profile",
    "event_group",
    "batch_id",
]

_GROUP_TYPES: dict[str, pl.DataType] = {
    name: (pl.Int64 if name in ("copies", "threads") else pl.String)
    for name in GROUP_COLUMNS
}
# affinity is an aggregated descriptor (union of the run cores), not a group
# key: parallel repeats of one batch land on different pool slots.
_GROUP_TYPES["affinity"] = pl.String

SUMMARY_SCHEMA: dict[str, pl.DataType] = {
    **_GROUP_TYPES,
    "runs": pl.Int64,
    "valid_runs": pl.Int64,
    "invalid_runs": pl.Int64,
    "mean_ipc": pl.Float64,
    "std_ipc": pl.Float64,
    "var_ipc": pl.Float64,
    "mean_branch_miss_rate": pl.Float64,
    "std_branch_miss_rate": pl.Float64,
    "var_branch_miss_rate": pl.Float64,
    "mean_l1_miss_rate": pl.Float64,
    "std_l1_miss_rate": pl.Float64,
    "var_l1_miss_rate": pl.Float64,
    "mean_llc_miss_rate": pl.Float64,
    "std_llc_miss_rate": pl.Float64,
    "var_llc_miss_rate": pl.Float64,
    "mean_duration_s": pl.Float64,
    "std_duration_s": pl.Float64,
    "var_duration_s": pl.Float64,
    "min_enabled_pct": pl.Float64,
}


def build_summary(root: Path | None = None) -> tuple[Path, int]:
    root = root or repo_root()
    rows = collect_rows(root)
    frame = pl.DataFrame(rows, schema=INDEX_SCHEMA, orient="row")
    if frame.height:
        valid = pl.col("status") == "valid"
        summary = frame.group_by(GROUP_COLUMNS, maintain_order=True).agg(
            pl.col("affinity")
            .str.split(",")
            .explode()
            .filter(pl.col("affinity") != "")
            .cast(pl.Int64)
            .unique()
            .sort()
            .cast(pl.String)
            .str.join(",")
            .alias("affinity"),
            pl.len().cast(pl.Int64).alias("runs"),
            valid.sum().cast(pl.Int64).alias("valid_runs"),
            (pl.col("status") == "invalid").sum().cast(pl.Int64).alias("invalid_runs"),
            pl.col("ipc").filter(valid).mean().alias("mean_ipc"),
            pl.col("ipc").filter(valid).std(ddof=1).alias("std_ipc"),
            pl.col("ipc").filter(valid).var(ddof=1).alias("var_ipc"),
            pl.col("branch_miss_rate")
            .filter(valid)
            .mean()
            .alias("mean_branch_miss_rate"),
            pl.col("branch_miss_rate")
            .filter(valid)
            .std(ddof=1)
            .alias("std_branch_miss_rate"),
            pl.col("branch_miss_rate")
            .filter(valid)
            .var(ddof=1)
            .alias("var_branch_miss_rate"),
            pl.col("l1_miss_rate").filter(valid).mean().alias("mean_l1_miss_rate"),
            pl.col("l1_miss_rate").filter(valid).std(ddof=1).alias("std_l1_miss_rate"),
            pl.col("l1_miss_rate").filter(valid).var(ddof=1).alias("var_l1_miss_rate"),
            pl.col("llc_miss_rate").filter(valid).mean().alias("mean_llc_miss_rate"),
            pl.col("llc_miss_rate")
            .filter(valid)
            .std(ddof=1)
            .alias("std_llc_miss_rate"),
            pl.col("llc_miss_rate")
            .filter(valid)
            .var(ddof=1)
            .alias("var_llc_miss_rate"),
            pl.col("duration_s").filter(valid).mean().alias("mean_duration_s"),
            pl.col("duration_s").filter(valid).std(ddof=1).alias("std_duration_s"),
            pl.col("duration_s").filter(valid).var(ddof=1).alias("var_duration_s"),
            pl.col("enabled_min_pct").min().alias("min_enabled_pct"),
        )
        summary = summary.select(list(SUMMARY_SCHEMA))
    else:
        summary = pl.DataFrame([], schema=SUMMARY_SCHEMA, orient="row")
    output = root / "data" / "summary.parquet"
    output.parent.mkdir(parents=True, exist_ok=True)
    summary.write_parquet(output)
    return output, summary.height
