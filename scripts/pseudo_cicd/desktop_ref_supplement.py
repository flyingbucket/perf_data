"""Replay the two supplementary groups on the same cores as the accepted model run."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory

import desktop_ref_parallel as worker
from perf_data.instruction_replay import SUPPLEMENT_GROUPS, augment_curve
from perf_data.instruction_trace import CHANNELS, export_curve
from perf_data.util import read_json, sha256_file, write_json

BASELINE = worker.ROOT / "data/delivery" / sys.argv[2]
DEST = BASELINE.parent / worker.RUN


def schedule(manifest):
    queues = {cpu: [] for cpu in ((0, 2) if worker.MACHINE == "magi_tp" else (0, 1))}
    for run in manifest["runs"]:
        plan = run["plan"]
        bench = plan["benchmark"]
        _, commands, tasks, current = worker.contexts[bench]
        for key in (
            "binary_sha256",
            "config_sha256",
            "commands",
            "output_checks",
            "fingerprint",
            "sample_period_instructions",
            "frequency_ghz",
            "workload",
            "size",
            "pmu",
        ):
            if plan[key] != current[key]:
                raise ValueError(f"{bench}: baseline and current {key} differ")
        (original,) = run["groups"]
        if (
            original["channels"] != list(worker.CHANNELS)
            or not original["complete"]
            or original["output_check"] != "passed"
            or run["decodable"] != len(commands)
        ):
            raise ValueError(f"{bench}: incomplete baseline")
        for indices in tasks:
            (cpu,) = {
                original["invocations"][i].get("cpu", original.get("cpu"))
                for i in indices
            }
            if worker._policy(cpu) != plan["cpufreq_policy"][str(cpu)]:
                raise ValueError(f"{bench}: cpu{cpu} policy changed")
            queues[cpu].append((bench, indices))
    if sum(len(indices) for lane in queues.values() for _, indices in lane) != 18:
        raise ValueError("expected 18 SPEC ref invocations")
    return queues


def collect_lane(cpu, tasks):
    results = []
    for group, channels in SUPPLEMENT_GROUPS.items():
        for task in tasks:
            results.append(
                worker.measure(group, task, cpu, group=group, channels=channels)
            )
    return results


def package(manifest, results, stage):
    # Baseline provenance (original coverage, per-group receipts and native traces).
    if (BASELINE / "source").is_dir():
        shutil.copytree(BASELINE / "source", stage / "source")
    shutil.copytree(BASELINE / "machines", stage / "machines")
    shutil.copyfile(BASELINE / "manifest.json", stage / "baseline-manifest.json")
    for comparison in BASELINE.glob("comparison*.json"):
        shutil.copyfile(comparison, stage / comparison.name)
    manifest["baseline"] = BASELINE.name
    manifest["task_run"] = worker.RUN
    manifest["progress_alignment"] = (
        "original model rows; supplementary counts projected by normalized retired instructions, linear within measured blocks, integer totals conserved"
    )
    manifest["alignment"] = "perfcount_x86_sample_index"
    audit = worker.LOG / "reboot-audit.json"
    if worker.MACHINE == "magi_tp" and audit.is_file():
        manifest["reboot_audit"] = "source/reboot-audit.json"
        (stage / "source").mkdir(exist_ok=True)
        shutil.copyfile(audit, stage / manifest["reboot_audit"])
        manifest["scheduling"] = (
            "Model traces marked verified in the reboot audit were collected with two P-core lanes. "
            "After the reboot all remaining runs were serialized on their original P cores."
        )
    for run in manifest["runs"]:
        plan = run["plan"]
        bench = plan["benchmark"]
        (original,) = run["groups"]
        # All raw paths in this manifest are relative to the dataset root.
        baseline_dir = Path("source") / Path(
            run.pop("coverage_source")
        ).parent.relative_to(worker.ROOT)
        run["baseline_coverage"] = str(baseline_dir / "coverage.json")
        coverage_dir = worker.ROOT / baseline_dir.relative_to("source")
        if not (stage / baseline_dir).exists():
            for name in (
                "coverage.json",
                "model/current.json",
                "../plan.json",
                "../machine.toml",
                "../static.toml",
            ):
                dest = stage / baseline_dir / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(coverage_dir / name, dest)
            for entry in original["invocations"]:
                raw = Path(entry["raw"])
                for name in (raw, raw.parent / "receipt.json"):
                    dest = stage / baseline_dir / name
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(coverage_dir / name, dest)
            for row in read_json(coverage_dir / "coverage.json")["invocations"]:
                dest = stage / baseline_dir / row["csv"]
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(coverage_dir / row["csv"], dest)
        for entry in original["invocations"]:
            entry["raw"] = str(baseline_dir / entry["raw"])
        traces = [{} for item in run["invocations"]]
        for group, channels in SUPPLEMENT_GROUPS.items():
            entries = []
            for measurement in results:
                if measurement["bench"] != bench or measurement["condition"] != group:
                    continue
                base = Path(measurement["base"])
                receipt = read_json(base / group / "current.json")
                for i, entry in zip(
                    measurement["indices"], receipt["invocations"], strict=True
                ):
                    raw = base / entry["raw"]
                    rel = Path("source") / raw.relative_to(worker.ROOT)
                    (stage / rel).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(raw, stage / rel)
                    shutil.copyfile(
                        raw.parent / "receipt.json",
                        (stage / rel).parent / "receipt.json",
                    )
                    entries.append(
                        dict(entry, invocation=i, cpu=measurement["cpu"], raw=str(rel))
                    )
                    traces[i][group] = stage / rel
            entries.sort(key=lambda e: e["invocation"])
            if [e["invocation"] for e in entries] != list(range(run["planned"])):
                raise ValueError(f"{bench} {group}: missing or duplicate invocation")
            run["groups"].append(
                {
                    "group": group,
                    "channels": channels,
                    "complete": True,
                    "output_check": "passed",
                    "invocations": entries,
                }
            )
        plan.update(
            task_run=worker.RUN,
            alignment=manifest["alignment"],
            groups={g["group"]: g["channels"] for g in run["groups"]},
            requested_groups=[g["group"] for g in run["groups"]],
            baseline_sampler_sha256=plan["sampler_sha256"],
            sampler_sha256=sha256_file(worker.SOURCE),
        )
        for names in SUPPLEMENT_GROUPS.values():
            plan["event_mapping"].update({n: n.replace("_", "-") for n in names})
        for item in run["invocations"]:
            idx = item["invocation"]
            csvpath = Path(item["csv"])
            progress = Path("progress_curves") / csvpath.relative_to("curves")
            item["supplement_totals"] = augment_curve(
                BASELINE / csvpath, stage / progress, traces[idx], item
            )
            item["progress_csv"] = str(progress)
            native = [(stage / original["invocations"][idx]["raw"], list(CHANNELS))]
            native.extend(
                (traces[idx][g], names) for g, names in SUPPLEMENT_GROUPS.items()
            )
            channels = [name for _, names in native for name in names]
            info = export_curve(native, stage / csvpath, channels=channels)
            item.update(info)
            if not info["decodable"]:
                item.pop("csv")
                partial = Path("sample_index_partial") / csvpath.relative_to("curves")
                (stage / partial).parent.mkdir(parents=True, exist_ok=True)
                (stage / csvpath).rename(stage / partial)
                item["partial_csv"] = str(partial)
        run["decodable"] = sum(row["decodable"] for row in run["invocations"])
        print(
            bench,
            run["decodable"],
            "strict,",
            len(traces),
            "progress-aligned",
            flush=True,
        )
    write_json(stage / "manifest.json", manifest)


def main():
    worker.setup()
    manifest = read_json(BASELINE / "manifest.json")
    queues = schedule(manifest)
    workers = 1 if worker.MACHINE == "magi_tp" else len(queues)
    with ThreadPoolExecutor(workers) as pool:
        futures = [
            pool.submit(collect_lane, cpu, tasks) for cpu, tasks in queues.items()
        ]
        results = [record for f in futures for record in f.result()]
    if not DEST.exists():
        with TemporaryDirectory(dir=DEST.parent) as tmp:
            stage = Path(tmp) / "bundle"
            package(manifest, results, stage)
            stage.rename(DEST)


if __name__ == "__main__":
    main()
