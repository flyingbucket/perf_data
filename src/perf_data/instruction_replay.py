"""Align separately measured counter groups to an existing instruction curve."""

import csv
from pathlib import Path

from .instruction_trace import CHANNELS, instruction_blocks

SUPPLEMENT_GROUPS = {
    "cache_itlb": [
        "cache_references",
        "cache_misses",
        "l1_icache_load_misses",
        "itlb_load_misses",
    ],
    "dtlb_cycles": ["dtlb_loads", "cycles", "ref_cycles"],
}


def project_counts(blocks, channels, source_total, reference_total, reference_edges):
    """Difference cumulative counts at equal fractional instruction progress.

    Within a measured block use linear interpolation and integer arithmetic. The
    last edge reproduces each hardware total exactly, including a short tail.
    """
    blocks = iter(blocks)
    block = next(blocks)
    left = 0
    before = [0] * len(channels)
    previous = before
    for edge in reference_edges:
        target = edge * source_total
        while target > (left + block["instructions"]) * reference_total:
            left += block["instructions"]
            before = [v + block[c] for c, v in zip(channels, before, strict=True)]
            block = next(blocks)
        offset = target - left * reference_total
        width = block["instructions"] * reference_total
        current = [
            v + block[c] * offset // width
            for c, v in zip(channels, before, strict=True)
        ]
        yield [v - p for v, p in zip(current, previous, strict=True)]
        previous = current
    if left + block["instructions"] != source_total or next(blocks, None) is not None:
        raise ValueError("reference and source progress do not end together")


def final_counts(raw: Path, channels):
    # The native sampler terminates its CSV with one cumulative group read.
    with raw.open("rb") as stream:
        stream.seek(max(0, raw.stat().st_size - 4096))
        fields = stream.read().splitlines()[-1].decode("ascii").split(",")
    kind, _, enabled, running, *counts = fields
    if kind != "exit" or int(enabled) != int(running) or int(running) <= 0:
        raise ValueError(f"{raw}: missing or multiplexed exit read")
    return dict(zip(["instructions", *channels], map(int, counts), strict=True))


def augment_curve(
    reference,
    destination,
    sources,
    expected,
    *,
    reference_channels=CHANNELS,
    groups=SUPPLEMENT_GROUPS,
):
    with reference.open() as fp:
        edges = []
        total = 0
        for row in csv.DictReader(fp):
            width = int(row["instructions"])
            if width <= 0:
                raise ValueError(f"{reference}: invalid instruction interval")
            total += width
            edges.append(total)
    if total != expected["instructions"] or len(edges) != expected["blocks"]:
        raise ValueError(f"{reference}: inconsistent baseline manifest")
    channels = []
    streams = []
    totals = {}
    for group, raw in sources.items():
        names = groups[group]
        counts = final_counts(raw, names)
        totals[group] = counts
        channels.extend(names)
        streams.append(
            project_counts(
                instruction_blocks(raw, names),
                names,
                counts["instructions"],
                total,
                edges,
            )
        )
    destination.parent.mkdir(parents=True, exist_ok=True)
    with reference.open() as fp, destination.open("w", newline="") as out:
        reader = csv.reader(fp)
        writer = csv.writer(out)
        header = next(reader)
        if header != ["sample_index", "instructions", *reference_channels]:
            raise ValueError(f"{reference}: unexpected model channels")
        writer.writerow(
            [*header, *("cpu_cycles" if c == "cycles" else c for c in channels)]
        )
        sums = [0] * len(channels)
        for row, *aligned in zip(reader, *streams, strict=True):
            added = [value for group in aligned for value in group]
            sums = [x + y for x, y in zip(sums, added, strict=True)]
            writer.writerow([*row, *added])
    hardware = [totals[g][c] for g in sources for c in groups[g]]
    if sums != hardware:
        raise ValueError(f"{destination}: aligned event totals differ from PMU")
    return totals
