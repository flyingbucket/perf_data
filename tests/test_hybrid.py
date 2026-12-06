"""Hybrid microbench: single binary + seed, composition labels, collection."""
import json
import subprocess
from pathlib import Path

from perf_data.collect import CollectOptions, collect_commands
from perf_data.config import repo_root
from perf_data.spec import SpecCommand

BIN = repo_root() / "benchmark" / "micros_hybrid" / "bin" / "hybrid_kernel"
if not BIN.exists():
    BIN.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["gcc", "-O2", "-march=native", "-o", str(BIN),
         str(repo_root() / "benchmark" / "micros_hybrid" / "src" / "hybrid_kernel.c"), "-lm"],
        check=True,
    )


def _run(tmp_path, budget, seed):
    subprocess.run([str(BIN), str(budget), str(seed)], cwd=tmp_path, check=True, capture_output=True)
    return json.loads((tmp_path / "composition.json").read_text())


def test_composition_fills_budget_and_seed_reproducible(tmp_path):
    a = _run(tmp_path, 1500, 7)
    b = _run(tmp_path, 1500, 7)
    assert 1400 <= a["total_ms"] <= 1700
    assert [(s["fn"], s["params"]) for s in a["segments"]] == [(s["fn"], s["params"]) for s in b["segments"]]
    assert len(a["segments"]) >= 2
    assert all(s["ms"] > 0 for s in a["segments"])


def test_plan_independent_of_budget(tmp_path):
    """fn/params must not depend on how much wall time segments got.

    The kernel RNG advances every iteration, so a shared stream made the
    sequence differ between machines of different speed. Plan is generated
    before execution from its own stream."""
    a = _run(tmp_path, 1000, 11)
    b = _run(tmp_path, 2500, 11)
    assert [(s["fn"], s["params"]) for s in a["segments"]] == [
        (s["fn"], s["params"]) for s in b["segments"]
    ]


def test_different_seed_different_sequence(tmp_path):
    a = _run(tmp_path, 1500, 7)
    c = _run(tmp_path, 1500, 8)
    assert [(s["fn"], s["params"]) for s in a["segments"]] != [(s["fn"], s["params"]) for s in c["segments"]]


def test_collect_hybrid_run_valid(tmp_path):
    (tmp_path / "machines").symlink_to(repo_root() / "machines")
    wd = tmp_path / "work"
    wd.mkdir()
    opts = CollectOptions(
        machine="magi_desktop",
        profile="micro_mem",
        config="hybrid_microbench",
        bench="hybrid_cfg000_r",
        repeats=1,
        groups=["base"],
        affinity=[0],
        skip_correctness=True,
        root=tmp_path,
    )
    cmd = SpecCommand(argv=[str(BIN), "6000", "3"], cwd=wd, raw="hybrid 6000 3")
    sums = collect_commands(opts, [cmd])
    assert sums[0].status == "valid"
    assert 5.0 <= sums[0].duration_s <= 60.0
    assert (wd / "composition.json").exists()
