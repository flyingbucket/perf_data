"""Perf group reads, aligned interval counts and perf_pred availability."""

from __future__ import annotations

import csv
from bisect import bisect_right
from itertools import accumulate, zip_longest, pairwise
from pathlib import Path

PERIOD = 10_000_000
CHANNELS = (
    "branches",
    "branch_misses",
    "l1_dcache_loads",
    "l1_dcache_load_misses",
    "dtlb_load_misses",
)


def intervals(path: Path, channels: list[str]):
    """Difference simultaneous cumulative group reads, including the exit read."""
    columns = ["instructions", *channels]
    # Inherited task counters restart at zero after fork. The final fd read
    # includes exited descendants; subtract all intervals already delivered.
    totals = [0] * (2 + len(columns))
    previous = {}
    finished = False
    with path.open() as source:
        reader = csv.DictReader(source)
        if reader.fieldnames != ["record", "tid", "enabled", "running", *columns]:
            raise ValueError(f"{path}: invalid PMU trace header")
        for row in reader:
            if None in row or None in row.values():
                raise ValueError(f"{path}: incomplete PMU group read")
            kind = row["record"]
            if finished or kind not in {"sample", "task_exit", "exit"}:
                raise ValueError(f"{path}: invalid record sequence")
            finished = kind == "exit"
            tid = int(row["tid"])
            values = [int(row[c]) for c in ["enabled", "running", *columns]]
            last = totals if finished else previous.get(tid, [0] * len(values))
            delta = [v - p for v, p in zip(values, last, strict=True)]
            if kind == "task_exit":
                previous.pop(tid, None)
            elif not finished:
                previous[tid] = values
            if delta[0] != delta[1] or min(delta[2:]) < 0:
                raise ValueError(
                    f"{path}: nonmonotonic counters or multiplexed PMU group"
                )
            totals = [v + d for v, d in zip(totals, delta, strict=True)]
            counts = delta[2:]
            if kind != "sample" and not any(counts):
                continue
            if not counts[0]:
                raise ValueError(f"{path}: interval with no retired instructions")
            yield dict(zip(columns, counts, strict=True))
    if not finished or not totals[1]:
        raise ValueError(f"{path}: missing final PMU read or unscheduled group")


def instruction_blocks(path: Path, channels: list[str]):
    """Join short inherited-task reads as in PerfCount's x86 merge_split_blocks."""
    block = dict.fromkeys(["instructions", *channels], 0)
    for delta in intervals(path, channels):
        for key, value in delta.items():
            block[key] += value
        if block["instructions"] >= PERIOD * 98 // 100:
            yield block
            block = dict.fromkeys(block, 0)
    if block["instructions"]:
        yield block


def export_curve(
    traces: list[tuple[Path, list[str]]], path: Path, *, channels=CHANNELS
) -> dict:
    """PerfCount sample-index outer alignment. Preserve unavailable cells as null."""
    path.parent.mkdir(parents=True, exist_ok=True)
    instructions = []
    complete = True
    with path.open("w", newline="") as out:
        writer = csv.DictWriter(
            out,
            fieldnames=[
                "sample_index",
                "instructions",
                *("cpu_cycles" if c == "cycles" else c for c in channels),
            ],
        )
        writer.writeheader()
        streams = [instruction_blocks(src, channels) for src, channels in traces]
        for i, blocks in enumerate(zip_longest(*streams)):
            row = {"sample_index": i}
            for block in blocks:
                if block is not None:
                    row.setdefault("instructions", block["instructions"])
                    row.update({k: v for k, v in block.items() if k != "instructions"})
            complete &= all(k in row for k in channels) and None not in blocks
            if "cycles" in row:
                row["cpu_cycles"] = row.pop("cycles")
            instructions.append(row["instructions"])
            writer.writerow(row)

    cumulative = list(accumulate(instructions))
    total = sum(instructions)
    # Same row-boundary rule as perf_pred.data.decoder.bin_edges(side="right").
    edges = [
        0,
        *(bisect_right(cumulative, i * total / 1024) for i in range(1, 1024)),
        len(instructions),
    ]
    reason = None
    if not complete:
        reason = "missing channel or unpaired instruction block"
    elif any(a == b for a, b in pairwise(edges)):
        reason = "short series: empty instruction-progress bin at T=1024"
    return {
        "blocks": len(instructions),
        "instructions": total,
        "decodable": reason is None,
        "reason": reason,
    }
