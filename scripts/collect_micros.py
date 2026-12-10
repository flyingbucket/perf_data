"""Collect the fixed-work stress corpora through the standard perf_data network.

Two corpora share one binary layout (``stress_kernels.h`` + one driver):

* ``--hybrid``  explicit multi-segment plans from ``configs.json``
* ``--probe``   one kernel per run from ``probe_configs.json``

Every plan carries its own ``units``; the driver computes
``iters = units * SEG_ITEMS[fn]`` and never stops on a wall clock.  The
collector therefore never calibrates or rescales work: a duration miss is
reported, not corrected, so the same config retires the same work on every
machine.

Defaults mirror the big-program run: the full event-group set of the machine's
``micro_mem`` profile and the full physical core pool (0-7 on desktop, P-cores
0,2,4,6 on tp), one config per core.

Usage:
  uv run python scripts/collect_micros.py --machine magi_desktop --hybrid
  uv run python scripts/collect_micros.py --machine magi_desktop --probe
  ... [--only substr] [--limit N] [--workers N] [--groups a,b,c]
"""

from __future__ import annotations

import argparse
import itertools
import json
import shutil
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from perf_data.collect import CollectOptions, collect_commands
from perf_data.config import repo_root
from perf_data.spec import SpecCommand

ROOT = repo_root()
MICRO = ROOT / "benchmark" / "micros_hybrid"
BIN = MICRO / "bin"

KINDS = {
    "hybrid": {
        "config": "hybrid_microbench",
        "profile": "micro_mem",
        "artifact": "composition.json",
        "src": "hybrid_kernel.c",
    },
    "probe": {
        "config": "stress_probe",
        "profile": "micro_mem",
        "artifact": "probe.json",
        "src": "probe_library.c",
    },
}


_worker_local = threading.local()
_worker_slots = itertools.count()
_worker_slots_lock = threading.Lock()


def _worker_cores(pool: list[int]) -> list[int]:
    """Pin each pool thread to its own core.

    ``i % len(pool)`` is wrong once config durations vary: ThreadPoolExecutor
    keeps a slow config in its slot while later ones finish, so the in-flight
    indices are not ``0..workers-1`` and two threads can land on the same
    core.  The core therefore belongs to the worker thread, not the config.
    """
    cpu = getattr(_worker_local, "cpu", None)
    if cpu is None:
        with _worker_slots_lock:
            slot = next(_worker_slots)
        cpu = pool[slot % len(pool)]
        _worker_local.cpu = cpu
    return [cpu]


def _existing_runs(
    machine: str, bench: str, config: str
) -> tuple[dict[str, Path], list[Path]]:
    """Valid runs already on disk per group; plus non-valid dirs.

    Duration is not part of this decision: work is fixed, so a valid run
    outside the 5-60 s window stays and is reported as ``out_of_gate``.
    """
    collected: dict[str, Path] = {}
    invalid: list[Path] = []
    base = ROOT / "data" / "raw" / machine / config / bench / "micro"
    for rd in sorted(base.glob("*")) if base.exists() else []:
        meta_p = rd / "meta.json"
        if not meta_p.exists():
            continue
        meta = json.loads(meta_p.read_text())
        g = meta["perf"]["event_group"]
        if meta["status"] == "valid":
            collected[g] = rd
        else:
            invalid.append(rd)
    return collected, invalid


def _profile_run(machine: str, profile: str) -> tuple[list[str], list[int]]:
    """Event groups and CPU pool the machine's micro profile declares.

    Groups are the full big-aligned set (10 on desktop, 19 on tp), so every
    event config of the machine is collected.  The pool is the full physical
    core set: 0-7 on desktop, the P-cores 0,2,4,6 on tp.
    """
    import tomllib

    with open(ROOT / "machines" / machine / "profiles" / f"{profile}.toml", "rb") as f:
        doc = tomllib.load(f)
    return list(doc["perf"]["groups"]), list(doc["run"]["affinity"])


def build_binaries(names: list[str]) -> dict[str, Path]:
    BIN.mkdir(parents=True, exist_ok=True)
    out = {}
    for name in sorted(set(names)):
        path = BIN / name
        subprocess.run(
            [
                "gcc",
                "-O2",
                "-march=native",
                "-o",
                str(path),
                str(MICRO / "src" / f"{name}.c"),
                "-lm",
            ],
            check=True,
        )
        out[name] = path
        print(f"compiled {name} -> {path}", flush=True)
    return out


def _argv_hybrid(cfg: dict) -> list[str]:
    return [str(cfg["seed"])] + [
        f"{s['fn']}:{s['params'][0]}:{s['params'][1]}:{s['params'][2]}:{s['units']}"
        for s in cfg["segments"]
    ]


def _argv_probe(cfg: dict) -> list[str]:
    pa, pb, pc = cfg["params"]
    return [
        str(cfg["seed"]),
        str(cfg["fn"]),
        str(pa),
        str(pb),
        str(pc),
        str(cfg["units"]),
    ]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--machine", default="magi_desktop")
    ap.add_argument(
        "--hybrid", action="store_true", help="collect the hybrid mixture corpus"
    )
    ap.add_argument(
        "--probe", action="store_true", help="collect the single-kernel probe library"
    )
    ap.add_argument("--only", default=None)
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument(
        "--workers",
        type=int,
        default=None,
        help="concurrent configs; default = core pool size",
    )
    ap.add_argument(
        "--groups",
        default=None,
        help=(
            "comma-separated event groups; default = every group listed in the "
            "machine's micro profile (full event set)"
        ),
    )
    ap.add_argument(
        "--dry-run", action="store_true", help="print the commands, do not collect"
    )
    args = ap.parse_args()
    if args.hybrid == args.probe:
        ap.error("pass exactly one of --hybrid or --probe")

    kind = "hybrid" if args.hybrid else "probe"
    spec = KINDS[kind]
    cfg_path = MICRO / ("configs.json" if kind == "hybrid" else "probe_configs.json")
    cfgs = json.loads(cfg_path.read_text())
    if args.only:
        cfgs = [c for c in cfgs if args.only in c["family"]]
    if args.limit:
        cfgs = cfgs[: args.limit]
    bins = build_binaries([Path(spec["src"]).stem])
    (MICRO / "work").mkdir(parents=True, exist_ok=True)
    profile_groups, pool = _profile_run(args.machine, spec["profile"])
    groups = args.groups.split(",") if args.groups else profile_groups

    def one(i_c: tuple[int, dict]) -> dict:
        i, c = i_c
        bench = f"hybrid_cfg{i:03d}_r" if kind == "hybrid" else f"{c['family']}_r"
        if kind == "hybrid":
            argv_tail = _argv_hybrid(c)
        else:
            argv_tail = _argv_probe(c)
        bin_path = bins[Path(spec["src"]).stem]
        wd = MICRO / "work" / kind / f"cfg{i:03d}"
        wd.mkdir(parents=True, exist_ok=True)
        cmd = SpecCommand(
            argv=[str(bin_path), *argv_tail],
            cwd=wd,
            raw=" ".join([Path(spec["src"]).stem, *argv_tail]),
        )
        if args.dry_run:
            return {
                "idx": i,
                "family": c["family"],
                "bench": bench,
                "argv": cmd.argv,
                "gate": "dry-run",
                "durations_s": [],
            }

        collected, invalid_dirs = _existing_runs(args.machine, bench, spec["config"])
        missing = [g for g in groups if g not in collected]
        if not missing:
            durations = [
                json.loads((collected[g] / "meta.json").read_text())["timing"][
                    "duration_s"
                ]
                for g in sorted(collected)
            ]
            return {
                "idx": i,
                "family": c["family"],
                "bench": bench,
                "argv": cmd.argv,
                "durations_s": durations,
                "statuses": [],
                "run_dirs": [],
                "groups_now": [],
                "groups_existing": sorted(collected),
                "gate": "existing",
                "out_of_gate": not all(5.0 <= d <= 60.0 for d in durations),
            }
        for rd in invalid_dirs:
            try:
                g = json.loads((rd / "meta.json").read_text())["perf"]["event_group"]
            except (OSError, KeyError, json.JSONDecodeError):
                continue
            if g in missing:
                shutil.rmtree(rd, ignore_errors=True)

        opts = CollectOptions(
            machine=args.machine,
            profile=spec["profile"],
            config=spec["config"],
            bench=bench,
            repeats=1,
            groups=missing,
            affinity=_worker_cores(pool),
            skip_correctness=True,
            keep_going=True,
            root=ROOT,
        )
        sums = collect_commands(opts, [cmd])
        if (wd / spec["artifact"]).exists():
            for sm in sums:
                shutil.copy(wd / spec["artifact"], sm.run_dir / spec["artifact"])
        durs = [s.duration_s for s in sums]
        ok = (
            bool(sums)
            and all(s.status == "valid" for s in sums)
            and all(5.0 <= d <= 60.0 for d in durs)
        )
        return {
            "idx": i,
            "family": c["family"],
            "bench": bench,
            "argv": cmd.argv,
            "durations_s": durs,
            "statuses": [s.status for s in sums],
            "run_dirs": [str(s.run_dir) for s in sums],
            "gate": "valid" if ok else "invalid",
            "groups_now": missing,
            "groups_existing": sorted(collected),
        }

    # One core per concurrent config: more workers than cores would just put
    # two kernels on the same physical core and corrupt the counters.
    workers = min(args.workers or len(pool), len(pool))
    if args.dry_run:
        results = [one((i, c)) for i, c in enumerate(cfgs)]
    else:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            results = list(ex.map(one, enumerate(cfgs)))
    report = {
        "machine": args.machine,
        "kind": kind,
        "configs": len(cfgs),
        "groups": groups,
        "workers": workers,
        "cores": pool,
        "results": results,
    }
    (MICRO / f"collection_report_{kind}_{args.machine}.json").write_text(
        json.dumps(report, indent=1)
    )
    nv = sum(r["gate"] != "invalid" for r in results)
    print(f"collected {len(results)} {kind} configs, {nv} kept")
    for r in results:
        if r["gate"] == "invalid":
            print("INVALID", r["family"], r["durations_s"], r["statuses"])
        elif r.get("out_of_gate"):
            print("OUT-OF-GATE", r["family"], r["durations_s"], "(kept)")


if __name__ == "__main__":
    main()
