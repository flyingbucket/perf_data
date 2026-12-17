#!/usr/bin/env python
"""Check micro coverage and that no new run shares a physical core.

Called by ``scripts/recollect_micros_desktop.sh`` and
``scripts/recollect_micros_tp.sh`` after a re-collection.  It verifies:

* the expected number of hybrid and probe benches exists;
* every bench has the groups that carry the seven training channels;
* every hybrid bench has a non-empty composition.json;
* no run started after ``--session-start`` overlaps another run on one core.

Historical runs are ignored by the core check: only the new session must be
clean.
"""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TREES = (
    ("hybrid_microbench", "hybrid", 240),
    ("stress_probe", "probe", 45),
)


def _ts(text: str) -> datetime:
    return datetime.fromisoformat(text)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--machine", required=True)
    ap.add_argument("--required", required=True, help="space separated event groups")
    ap.add_argument("--session-start", required=True, help="UTC ISO timestamp")
    args = ap.parse_args()

    required = set(args.required.split())
    raw = ROOT / "data" / "raw" / args.machine
    bad: list[str] = []
    session_runs: list[tuple[datetime, datetime, list[int], str]] = []

    for tree, prefix, expected in TREES:
        benches = sorted(p for p in (raw / tree).glob(f"{prefix}_*_r") if p.is_dir())
        if len(benches) != expected:
            bad.append(f"{tree}: {len(benches)} benches, expected {expected}")
        for bench in benches:
            valid: set[str] = set()
            for run in (bench / "micro").glob("*"):
                meta_path = run / "meta.json"
                if not meta_path.exists():
                    continue
                meta = json.loads(meta_path.read_text())
                if meta.get("status") == "valid":
                    valid.add(meta["perf"]["event_group"])
                timing = meta.get("timing") or {}
                if timing.get("start_utc", "") < args.session_start:
                    continue
                try:
                    start = _ts(timing["start_utc"])
                    end = _ts(timing["end_utc"])
                except (KeyError, ValueError):
                    continue
                cores = list((meta.get("run") or {}).get("affinity") or [])
                session_runs.append((start, end, cores, bench.name))
            missing = sorted(required - valid)
            if missing:
                bad.append(f"{bench.name}: missing {','.join(missing)}")
            if tree == "hybrid_microbench":
                comps = [
                    p
                    for p in (bench / "micro").glob("*/composition.json")
                    if p.stat().st_size
                ]
                if not comps:
                    bad.append(f"{bench.name}: empty composition.json")

    session_runs.sort(key=lambda run: run[0])
    by_core: dict[int, list[tuple[datetime, datetime, str]]] = defaultdict(list)
    overlaps: list[tuple[int, str, str]] = []
    for start, end, cores, bench in session_runs:
        for core in cores:
            for other_start, other_end, other_bench in by_core[core]:
                if other_end > start:
                    overlaps.append((core, bench, other_bench))
            by_core[core].append((start, end, bench))
    if overlaps:
        bad.append(f"{len(overlaps)} new runs still share a core: {overlaps[:5]}")

    if bad:
        print("FAILED")
        for line in bad:
            print("  ", line)
        raise SystemExit(1)
    print("OK: re-collected benches have one core per run and full composition")


if __name__ == "__main__":
    main()
