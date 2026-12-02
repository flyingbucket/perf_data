"""Normalize ``perf stat -x, -I`` interval output into the dataset schema."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path

SCHEMA_VERSION = 2
CSV_HEADER = [
    "timestamp_mono_ns",
    "event",
    "value",
    "unit",
    "enabled_ns",
    "running_ns",
    "enabled_pct",
]


@dataclass(frozen=True)
class StatRow:
    timestamp_mono_ns: int
    event: str
    value: int | None
    unit: str
    enabled_ns: int
    running_ns: int
    enabled_pct: float

    @property
    def multiplexed(self) -> bool:
        return self.enabled_pct < 99.0


def parse_perf_stat(path: Path, start_mono_ns: int) -> list[StatRow]:
    """Parse one perf CSV file. Comment and blank lines are ignored."""

    rows: list[StatRow] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        fields = line.split(",")
        if len(fields) < 6:
            continue
        try:
            offset_s = float(fields[0])
        except ValueError:
            continue
        event = fields[3]
        if not event:
            continue
        value = _parse_count(fields[1])
        enabled_ns = _parse_int(fields[4])
        enabled_pct = _parse_float(fields[5])
        running_ns = round(enabled_ns * enabled_pct / 100.0)
        rows.append(
            StatRow(
                timestamp_mono_ns=start_mono_ns + round(offset_s * 1_000_000_000),
                event=event,
                value=value,
                unit=fields[2],
                enabled_ns=enabled_ns,
                running_ns=running_ns,
                enabled_pct=enabled_pct,
            )
        )
    return rows


def read_stat_csv(path: Path) -> list[StatRow]:
    """Read the normalized stat.csv written by this tool."""

    if not path.is_file():
        return []
    rows: list[StatRow] = []
    with path.open(encoding="utf-8", newline="") as handle:
        for record in csv.DictReader(handle):
            value = record.get("value", "")
            rows.append(
                StatRow(
                    timestamp_mono_ns=int(record["timestamp_mono_ns"]),
                    event=record["event"],
                    value=int(value) if value not in ("", None) else None,
                    unit=record.get("unit", ""),
                    enabled_ns=int(record.get("enabled_ns") or 0),
                    running_ns=int(record.get("running_ns") or 0),
                    enabled_pct=float(record.get("enabled_pct") or 0.0),
                )
            )
    return rows


def write_stat_csv(path: Path, rows: list[StatRow]) -> None:
    """Write schema v2: identity comes from ``meta.json`` and the run path.

    Older files have ``schema_version``, ``run_id``, ``cpu``, ``pid`` and
    ``tid`` columns. ``read_stat_csv`` accepts both shapes.
    """

    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(CSV_HEADER)
        for row in rows:
            writer.writerow(
                [
                    row.timestamp_mono_ns,
                    row.event,
                    "" if row.value is None else row.value,
                    row.unit,
                    row.enabled_ns,
                    row.running_ns,
                    f"{row.enabled_pct:.2f}",
                ]
            )
    temporary.replace(path)


def event_leaf(event: str) -> str:
    """Drop privilege modifiers and the PMU prefix from a perf event name.

    Perf writes modifiers either as a legacy trailing path (``/u``, ``/k``)
    or, when it falls back to user-only counting, as a colon suffix
    (``cycles:u``). Both forms must reduce to the configured base name.
    """

    name = event.strip()
    if name.endswith(("/u", "/k")):
        name = name[:-2]
    name = name.rstrip("/")
    base, sep, modifiers = name.rpartition(":")
    if sep and base and modifiers and set(modifiers) <= {"u", "k"}:
        name = base
    return name.rsplit("/", 1)[-1]


def summarize(rows: list[StatRow]) -> dict[str, float | int | None]:
    """Compute run-level features for a single event group."""

    totals: dict[str, float] = {}
    for row in rows:
        if row.value is not None:
            name = event_leaf(row.event)
            totals[name] = totals.get(name, 0.0) + row.value

    cycles = totals.get("cycles")
    instructions = totals.get("instructions")
    branches = totals.get("branches")
    branch_misses = totals.get("branch-misses")
    enabled_min = min((row.enabled_pct for row in rows), default=None)
    return {
        "cycles": cycles,
        "instructions": instructions,
        "ipc": (instructions / cycles) if cycles and instructions is not None else None,
        "branches": branches,
        "branch_miss_rate": (
            branch_misses / branches if branches and branch_misses is not None else None
        ),
        "enabled_min_pct": enabled_min,
        "intervals": len({row.timestamp_mono_ns for row in rows}),
    }


def _parse_count(text: str) -> int | None:
    text = text.strip()
    if not text or text.startswith("<"):
        return None
    try:
        return int(float(text))
    except ValueError:
        return None


def _parse_int(text: str) -> int:
    try:
        return int(float(text.strip()))
    except ValueError:
        return 0


def _parse_float(text: str) -> float:
    try:
        return float(text.strip())
    except ValueError:
        return 0.0
