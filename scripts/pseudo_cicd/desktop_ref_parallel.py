"""Run isolated ref invocations on physical cores and compare measured PMU curves."""

import csv
import json
import os
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from perf_data import spec
from perf_data.config import load_profile, load_machine
from perf_data.instruction import SOURCE, _complete, _measure, _policy, _publish
from perf_data.instruction_trace import CHANNELS, export_curve
from perf_data.static import ensure_static, static_path
from perf_data.util import read_json, write_json

ROOT = Path.cwd()
RUN = sys.argv[1]
LOG = ROOT / "artifact_cicd" / RUN
MACHINE = os.environ.get("PERF_TASK_MACHINE", "magi_desktop")
CONFIG = "gcc16_native_base"
PROFILE = (
    "rate_single_ref_generic_p" if MACHINE == "magi_tp" else "rate_single_ref_generic"
)
BENCHES = ["500.perlbench_r", "502.gcc_r", "503.bwaves_r", "525.x264_r", "557.xz_r"]
cpu_count = 8
profile = load_profile(MACHINE, PROFILE)
contexts = {}
sampler = LOG / "instruction-sampler"


def setup():
    sibling_lists = [
        Path(
            f"/sys/devices/system/cpu/cpu{i}/topology/thread_siblings_list"
        ).read_text()
        for i in ((0, 2) if MACHINE == "magi_tp" else range(cpu_count))
    ]
    assert len(set(sibling_lists)) == len(sibling_lists)
    subprocess.run(["cc", "-std=c11", "-O2", SOURCE, "-o", sampler], check=True)
    ensure_static(load_machine(MACHINE), MACHINE, ROOT)
    for bench in BENCHES:
        prepared = spec.find_run_dir(MACHINE, CONFIG, bench, "ref")
        cmds = spec.invoke(prepared, MACHINE)
        checks = spec.invoke(prepared, MACHINE, "compare.cmd")
        # The x264 passes share stats and validated frame files. Keep the full chain together.
        tasks = (
            [tuple(range(len(cmds)))]
            if bench == "525.x264_r"
            else [(i,) for i in range(len(cmds))]
        )
        mapped = {}
        for task in tasks:
            if len(task) > 1:
                mapped[task] = checks
                continue
            cmd = cmds[task[0]]
            output = (
                cmd.argv[cmd.argv.index("-o") + 1]
                if bench == "502.gcc_r"
                else cmd.stdout.name
            )
            mapped[task] = [c for c in checks if c.argv[-1] == output]
            assert len(mapped[task]) == 1, (bench, task, output)
        assert sum(map(len, mapped.values())) == len(checks)
        args = [
            str(ROOT / ".venv/bin/perf-data"),
            "collect",
            "--machine",
            MACHINE,
            "--profile",
            PROFILE,
            "--bench",
            bench,
            "--config",
            CONFIG,
            "--dry-run",
        ]
        plan, _ = json.JSONDecoder().raw_decode(
            subprocess.check_output(args, text=True)
        )
        contexts[bench] = (prepared, cmds, mapped, plan)


def measure(condition, task, cpu, *, group="model", channels=CHANNELS):
    bench, indices = task
    prepared, commands, checks, _plan = contexts[bench]
    base = ROOT / "data/instruction_trials" / RUN / condition / bench / str(indices[0])
    (base / group).mkdir(parents=True, exist_ok=True)
    meta = base / "measurement.json"
    if meta.exists():
        saved = read_json(meta)
        if saved["cpu"] == cpu and _complete(base, group, len(indices)):
            current = read_json(base / group / "current.json")
            if current["channels"] != list(channels):
                raise ValueError(f"channel mismatch in {base}")
            return saved
    start = time.time()
    print(condition, "start", bench, indices, "cpu", cpu, flush=True)
    _measure(
        base,
        group,
        list(channels),
        cpu,
        int(Path("/sys/devices/cpu_core/type").read_text())
        if MACHINE == "magi_tp"
        else 0,
        sampler,
        prepared,
        [commands[i] for i in indices],
        checks[indices],
        profile,
        False,
    )
    receipt = read_json(base / group / "current.json")
    if not receipt["complete"] or receipt["output_check"] != "passed":
        raise RuntimeError((condition, bench, indices, receipt.get("reason")))
    result = {
        "bench": bench,
        "indices": indices,
        "cpu": cpu,
        "condition": condition,
        "base": str(base),
        "start": start,
        "finish": time.time(),
    }
    write_json(meta, result)
    print(condition, "done", bench, indices, "cpu", cpu, flush=True)
    return result


def concurrent(condition, tasks, cores):
    def lane(i):
        return [measure(condition, task, cores[i]) for task in tasks[i :: len(cores)]]

    with ThreadPoolExecutor(len(cores)) as pool:
        return [r for batch in pool.map(lane, range(len(cores))) for r in batch]


def curve(result):
    base = Path(result["base"])
    entry = read_json(base / "model/current.json")["invocations"][0]
    csvpath = base / "pilot.csv"
    info = export_curve([(base / entry["raw"], list(CHANNELS))], csvpath)
    assert info["decodable"], info
    with csvpath.open() as fp:
        rows = [
            [int(row[c]) for c in ("instructions", *CHANNELS)]
            for row in csv.DictReader(fp)
        ]
    total = info["instructions"]
    bins = [[0] * 6 for _ in range(1024)]
    progress = 0
    for row in rows:
        progress += row[0]
        # perf_pred uses searchsorted(right): a row ending exactly at a cut belongs to the preceding bin.
        idx = min(1023, (progress * 1024 - 1) // total)
        for j, v in enumerate(row):
            bins[idx][j] += v
    return (
        total,
        [sum(row[k] for row in rows) / total for k in range(1, 6)],
        [[b[k] / b[0] for b in bins] for k in range(1, 6)],
    )


def diff(sample, baseline):
    a, rates, curves = sample
    b, ref, targets = baseline
    return {
        "instructions": abs(a / b - 1),
        "mean_rates": [abs(x - y) / max(y, 1e-6) for x, y in zip(rates, ref)],
        "curve_nmae": [
            sum(abs(x - y) for x, y in zip(s, t)) / max(sum(t), 1024e-6)
            for s, t in zip(curves, targets)
        ],
    }


def compare(parallel, serial_runs):
    results = []
    for p, (s1, s2) in zip(parallel, serial_runs):
        baseline = curve(s2)
        para = diff(curve(p), baseline)
        noise = diff(curve(s1), baseline)
        ok = para["instructions"] <= max(0.01, 2 * noise["instructions"])
        for metric, floor in (("mean_rates", 0.10), ("curve_nmae", 0.15)):
            ok &= all(
                x <= max(floor, 2 * y) for x, y in zip(para[metric], noise[metric])
            )
        results.append(
            {
                "bench": p["bench"],
                "invocation": p["indices"][0],
                "cpu": p["cpu"],
                "parallel_elapsed": p["finish"] - p["start"],
                "serial_elapsed": s2["finish"] - s2["start"],
                "parallel_vs_serial": para,
                "serial_vs_serial": noise,
                "passed": ok,
            }
        )
    return results


def publish(selected):
    for bench, (prepared, cmds, checks, plan) in contexts.items():
        runs = [r for r in selected if r["bench"] == bench]
        entries = []
        root = (
            ROOT
            / "data/instruction"
            / MACHINE
            / "all"
            / "4.8GHz"
            / CONFIG
            / bench
            / "ref"
            / RUN
        )
        base = root / "repeat-1"
        (base / "model").mkdir(parents=True, exist_ok=True)
        for run in runs:
            original = Path(run["base"])
            receipt = read_json(original / "model/current.json")
            for index, item in zip(run["indices"], receipt["invocations"], strict=True):
                raw = original / item["raw"]
                dest = base / "model" / f"invocation-{index}"
                dest.mkdir(exist_ok=True)
                dst = dest / raw.name
                if not dst.exists():
                    os.link(raw, dst)
                shutil.copyfile(raw.parent / "receipt.json", dest / "receipt.json")
                entries.append(
                    dict(
                        item,
                        invocation=index,
                        raw=str(dst.relative_to(base)),
                        cpu=run["cpu"],
                        start=run["start"],
                        finish=run["finish"],
                        condition=run["condition"],
                    )
                )
        entries.sort(key=lambda e: e["invocation"])
        assert [e["invocation"] for e in entries] == list(range(len(cmds)))
        cores = sorted({e["cpu"] for e in entries})
        plan.update(
            cpu_pool=cores,
            cpufreq_policy={str(cpu): _policy(cpu) for cpu in cores},
            task_run=RUN,
            scheduling="taskset per independent invocation, x264 chain sequential",
        )
        write_json(root / "plan.json", plan)
        shutil.copyfile(static_path(ROOT, MACHINE), root / "static.toml")
        shutil.copyfile(
            ROOT / "machines" / MACHINE / "machine.toml", root / "machine.toml"
        )
        write_json(
            base / "model/current.json",
            {
                "group": "model",
                "channels": list(CHANNELS),
                "complete": True,
                "output_check": "passed",
                "invocations": entries,
            },
        )
        report = _publish(base, plan, {"model": list(CHANNELS)})
        print(
            bench,
            report["collected"],
            "collected",
            report["decodable"],
            "decodable",
            flush=True,
        )
        (LOG / f"{bench}.log").write_text(
            f"{base}/coverage.json: {report['collected']} collected\n"
        )


def main():
    setup()
    perl, gcc, bwaves, _x264, xz = BENCHES
    # Two validated ref controls under real co-runners, then two isolated repeats each.
    pilot = [
        (gcc, (1,)),
        (bwaves, (0,)),
        (perl, (0,)),
        (xz, (0,)),
        (gcc, (0,)),
        (perl, (1,)),
        (bwaves, (1,)),
        (gcc, (2,)),
    ]
    parallel = concurrent("pilot8", pilot, list(range(8)))
    controls = [
        [measure(f"serial{r}", task, cpu) for r in (1, 2)]
        for cpu, task in enumerate(pilot[:2])
    ]
    comparison = compare(parallel[:2], controls)
    write_json(LOG / "comparison8.json", comparison)
    print("eight-way comparison", json.dumps(comparison), flush=True)
    all_tasks = [
        (bench, task)
        for bench, (_, _, checks, _) in contexts.items()
        for task in checks
    ]
    if all(r["passed"] for r in comparison):
        selected = parallel + concurrent(
            "parallel8", [t for t in all_tasks if t not in pilot], list(range(8))
        )
    else:
        # Retest lower concurrency before adopting it for the rest of the corpus.
        for n in (4, 2):
            pilots = concurrent(f"pilot{n}", pilot[:n], list(range(n)))
            comparison = compare(pilots[:2], controls)
            write_json(LOG / f"comparison{n}.json", comparison)
            print(n, "way comparison", json.dumps(comparison), flush=True)
            if all(r["passed"] for r in comparison):
                selected = pilots + concurrent(
                    f"parallel{n}",
                    [t for t in all_tasks if t not in pilot[:n]],
                    list(range(n)),
                )
                break
        else:
            raise RuntimeError(
                "2/4/8-way controls differ from isolated repeats; no dataset published"
            )
    publish(selected)


if __name__ == "__main__":
    main()
