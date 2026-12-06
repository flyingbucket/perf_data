"""Collect the microbenchmark grid through the standard perf_data network.

Compiles each kernel once, calibrates loop counts to a ~20 s wall target,
then submits every config via collect_commands (same event groups, profile
schema, validation, slot scheduling, repeats, meta and indexing as big
SPEC collection). Duration gate 5-60 s is applied here, post collection.

Usage: uv run python scripts/collect_micros.py --machine magi_desktop [--only substr] [--limit N]
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from perf_data.collect import CollectOptions, collect_commands
from perf_data.config import repo_root
from perf_data.spec import SpecCommand

ROOT = repo_root()
MICRO = ROOT / "benchmark" / "micros"
PROBE_PASS_MODES = {("mem_kernel", 2), ("mem_kernel", 3), ("fp_kernel", 2), ("phase_kernel", 0), ("phase_kernel", 1)}
PROBE_ROOT_MODES = {("branch_kernel", 2)}



BIG_PROFILE = {"magi_desktop": "rate_single_ref", "magi_tp": "rate_single_ref_generic_p"}
# phase 1 (default): only the groups carrying the model's 7 aligned channels.
# phase 2 (--full): every group of the big-aligned profile, incrementally.
CORE_GROUPS = {"magi_desktop": ["base", "cache", "tlb"], "magi_tp": ["base", "cache_l1", "tlb_load"]}


def _profile_groups(machine: str, profile: str) -> list[str]:
    import tomllib
    with open(ROOT / "machines" / machine / "profiles" / f"{profile}.toml", "rb") as f:
        return tomllib.load(f)["perf"]["groups"]


def _existing_runs(machine: str, bench: str, config: str = "micro_o2_native") -> tuple[dict[str, Path], list[Path]]:
    """Valid, duration-gated runs already on disk per group; plus invalid dirs."""
    collected: dict[str, Path] = {}
    invalid: list[Path] = []
    base = ROOT / "data" / "raw" / machine / config / bench / "micro"
    for rd in sorted(base.glob("*")) if base.exists() else []:
        meta_p = rd / "meta.json"
        if not meta_p.exists():
            continue
        meta = json.loads(meta_p.read_text())
        g = meta["perf"]["event_group"]
        dur = meta["timing"]["duration_s"]
        if meta["status"] == "valid" and 5.0 <= dur <= 60.0:
            collected[g] = rd
        else:
            invalid.append(rd)
    return collected, invalid


def _profile_affinity(machine: str, profile: str) -> list[int]:
    import tomllib
    with open(ROOT / "machines" / machine / "profiles" / f"{profile}.toml", "rb") as f:
        return tomllib.load(f)["run"]["affinity"]


def probe_loops(file: str, mode: int) -> int:
    if (file, mode) in PROBE_PASS_MODES:
        return 20
    if (file, mode) in PROBE_ROOT_MODES:
        return 200
    return 1_000_000


def compile_kernels(files: list[str]) -> dict[str, Path]:
    bins = {}
    (MICRO / "bin").mkdir(parents=True, exist_ok=True)
    for f in files:
        out = MICRO / "bin" / f
        try:
            subprocess.run(
                ["gcc", "-O2", "-march=native", "-o", str(out), str(MICRO / "src" / f"{f}.c"), "-lm"],
                check=True,
                capture_output=True,
            )
        except subprocess.CalledProcessError as e:
            raise RuntimeError(f"gcc failed for {f}: {e.stderr.decode()[-2000:]}") from e
        bins[f] = out
        print(f"compiled {f} -> {out}", flush=True)
    return bins


def calibrate(bin_path: Path, mode: int, knobs: list[int], probe: int, cores: list[int]) -> int:
    """Probe under the same concurrency as collection: one pinned probe per
    core, take the slowest. Solo probes underestimate memory-bound configs."""
    from concurrent.futures import ThreadPoolExecutor

    def run_once(pr: int) -> float:
        argv = ["taskset", "-c", str(cores[0]), str(bin_path), str(pr), str(mode), *[str(k) for k in knobs]]
        t0 = time.perf_counter()
        try:
            with ThreadPoolExecutor(max_workers=len(cores)) as ex:
                futs = [
                    ex.submit(subprocess.run, ["taskset", "-c", str(c), str(bin_path), str(pr), str(mode), *[str(k) for k in knobs]],
                              check=True, capture_output=True, cwd=MICRO / "work", timeout=90)
                    for c in cores
                ]
                for f in futs:
                    f.result()
        except subprocess.TimeoutExpired:
            return 90.0
        return time.perf_counter() - t0

    for _ in range(4):
        dt = run_once(probe)
        if dt >= 0.05:
            break
        probe *= 10
    return max(1000, int(probe * 20.0 / max(dt, 0.05)))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--machine", default="magi_desktop")
    ap.add_argument("--only", default=None)
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--workers", type=int, default=None, help="concurrent configs; default = core pool size, one core per config")
    ap.add_argument("--full", action="store_true", help="collect all big-aligned groups, not just core channel groups")
    ap.add_argument("--hybrid", action="store_true", help="collect the hybrid microbench corpus (single binary + seed)")
    args = ap.parse_args()
    global MICRO
    if args.hybrid:
        MICRO = ROOT / "benchmark" / "micros_hybrid"
    cfg_name = "hybrid_microbench" if args.hybrid else "micro_o2_native"
    cfgs = json.loads((MICRO / "configs.json").read_text())
    if args.only:
        cfgs = [c for c in cfgs if args.only in c["family"]]
    if args.limit:
        cfgs = cfgs[: args.limit]
    skipped = []  # width=3 double-pumps 256-bit on non-AVX512 machines
    if args.full and not args.hybrid:
        for prof in sorted({c["profile"] for c in cfgs}):
            mg, bg = _profile_groups(args.machine, prof), _profile_groups(args.machine, BIG_PROFILE[args.machine])
            if mg != bg:
                raise SystemExit(f"profile {prof} groups {mg} != big profile groups {bg}; strict alignment required")
    bins = compile_kernels(sorted({c["file"] for c in cfgs}))
    (MICRO / "work").mkdir(parents=True, exist_ok=True)

    def one(i_c: tuple[int, dict]) -> dict:
        i, c = i_c
        bench = (f"hybrid_cfg{i:03d}_r" if args.hybrid else c["family"][:-2] + f"_cfg{i:03d}_r")
        want = _profile_groups(args.machine, c["profile"]) if args.full else CORE_GROUPS[args.machine]
        collected, invalid_dirs = _existing_runs(args.machine, bench, cfg_name)
        missing = [g for g in want if g not in collected]
        if not missing:
            return {
                "idx": i, "family": c["family"], "knobs": c["knobs"], "loops": None,
                "durations_s": [], "statuses": [], "run_dirs": [],
                "groups_now": [], "groups_existing": sorted(collected), "gate": "existing",
            }
        for rd in invalid_dirs:
            g = rd.name.split("_micro_")[-1].rsplit("_r", 1)[0]
            if g in missing:
                shutil.rmtree(rd, ignore_errors=True)
        my_cores = [pool[i % len(pool)]]
        if args.hybrid:
            loops = 20000
        elif c["file"] == "phase_kernel":
            # time-budgeted kernel: loops = switches, each switch = period ms
            period = (50, 200, 1000)[c["knobs"][1] % 3] if c["mode"] == 1 else (1, 10, 100, 1000)[c["knobs"][0] % 4]
            loops = max(1, 20000 // period)
        else:
            loops = calibrate(bins[c["file"]], c["mode"], c["knobs"], probe_loops(c["file"], c["mode"]), my_cores)
        wd = MICRO / "work" / c["family"] / f"cfg{i:03d}"
        wd.mkdir(parents=True, exist_ok=True)
        cmd = SpecCommand(
            argv=[str(bins[c["file"]]), str(loops), str(c["mode"]), *[str(k) for k in c["knobs"]]],
            cwd=wd,
            raw=" ".join([c["file"], str(loops), str(c["mode"]), *map(str, c["knobs"])]),
        )
        opts = CollectOptions(
            machine=args.machine,
            profile=c["profile"],
            config=cfg_name,
            bench=bench,
            repeats=1,
            groups=missing,
            affinity=my_cores,
            skip_correctness=True,
            keep_going=True,
            root=ROOT,
        )
        sums = collect_commands(opts, [cmd])
        if args.hybrid and (wd / "composition.json").exists():
            for sm in sums:
                shutil.copy(wd / "composition.json", sm.run_dir / "composition.json")
        durs = [s.duration_s for s in sums]
        ok = bool(sums) and all(s.status == "valid" for s in sums) and all(5.0 <= d <= 60.0 for d in durs)
        if not ok and durs and max(durs) > 60.0:
            # feedback calibration: rescale loops by measured wall time, retry once
            loops = max(1000, int(loops * 20.0 / max(durs)))
            for rd in list((ROOT / "data" / "raw" / args.machine / cfg_name / bench / "micro").glob("*")):
                shutil.rmtree(rd, ignore_errors=True)
            cmd = SpecCommand(
                argv=[str(bins[c["file"]]), str(loops), str(c["mode"]), *[str(k) for k in c["knobs"]]],
                cwd=wd,
                raw=" ".join([c["file"], str(loops), str(c["mode"]), *map(str, c["knobs"])]),
            )
            sums = collect_commands(opts, [cmd])
            durs = [s.duration_s for s in sums]
            ok = bool(sums) and all(s.status == "valid" for s in sums) and all(5.0 <= d <= 60.0 for d in durs)
        return {
            "idx": i,
            "family": c["family"],
            "knobs": c["knobs"],
            "loops": loops,
            "durations_s": durs,
            "statuses": [s.status for s in sums],
            "run_dirs": [str(s.run_dir) for s in sums],
            "gate": "valid" if ok else "invalid",
            "groups_now": missing,
            "groups_existing": sorted(collected),
        }

    pool = _profile_affinity(args.machine, cfgs[0]["profile"])
    workers = args.workers or len(pool)
    with ThreadPoolExecutor(max_workers=workers) as ex:
        results = list(ex.map(one, enumerate(cfgs)))
    report = {"machine": args.machine, "phase": "hybrid" if args.hybrid else ("full" if args.full else "core"), "configs": len(cfgs), "skipped": skipped, "results": results}
    suffix = "_hybrid" if args.hybrid else ""
    (MICRO / f"collection_report{suffix}_{args.machine}.json").write_text(json.dumps(report, indent=1))
    nv = sum(r["gate"] == "valid" for r in results)
    print(f"collected {len(results)} configs, {nv} pass duration+validity gate")
    for r in results:
        if r["gate"] != "valid":
            print("INVALID", r["family"], r["knobs"], r["durations_s"], r["statuses"])


if __name__ == "__main__":
    main()
