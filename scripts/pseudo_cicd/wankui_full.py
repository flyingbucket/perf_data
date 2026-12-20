"""Wankui SPEC and fixed-work probes, with pinned PMU groups and paired lane controls."""

import csv
import shutil
import subprocess
import sys
import time
from bisect import bisect_right
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from itertools import accumulate, pairwise
from pathlib import Path

from perf_data import spec
from perf_data.config import Profile
from perf_data.instruction import _command, _complete, _measure, _policy
from perf_data.instruction_replay import (
    SUPPLEMENT_GROUPS,
    augment_curve,
    final_counts,
    project_counts,
)
from perf_data.instruction_trace import (
    CHANNELS,
    PERIOD,
    export_curve,
    instruction_blocks,
)
from perf_data.util import read_json, sha256_file, write_json

ROOT = Path(__file__).resolve().parents[2]
MACHINE = "wankui_desktop"
RUN = "20261220T094850Z-wankui-full12"
LOG = ROOT / "artifact_cicd" / RUN
OUT = ROOT / "data/delivery" / RUN
SETUP = ROOT / "data/wankui-setup"
CORES = [2, 4]
CONFIG = "gcc15_native_base"
GROUPS = {
    "branch": list(CHANNELS[:2]),
    "data_tlb": list(CHANNELS[2:]),
    **SUPPLEMENT_GROUPS,
}
NAMES = [c for names in GROUPS.values() for c in names]
HEADER = [
    "sample_index",
    "instructions",
    *("cpu_cycles" if c == "cycles" else c for c in NAMES),
]
FREQ = "3.7GHz"  # nominal base frequency; actual cpufreq policy is recorded per CPU
PROBES = ROOT / "benchmark/micros_hybrid/probe_configs.json"
SAMPLER = LOG / "instruction-sampler"
PROBE_BIN = LOG / "probe_library"


@dataclass
class Case:
    name: str
    size: str
    directory: Path
    commands: list
    checks: list
    probe: dict | None = None


def cases(kind):
    if kind == "probe":
        private = LOG / "probe-template"
        private.mkdir(exist_ok=True)
        configs = read_json(PROBES)
        assert len(configs) == len({p["name"] for p in configs}) == 45
        result = []
        for p in configs:
            argv = [
                str(PROBE_BIN),
                *map(str, [p["seed"], p["fn"], *p["params"], p["units"]]),
            ]
            result.append(
                Case(
                    p["name"],
                    "probe",
                    private,
                    [spec.SpecCommand(argv, private, " ".join(argv))],
                    [],
                    p,
                )
            )
        return result
    benches = (SETUP / "benchmarks.txt").read_text().splitlines()
    assert len(set(benches)) == len(benches) == 24
    result = []
    for size in ("test", "train", "ref"):
        for bench in benches:
            wd = spec.find_run_dir(MACHINE, CONFIG, bench, size, repository=SETUP)
            commands = spec.invoke(wd, MACHINE, repository=SETUP)
            checks = spec.invoke(wd, MACHINE, "compare.cmd", repository=SETUP)
            if (
                not commands
                or not checks
                or any(c.copy or c.cwd != wd for c in [*commands, *checks])
            ):
                raise ValueError(f"unexpected SPEC plan: {bench}/{size}")
            result.append(Case(bench, size, wd, commands, checks))
    return result


def measure(case, cpu, condition, group):
    base = OUT / condition / case.size / case.name
    folder = base / group
    folder.mkdir(parents=True, exist_ok=True)
    names = GROUPS[group]
    checks = case.checks
    if case.probe:
        argv = [
            sys.executable,
            str(Path(__file__).resolve()),
            "check-probe",
            case.name,
            str(folder / "probe.json"),
        ]
        checks = [
            spec.SpecCommand(argv, case.directory, "check fixed-work probe result")
        ]
    timing = folder / "timing.json"
    if _complete(base, group, len(case.commands)) and timing.exists():
        r = read_json(folder / "current.json")
        if r["cpu"] != cpu or r["channels"] != names or r["output_check"] != "passed":
            raise ValueError(f"checkpoint does not match {folder}")
        return base
    profile = Profile.model_validate(
        {
            "name": "wankui_single",
            "workload": {
                "kind": "speed" if case.name.endswith("_s") else "rate",
                "parallel": "single",
            },
            "run": {
                "size": case.size,
                "affinity": [cpu],
                "repeats": 1,
                "timeout_s": 14400,
            },
            "perf": {"groups": list(GROUPS)},
        }
    )
    start = time.time()
    print(f"{condition} start {case.name}/{case.size} {group} cpu{cpu}", flush=True)
    _measure(
        base,
        group,
        names,
        cpu,
        0,
        SAMPLER,
        case.directory,
        case.commands,
        checks,
        profile,
        False,
    )
    r = read_json(folder / "current.json")
    if not _complete(base, group, len(case.commands)) or r["output_check"] != "passed":
        raise RuntimeError(f"{folder}: {r.get('reason', 'incomplete')}")
    write_json(timing, {"start": start, "end": time.time(), "cpu": cpu}, durable=True)
    print(f"{condition} done {case.name}/{case.size} {group} cpu{cpu}", flush=True)
    return base


def check_probe(name, target):
    (config,) = [p for p in read_json(PROBES) if p["name"] == name]
    actual = read_json(Path("probe.json"))
    for key in ("fn", "params", "seed", "units", "iters"):
        if actual[key] != config[key]:
            raise ValueError(f"probe {name}: {key} mismatch")
    write_json(Path(target), actual)


def trace(base, group, idx):
    entry = read_json(base / group / "current.json")["invocations"][idx]
    return base / entry["raw"]


def signature(raw, names):
    counts = final_counts(raw, names)
    total = counts["instructions"]
    # Events per instruction at equal fractional instruction progress, for the pilot only.
    slices = list(
        project_counts(instruction_blocks(raw, names), names, total, 32, range(1, 33))
    )
    return total, [[row[i] * 32 / total for row in slices] for i in range(len(names))]


def errors(curve, reference, scale):
    return [
        abs(sum(curve) - sum(reference)) / scale,
        sum(abs(a - b) for a, b in zip(curve, reference, strict=True)) / scale,
    ]


def assess(s1, parallel, s2, names):
    total, curves = s2
    records = {}
    passed = True
    for i, name in enumerate(names):
        ref = curves[i]
        scale = max(sum(ref), len(ref) * 1e-6)

        para = errors(parallel[1][i], ref, scale)
        noise = errors(s1[1][i], ref, scale)
        ok = all(
            x <= max(floor, 2 * y)
            for x, y, floor in zip(para, noise, (0.10, 0.15), strict=True)
        )
        passed &= ok
        records[name] = {
            "parallel_vs_serial": para,
            "serial_vs_serial": noise,
            "passed": ok,
        }
    inst = abs(parallel[0] / total - 1)
    passed &= inst <= max(0.01, 2 * abs(s1[0] / total - 1))
    return {"passed": passed, "instruction_delta": inst, "channels": records}


def pilot(kind, selected):
    target = OUT / f"{kind}-concurrency.json"
    if target.is_file():
        return read_json(target)["lanes"]
    keys = ("chase_llc", "branch_50") if kind == "probe" else ("502.gcc_r", "505.mcf_r")
    controls = [
        next(c for c in selected if c.name == k and c.size in ("probe", "train"))
        for k in keys
    ]
    records = []
    for group, names in GROUPS.items():
        with ThreadPoolExecutor(2) as pool:
            passes = {}
            for label in ("serial1", "dual", "serial2"):
                condition = f"pilot/{kind}/{label}"
                if label == "dual":
                    jobs = [
                        pool.submit(measure, c, cpu, condition, group)
                        for c, cpu in zip(controls, CORES, strict=True)
                    ]
                    passes[label] = [f.result() for f in jobs]
                else:
                    passes[label] = [
                        measure(c, cpu, condition, group)
                        for c, cpu in zip(controls, CORES, strict=True)
                    ]
        times = [read_json(p / group / "timing.json") for p in passes["dual"]]
        overlap = min(t["end"] for t in times) - max(t["start"] for t in times)
        fraction = overlap / min(t["end"] - t["start"] for t in times)
        for i, c in enumerate(controls):
            for idx in range(len(c.commands)):
                result = assess(
                    *(
                        signature(trace(passes[label][i], group, idx), names)
                        for label in ("serial1", "dual", "serial2")
                    ),
                    names,
                )
                result.update(
                    bench=c.name, invocation=idx, group=group, overlap_fraction=fraction
                )
                result["passed"] &= fraction >= 0.8
                records.append(result)
    lanes = 2 if all(r["passed"] for r in records) else 1
    write_json(
        target,
        {
            "lanes": lanes,
            "results": records,
            "metrics": ["relative event rate", "normalized mean absolute curve error"],
            "thresholds": "max(10% rate, 2x serial noise); max(15% curve error, 2x serial noise); max(1% instructions, 2x noise); 80% overlap of shorter trial",
        },
        durable=True,
    )
    print(f"{kind} pilot: selected {lanes} lane(s)", flush=True)
    return lanes


def inspect_curve(path, bins):
    widths = []
    totals = [0] * len(NAMES)
    with path.open() as f:
        reader = csv.reader(f)
        if next(reader) != HEADER:
            raise ValueError(f"bad curve header {path}")
        for idx, row in enumerate(reader):
            number, n, *counts = map(int, row)
            if number != idx or n <= 0 or len(counts) != len(NAMES) or min(counts) < 0:
                raise ValueError(f"{path}: invalid row {idx}")
            widths.append(n)
            totals = [a + b for a, b in zip(totals, counts, strict=True)]
    cumulative = list(accumulate(widths))
    total = cumulative[-1]
    edges = [
        0,
        *(bisect_right(cumulative, i * total / bins) for i in range(1, bins)),
        len(widths),
    ]
    return {
        "instructions": total,
        "blocks": len(widths),
        "channel_totals": totals,
        "decodable": all(a < b for a, b in pairwise(edges)),
        "bins": bins,
    }


def merge(case, base):
    dest = base / "coverage.json"
    if dest.exists():
        return
    kind = "probe" if case.probe else "spec_2017"
    leaf = (
        Path(MACHINE)
        / kind
        / (f"probe_{FREQ}" if case.probe else f"spec_2017_{FREQ.lower()}")
    )
    bins = 64 if case.probe else 1024
    parts = []
    rows = []
    first, *rest = GROUPS
    for idx, command in enumerate(case.commands):
        raws = {g: trace(base, g, idx) for g in GROUPS}
        reference = base / f"reference-{idx}.csv"
        expected = export_curve(
            [(raws[first], GROUPS[first])], reference, channels=GROUPS[first]
        )
        part = base / f"progress-{idx}.csv"
        extras = augment_curve(
            reference,
            part,
            {g: raws[g] for g in rest},
            expected,
            reference_channels=GROUPS[first],
            groups=GROUPS,
        )
        pmu = {first: final_counts(raws[first], GROUPS[first]), **extras}
        info = inspect_curve(part, bins)
        if info["channel_totals"] != [pmu[g][n] for g in GROUPS for n in GROUPS[g]]:
            raise ValueError(f"hardware totals differ from export in {part}")
        rows.append(
            dict(
                invocation=idx,
                command=_command(command),
                raw={g: str(p.relative_to(OUT)) for g, p in raws.items()},
                totals=pmu,
                csv=str(part.relative_to(OUT)),
                **info,
            )
        )
        parts.append(part)
    outputs = []
    if case.size in ("probe", "ref"):
        for idx, (part, row) in enumerate(zip(parts, rows, strict=True)):
            name = (
                f"aligned_probe_{case.name}_{FREQ}_phase0.csv"
                if case.probe
                else f"aligned_spec_{case.name}_{FREQ}_ref{idx}.csv"
            )
            root = "curves" if row["decodable"] else "short_curves"
            dst = OUT / root / leaf / name
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(part, dst)
            outputs.append(
                {
                    "path": str(dst.relative_to(OUT)),
                    "decodable": row["decodable"],
                    "bins": bins,
                }
            )
    else:
        # perf_pred uses whole train/test inputs. Preserve invocation boundaries in 'parts'.
        tmp = base / "whole.csv"
        with tmp.open("w", newline="") as out:
            writer = csv.writer(out)
            writer.writerow(HEADER)
            number = 0
            for part in parts:
                with part.open() as src:
                    reader = csv.reader(src)
                    next(reader)
                    for row in reader:
                        writer.writerow([number, *row[1:]])
                        number += 1
        info = inspect_curve(tmp, bins)
        root = "curves" if info["decodable"] else "short_curves"
        dst = OUT / root / leaf / f"aligned_spec_{case.name}_{FREQ}_{case.size}.csv"
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp.replace(dst)
        outputs.append(dict(path=str(dst.relative_to(OUT)), **info))
    binaries = {(c.cwd / c.argv[0]).resolve() for c in case.commands}
    write_json(
        dest,
        {
            "bench": case.name,
            "size": case.size,
            "invocations": rows,
            "outputs": outputs,
            "checks": [_command(c) for c in case.checks],
            "probe_config": case.probe,
            "binaries": {str(p): sha256_file(p) for p in binaries},
        },
        durable=True,
    )


def collect(kind):
    selected = cases(kind)
    lanes = pilot(kind, selected)

    def lane(i):
        for c in selected[i::lanes]:
            for group in GROUPS:
                base = measure(c, CORES[i], "measurements", group)
            merge(c, base)

    with ThreadPoolExecutor(lanes) as pool:
        list(pool.map(lane, range(lanes)))
    print(f"{kind}: completed {len(selected)} cases", flush=True)


def finish():
    coverages = sorted((OUT / "measurements").glob("*/*/coverage.json"))
    expected = {(c.size, c.name) for kind in ("probe", "spec") for c in cases(kind)}
    results = [read_json(p) for p in coverages]
    if (
        len(results) != len(expected)
        or {(r["size"], r["bench"]) for r in results} != expected
    ):
        raise ValueError("incomplete SPEC/probe coverage")
    count = 0
    for p, r in zip(coverages, results, strict=True):
        for g in GROUPS:
            receipt = read_json(p.parent / g / "current.json")
            if (
                not _complete(p.parent, g, len(r["invocations"]))
                or receipt["output_check"] != "passed"
            ):
                raise ValueError(f"incomplete receipt in {p.parent}/{g}")
            count += len(receipt["invocations"])
        for item in r["outputs"]:
            assert (
                inspect_curve(OUT / item["path"], item["bins"])["decodable"]
                == item["decodable"]
            )
    write_json(
        OUT / "manifest.json",
        {
            "machine": MACHINE,
            "run": RUN,
            "frequency_ghz": 3.7,
            "frequency_source": "nominal base, not locked",
            "cpufreq": {str(cpu): _policy(cpu) for cpu in CORES},
            "period": PERIOD,
            "groups": GROUPS,
            "channels": NAMES,
            "mapping": dict(zip(NAMES, HEADER[2:], strict=True)),
            "exclude_kernel": True,
            "pmu": "cpu",
            "alignment": "reference branch pass with other measured groups projected by normalized retired instructions; count-conserving integer interpolation within blocks",
            "collected_pmu_traces": count,
            "probe_cases": 45,
            "spec_benchmarks": 24,
            "sizes": ["test", "train", "ref"],
            "collected_cases": len(coverages),
            "coverage": [str(p.relative_to(OUT)) for p in coverages],
            "git_commit": subprocess.check_output(
                ["git", "rev-parse", "HEAD"], text=True
            ).strip(),
        },
        durable=True,
    )
    print(f"verified {len(coverages)} cases, {count} production traces", flush=True)


if __name__ == "__main__":
    if sys.argv[1] == "check-probe":
        check_probe(sys.argv[2], sys.argv[3])
    elif sys.argv[1] in ("probe", "spec"):
        collect(sys.argv[1])
    elif sys.argv[1] == "finish":
        finish()
    else:
        raise SystemExit("expected probe, spec, finish, or check-probe")
