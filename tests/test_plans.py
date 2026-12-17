"""Generated fixed-work plans stay explicit and cover every stress function."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MICRO = ROOT / "benchmark" / "micros_hybrid"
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


def test_hybrid_plans_are_fixed_work():
    cfgs = json.loads((MICRO / "configs.json").read_text())
    assert len(cfgs) == 240
    for cfg in cfgs:
        assert 2 <= len(cfg["segments"]) <= 6
        for seg in cfg["segments"]:
            assert seg["fn"] in range(20)
            assert seg["units"] >= 1
            assert seg["iters"] == seg["units"] * SEG_ITEMS[seg["fn"]]


def test_probe_library_covers_every_function():
    probes = json.loads((MICRO / "probe_configs.json").read_text())
    covered = {p["function"] for p in probes}
    assert covered == set(NAMES)
    assert len(probes) >= 16
    names = [p["name"] for p in probes]
    assert len(names) == len(set(names))
    for p in probes:
        assert p["iters"] == p["units"] * SEG_ITEMS[p["fn"]]
