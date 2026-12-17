#!/usr/bin/env python
"""List micro benches whose runs shared a physical core with another run.

The old collector pinned a config to ``pool[i % len(pool)]``.  ThreadPoolExecutor
does not keep the in-flight indices in ``0..workers-1``, so two configs often
landed on one physical core while other cores idled.  Every run in such a pair
is contaminated and its bench must be re-collected.

This script only reads ``data/raw``; it changes nothing.

Usage:
    uv run python scripts/find_micro_overlaps.py --machine magi_desktop
    uv run python scripts/find_micro_overlaps.py --machine magi_tp --tree hybrid_microbench
"""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TREES = ("hybrid_microbench", "stress_probe")


def _ts(text: str) -> datetime:
    return datetime.fromisoformat(text)


def overlapping_benches(machine: str, tree: str) -> set[str]:
    runs: list[tuple[datetime, datetime, list[int], str]] = []
    for meta_path in (ROOT / "data" / "raw" / machine / tree).glob(
        "*/micro/*/meta.json"
    ):
        try:
            meta = json.loads(meta_path.read_text())
        except (OSError, json.JSONDecodeError):
            continue
        timing = meta.get("timing") or {}
        try:
            start = _ts(timing["start_utc"])
            end = _ts(timing["end_utc"])
        except (KeyError, ValueError):
            continue
        cores = list((meta.get("run") or {}).get("affinity") or [])
        if not cores:
            continue
        runs.append((start, end, cores, meta_path.parent.parent.parent.name))

    runs.sort(key=lambda run: run[0])
    by_core: dict[int, list[tuple[datetime, datetime, str]]] = defaultdict(list)
    bad: set[str] = set()
    for start, end, cores, bench in runs:
        for core in cores:
            for other_start, other_end, other_bench in by_core[core]:
                if other_end > start:
                    bad.add(bench)
                    bad.add(other_bench)
            by_core[core].append((start, end, bench))
    return bad


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--machine", required=True)
    ap.add_argument("--tree", choices=TREES, default=None)
    args = ap.parse_args()

    for tree in (args.tree,) if args.tree else TREES:
        for bench in sorted(overlapping_benches(args.machine, tree)):
            print(tree, bench)


if __name__ == "__main__":
    main()
