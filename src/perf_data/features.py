"""Run-level feature extraction from normalized stat data."""

from __future__ import annotations

from pathlib import Path

from .stat import event_leaf, read_stat_csv

FEATURE_COLUMNS = [
    "cycles",
    "instructions",
    "ipc",
    "branches",
    "branch_misses",
    "branch_miss_rate",
    "l1_loads",
    "l1_misses",
    "l1_miss_rate",
    "llc_loads",
    "llc_misses",
    "llc_miss_rate",
    "cache_references",
    "cache_misses",
    "cache_miss_rate",
    "cycles_per_s",
    "intervals",
]


def extract_features(run_dir: Path, meta: dict) -> dict[str, float | int | None]:
    """Return run-level counters and derived rates.

    Counters are summed over the interval time series. Rates are ratios of
    counters from the same event group. Missing groups yield ``None``.
    """

    totals = _event_totals(run_dir)
    cycles = totals.get("cycles")
    instructions = totals.get("instructions")
    branches = totals.get("branches")
    branch_misses = totals.get("branch-misses")
    l1_loads = _total(totals, "L1-dcache-loads")
    l1_misses = _total(totals, "L1-dcache-load-misses")
    llc_loads = _total(totals, "LLC-loads")
    llc_misses = _total(totals, "LLC-load-misses")
    cache_refs = totals.get("cache-references")
    cache_misses = totals.get("cache-misses")

    duration = float(meta.get("timing", {}).get("duration_s") or 0.0)
    rows = read_stat_csv(run_dir / "stat.csv")
    return {
        "cycles": cycles,
        "instructions": instructions,
        "ipc": _ratio(instructions, cycles),
        "branches": branches,
        "branch_misses": branch_misses,
        "branch_miss_rate": _ratio(branch_misses, branches),
        "l1_loads": l1_loads,
        "l1_misses": l1_misses,
        "l1_miss_rate": _ratio(l1_misses, l1_loads),
        "llc_loads": llc_loads,
        "llc_misses": llc_misses,
        "llc_miss_rate": _ratio(llc_misses, llc_loads),
        "cache_references": cache_refs,
        "cache_misses": cache_misses,
        "cache_miss_rate": _ratio(cache_misses, cache_refs),
        "cycles_per_s": _ratio(cycles, duration),
        "intervals": len({row.timestamp_mono_ns for row in rows}),
    }


def _event_totals(run_dir: Path) -> dict[str, float]:
    """Sum counters by event leaf name, independent of the PMU prefix.

    ``cpu_core/cycles/u`` and ``cpu_atom/cycles/`` both become ``cycles``.
    This lets the same feature extraction work on P and E cores.
    """

    totals: dict[str, float] = {}
    for row in read_stat_csv(run_dir / "stat.csv"):
        if row.value is None:
            continue
        name = event_leaf(row.event)
        totals[name] = totals.get(name, 0.0) + row.value
    return totals


def _total(totals: dict[str, float], name: str) -> float | None:
    """Look up a counter with either the Intel or lowercase AMD spelling."""

    for key in (name, name.lower()):
        if key in totals:
            return totals[key]
    return None


def _ratio(numerator: float | None, denominator: float | None) -> float | None:
    if numerator is None or not denominator:
        return None
    return numerator / denominator
