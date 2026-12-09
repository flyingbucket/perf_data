#!/usr/bin/env python3
"""Generate fixed-work plans for the stress corpora.

The hybrid and probe binaries take explicit work, so the plan must be sized
once and committed: identical ``units`` on every machine is what makes
``i_total`` a property of the program rather than of wall time.

This script measures ns-per-work-unit for each (fn, params) preset on the
machine that runs it, then writes:

  benchmark/micros_hybrid/configs.json        240 hybrid mixtures
  benchmark/micros_hybrid/probe_configs.json  curated single-kernel probes

Re-run only when the kernels or the preset list change.
"""

from __future__ import annotations

import argparse
import json
import random
import subprocess
import sys
import time
from pathlib import Path

ROOT = (
    Path(__file__).resolve().parents[3]
)  # tools -> micros_hybrid -> benchmark -> repo
SRC = ROOT / "benchmark" / "micros_hybrid" / "src"
BIN = ROOT / "benchmark" / "micros_hybrid" / "bin"
WORK = ROOT / "benchmark" / "micros_hybrid" / "work" / "_gen"

NAMES = [
    "chase",
    "indirect",
    "triad",
    "stencil",
    "store",
    "tlb",
    "heap",
    "search",
    "dispatch",
    "tt",
    "fma",
    "energy",
    "stream",
    "copy",
    "rand_store",
    "branch",
    "int_chain",
    "bitscan",
    "simd_int",
    "stride",
]
SEG_ITEMS = [
    1 << 16,
    1 << 16,
    4,
    1,
    1 << 16,
    1 << 14,
    1 << 12,
    64,
    1 << 16,
    1 << 14,
    1 << 12,
    1 << 14,
    1 << 16,
    1 << 16,
    1 << 14,
    1 << 16,
    1 << 16,
    1 << 14,
    1 << 16,
    1 << 14,
]
NFN = len(NAMES)

# (fn, pa, pb, pc) presets that a hybrid segment or a probe may use.  Keeping
# the presets small keeps the one-off cost measurement short and stops the
# random plans from sampling meaningless parameters.
PRESETS: dict[int, list[tuple[int, int, int]]] = {
    0: [(1, 0, 0), (3, 0, 0), (5, 0, 0), (5, 1, 0), (7, 0, 0)],
    1: [(2, 0, 0), (4, 0, 1), (5, 0, 1), (7, 0, 1), (7, 1, 0)],
    2: [(2, 0, 0), (4, 0, 0), (5, 1, 0), (6, 0, 0), (7, 0, 0)],
    3: [(0, 0, 0), (0, 1, 0), (1, 0, 0), (1, 1, 0), (2, 0, 0), (3, 1, 0)],
    4: [(4, 0, 0), (5, 0, 1), (6, 0, 0), (7, 0, 0), (7, 0, 1)],
    5: [(0, 0, 0), (1, 0, 0), (2, 0, 0), (3, 0, 0), (4, 0, 0), (5, 0, 0)],
    6: [(2, 0, 0), (4, 1, 0), (5, 0, 0), (5, 1, 0), (5, 2, 0)],
    7: [(1, 0, 0), (2, 1, 0), (3, 3, 0), (0, 3, 0)],
    8: [(0, 0, 0), (0, 1, 1), (0, 3, 0), (0, 0, 1)],
    9: [(4, 0, 0), (5, 0, 1), (5, 1, 1), (6, 1, 0), (7, 0, 0)],
    10: [(0, 0, 0), (1, 0, 0), (2, 1, 0), (3, 2, 0), (2, 0, 0)],
    11: [(3, 0, 0), (4, 1, 0), (5, 2, 0), (5, 0, 0), (5, 1, 0)],
    12: [(3, 0, 0), (4, 0, 0), (5, 0, 0), (6, 0, 0), (7, 0, 0)],
    13: [(3, 0, 0), (4, 0, 0), (5, 0, 0), (6, 0, 0), (7, 0, 0)],
    14: [(5, 0, 0), (6, 0, 0), (6, 1, 0), (7, 0, 0), (7, 2, 0)],
    15: [(0, 0, 0), (0, 1, 0), (0, 2, 0)],
    16: [(0, 0, 0), (0, 1, 0), (0, 2, 0)],
    17: [(4, 0, 0), (5, 1, 0), (5, 2, 0), (6, 0, 0)],
    18: [(4, 0, 0), (5, 1, 0), (5, 2, 0), (6, 0, 0)],
    19: [(4, 1, 0), (5, 2, 0), (6, 0, 0), (6, 3, 0), (7, 1, 0)],
}

# Curated probe library: at least one working point per stress function, so
# every function a hybrid segment can use also has a pure reference series.
PROBES: list[tuple[str, int, int, int, int]] = [
    ("chase_l1", 0, 1, 0, 0),
    ("chase_l2", 0, 2, 0, 0),
    ("chase_llc", 0, 5, 0, 0),
    ("chase_dram", 0, 7, 0, 0),
    ("indirect_l2", 1, 2, 0, 0),
    ("indirect_dram", 1, 7, 0, 1),
    ("triad_l2", 2, 2, 0, 0),
    ("triad_dram", 2, 7, 0, 0),
    ("stencil_7pt", 3, 0, 0, 0),
    ("stencil_19pt", 3, 1, 1, 0),
    ("store_stream", 4, 6, 0, 0),
    ("store_sfence", 4, 6, 0, 1),
    ("tlb_4k", 5, 0, 0, 0),
    ("tlb_2m", 5, 2, 0, 0),
    ("tlb_64m", 5, 4, 0, 0),
    ("heap_random", 6, 5, 0, 0),
    ("heap_sorted", 6, 5, 1, 0),
    ("search_narrow", 7, 1, 0, 0),
    ("search_full", 7, 3, 3, 0),
    ("dispatch_entropy", 8, 0, 0, 1),
    ("dispatch_predictable", 8, 0, 3, 0),
    ("tt_independent", 9, 5, 0, 0),
    ("tt_chained", 9, 5, 1, 1),
    ("fma_scalar", 10, 0, 0, 0),
    ("fma_256", 10, 2, 1, 0),
    ("energy_fma", 11, 5, 0, 0),
    ("energy_sqrt", 11, 5, 1, 0),
    ("energy_div", 11, 5, 2, 0),
    ("stream_l2", 12, 3, 0, 0),
    ("stream_dram", 12, 6, 0, 0),
    ("copy_l2", 13, 3, 0, 0),
    ("copy_dram", 13, 6, 0, 0),
    ("rand_store_dram", 14, 6, 0, 0),
    ("rand_store_window", 14, 6, 1, 0),
    ("branch_50", 15, 0, 0, 0),
    ("branch_skew", 15, 0, 1, 0),
    ("branch_predictable", 15, 0, 2, 0),
    ("int_chain_lcg", 16, 0, 0, 0),
    ("int_chain_xor", 16, 0, 1, 0),
    ("bitscan_pop", 17, 5, 0, 0),
    ("bitscan_ctz", 17, 5, 1, 0),
    ("simd_int_add", 18, 5, 0, 0),
    ("simd_int_xor", 18, 5, 1, 0),
    ("stride_4", 19, 5, 1, 0),
    ("stride_64", 19, 5, 2, 0),
]


def build() -> None:
    BIN.mkdir(parents=True, exist_ok=True)
    for name, src in (
        ("hybrid_kernel", "hybrid_kernel.c"),
        ("probe_library", "probe_library.c"),
    ):
        out = BIN / name
        subprocess.run(
            ["gcc", "-O2", "-march=native", "-o", str(out), str(SRC / src), "-lm"],
            check=True,
        )
        print(f"built {out}")


def _run_probe(fn: int, pa: int, pb: int, pc: int, units: int) -> float:
    t0 = time.perf_counter()
    subprocess.run(
        [
            str(BIN / "probe_library"),
            "1",
            str(fn),
            str(pa),
            str(pb),
            str(pc),
            str(units),
        ],
        cwd=WORK,
        check=True,
        capture_output=True,
    )
    return time.perf_counter() - t0


def measure_ns_per_unit(fn: int, pa: int, pb: int, pc: int) -> float:
    """Slope of wall time against units, so process start and buffer faults
    cancel.  Returns ns per work unit (one unit is SEG_ITEMS[fn] items)."""
    base = 8
    for _ in range(8):
        t1 = _run_probe(fn, pa, pb, pc, base)
        t2 = _run_probe(fn, pa, pb, pc, base * 4)
        if t2 - t1 >= 0.01:
            per_item = (t2 - t1) * 1e9 / ((base * 4 - base) * SEG_ITEMS[fn])
            return per_item * SEG_ITEMS[fn]
        base *= 4
    per_item = max(t2 - t1, 1e-6) * 1e9 / (base * SEG_ITEMS[fn])
    return per_item * SEG_ITEMS[fn]


def costs() -> dict[tuple[int, int, int, int], float]:
    out: dict[tuple[int, int, int, int], float] = {}
    keys = {(fn, *p) for fn, ps in PRESETS.items() for p in ps}
    keys |= {(fn, pa, pb, pc) for _name, fn, pa, pb, pc in PROBES}
    for n, key in enumerate(sorted(keys), 1):
        out[key] = measure_ns_per_unit(*key)
        print(
            f"  cost {n:3d}/{len(keys)} fn={key[0]:2d} {NAMES[key[0]]:11s} "
            f"params={key[1:]} {out[key]:.3f} ns/unit",
            flush=True,
        )
    return out


def units_for(cost_ns: float, target_s: float) -> int:
    return max(1, round(target_s * 1e9 / max(cost_ns, 1e-3)))


def gen_hybrid(cost: dict, count: int, seed: int, target_s: float) -> list[dict]:
    cfgs = []
    for idx in range(count):
        rng = random.Random(seed + idx)
        nseg = rng.randint(2, 6)
        segs = []
        weights = []
        for _ in range(nseg):
            fn = rng.randrange(NFN)
            pa, pb, pc = rng.choice(PRESETS[fn])
            segs.append({"fn": fn, "params": [pa, pb, pc], "name": NAMES[fn]})
            weights.append(rng.uniform(0.5, 1.5))
        wsum = sum(weights)
        for seg, w in zip(segs, weights):
            key = (seg["fn"], *seg["params"])
            unit_ns = cost[key]
            seg["units"] = max(
                1, round(target_s * 1e9 * (w / wsum) / max(unit_ns, 1e-3))
            )
            seg["iters"] = seg["units"] * SEG_ITEMS[seg["fn"]]
        cfgs.append(
            {"idx": idx, "family": "hybrid_r", "seed": seed + idx, "segments": segs}
        )
    return cfgs


def gen_probes(cost: dict, target_s: float) -> list[dict]:
    probes = []
    for name, fn, pa, pb, pc in PROBES:
        unit_ns = cost[(fn, pa, pb, pc)]
        units = units_for(unit_ns, target_s)
        probes.append(
            {
                "name": name,
                "family": f"probe_{name}",
                "seed": 1,
                "fn": fn,
                "function": NAMES[fn],
                "params": [pa, pb, pc],
                "units": units,
                "iters": units * SEG_ITEMS[fn],
            }
        )
    return probes


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hybrid-count", type=int, default=240)
    ap.add_argument("--hybrid-seed", type=int, default=20261209)
    ap.add_argument("--hybrid-target-s", type=float, default=10.0)
    ap.add_argument("--probe-target-s", type=float, default=10.0)
    ap.add_argument("--skip-build", action="store_true")
    args = ap.parse_args()

    WORK.mkdir(parents=True, exist_ok=True)
    if not args.skip_build:
        build()
    for exe in ("hybrid_kernel", "probe_library"):
        if not (BIN / exe).exists():
            print(f"missing {BIN / exe}; run without --skip-build", file=sys.stderr)
            return 2

    cost = costs()
    hybrids = gen_hybrid(
        cost, args.hybrid_count, args.hybrid_seed, args.hybrid_target_s
    )
    probes = gen_probes(cost, args.probe_target_s)

    (ROOT / "benchmark" / "micros_hybrid" / "configs.json").write_text(
        json.dumps(hybrids, indent=1) + "\n"
    )
    (ROOT / "benchmark" / "micros_hybrid" / "probe_configs.json").write_text(
        json.dumps(probes, indent=1) + "\n"
    )
    covered = sorted({p["function"] for p in probes})
    print(
        f"wrote {len(hybrids)} hybrid configs and {len(probes)} probes "
        f"covering {len(covered)}/{NFN} functions"
    )
    missing = sorted(set(NAMES) - set(covered))
    if missing:
        print(f"WARNING: no probe for {missing}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
