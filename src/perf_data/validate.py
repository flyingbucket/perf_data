"""Run validation rules and status assignment."""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass, field
from pathlib import Path

from .config import Profile
from .stat import read_stat_csv


@dataclass
class ValidationResult:
    status: str
    quality_flags: list[str] = field(default_factory=list)
    details: dict[str, object] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        return {
            "status": self.status,
            "quality_flags": self.quality_flags,
            **self.details,
        }


def validate_run(
    meta: dict,
    profile: Profile,
    run_dir: Path,
    expected_events: list[str],
) -> ValidationResult:
    flags: list[str] = []
    status = "valid"
    validation = meta["validation"]

    def invalidate(flag: str) -> None:
        nonlocal status
        flags.append(flag)
        status = "invalid"

    def warn(flag: str) -> None:
        nonlocal status
        flags.append(flag)
        if status == "valid":
            status = "warn"

    if validation["exit_code"] != 0:
        invalidate("nonzero_exit")
    if validation["timed_out"]:
        invalidate("timeout")
    if not validation["output_match"]:
        invalidate("output_mismatch")

    enabled_min = validation.get("enabled_min_pct")
    thresholds = profile.validation
    if enabled_min is None:
        invalidate("no_counter_samples")
    elif enabled_min < thresholds.warn_pct:
        invalidate("heavy_multiplexing")
    elif enabled_min < thresholds.valid_pct:
        warn("multiplexing")

    stat_path = run_dir / "stat.csv"
    if not stat_path.is_file():
        invalidate("missing_stat_csv")
        rows = []
    else:
        rows = read_stat_csv(stat_path)
        if not rows:
            invalidate("empty_stat_csv")
        seen = {_base_event(row.event) for row in rows}
        missing = [event for event in expected_events if _base_event(event) not in seen]
        if missing:
            invalidate("missing_events")
            flags.extend(f"missing:{event}" for event in missing)
        by_event: dict[str, list[int | None]] = {}
        for row in rows:
            by_event.setdefault(_base_event(row.event), []).append(row.value)
        not_counted = sorted(
            event
            for event, values in by_event.items()
            if all(value is None for value in values)
        )
        if not_counted:
            warn("event_not_counted")
            flags.extend(f"not_counted:{event}" for event in not_counted)

    system_path = run_dir / "system.csv"
    if not system_path.is_file() or _csv_rows(system_path) <= 1:
        warn("no_system_samples")

    required_governor = profile.run.governor
    if required_governor and meta["software"].get("governor") != required_governor:
        warn("governor_mismatch")

    migrations = validation.get("cpu_migrations")
    if migrations:
        warn("cpu_migrations")

    return ValidationResult(
        status=status,
        quality_flags=flags,
        details={
            "output_match": validation["output_match"],
            "enabled_min_pct": enabled_min,
            "event_rows": len(rows),
            "missing_events": missing
            if stat_path.is_file() and rows
            else expected_events,
        },
    )


def _csv_rows(path: Path) -> int:
    try:
        with path.open(encoding="utf-8", newline="") as handle:
            return sum(1 for _ in csv.reader(handle))
    except OSError:
        return 0


def _base_event(event: str) -> str:
    """Normalize event names: drop modifiers, privilege suffix and trailing slash."""

    event = re.sub(r":[A-Za-z]+$", "", event)
    if event.endswith(("/u", "/k")):
        event = event[:-2]
    return event.rstrip("/")
