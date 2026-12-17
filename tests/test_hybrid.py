"""Fixed-work stress binaries: explicit plans, probe runs, no wall budget."""

import json
import subprocess
from pathlib import Path

from perf_data.collect import CollectOptions, collect_commands
from perf_data.config import repo_root
from perf_data.spec import SpecCommand

MICRO = repo_root() / "benchmark" / "micros_hybrid"
SRC = MICRO / "src"
BIN = MICRO / "bin"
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


def _build(name: str) -> Path:
    BIN.mkdir(parents=True, exist_ok=True)
    out = BIN / name
    subprocess.run(
        ["gcc", "-O2", "-march=native", "-o", str(out), str(SRC / f"{name}.c"), "-lm"],
        check=True,
    )
    return out


def _hybrid(tmp_path, seed, segments):
    _build("hybrid_kernel")
    argv = [str(BIN / "hybrid_kernel"), str(seed)]
    argv += [f"{fn}:{pa}:{pb}:{pc}:{units}" for fn, pa, pb, pc, units in segments]
    subprocess.run(argv, cwd=tmp_path, check=True, capture_output=True)
    return json.loads((tmp_path / "composition.json").read_text())


def _probe(tmp_path, seed, fn, pa, pb, pc, units):
    _build("probe_library")
    subprocess.run(
        [
            str(BIN / "probe_library"),
            str(seed),
            str(fn),
            str(pa),
            str(pb),
            str(pc),
            str(units),
        ],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    return json.loads((tmp_path / "probe.json").read_text())


def test_hybrid_runs_explicit_plan(tmp_path):
    plan = [(0, 1, 0, 0, 7), (10, 2, 1, 0, 11), (19, 6, 3, 0, 5)]
    doc = _hybrid(tmp_path, 42, plan)
    assert doc["seed"] == 42
    assert doc["work_units"] == sum(u for *_x, u in plan)
    got = [(s["fn"], *s["params"], s["units"]) for s in doc["segments"]]
    assert got == plan
    for s in doc["segments"]:
        assert s["iters"] == s["units"] * SEG_ITEMS[s["fn"]]
    assert doc["total_iters"] == sum(s["iters"] for s in doc["segments"])


def test_hybrid_iters_depend_only_on_plan(tmp_path):
    """Same plan -> same iters; wall time is measured, never a bound."""
    a = _hybrid(tmp_path, 7, [(12, 3, 0, 0, 9)])
    b = _hybrid(tmp_path, 7, [(12, 3, 0, 0, 9)])
    assert [s["iters"] for s in a["segments"]] == [s["iters"] for s in b["segments"]]
    assert a["total_iters"] == b["total_iters"]


def test_hybrid_rejects_bad_segment(tmp_path):
    _build("hybrid_kernel")
    bad = subprocess.run(
        [str(BIN / "hybrid_kernel"), "1", "3:not-a-segment"],
        cwd=tmp_path,
        capture_output=True,
        check=False,
    )
    assert bad.returncode == 2


def test_probe_writes_exact_work(tmp_path):
    doc = _probe(tmp_path, 5, 7, 1, 0, 0, 4)
    assert doc["fn"] == 7
    assert doc["name"] == "search"
    assert doc["units"] == 4
    assert doc["iters"] == 4 * SEG_ITEMS[7]
    assert doc["ms"] >= 0


def test_every_kernel_runs_fixed_work(tmp_path):
    for fn in range(20):
        doc = _probe(tmp_path, 1, fn, 1, 0, 0, 1)
        assert doc["fn"] == fn
        assert doc["iters"] == SEG_ITEMS[fn]


def test_collect_hybrid_run_valid(tmp_path, local_pmu_machine):
    _build("hybrid_kernel")
    (tmp_path / "machines").symlink_to(repo_root() / "machines")
    wd = tmp_path / "work"
    wd.mkdir()
    opts = CollectOptions(
        machine=local_pmu_machine,
        profile="micro_mem",
        config="hybrid_microbench",
        bench="hybrid_cfg000_r",
        repeats=1,
        groups=["base"],
        affinity=[0],
        skip_correctness=True,
        root=tmp_path,
    )
    cmd = SpecCommand(
        argv=[str(BIN / "hybrid_kernel"), "3", "11:5:0:0:40000", "19:6:0:0:400000"],
        cwd=wd,
        raw="hybrid 3 11:5:0:0:40000 19:6:0:0:400000",
    )
    sums = collect_commands(opts, [cmd])
    assert sums[0].status == "valid"
    assert 5.0 <= sums[0].duration_s <= 60.0
    assert (wd / "composition.json").exists()
