"""Collect single-thread SPEC invocations using retired-instruction overflows."""

from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import subprocess
import tempfile
import tomllib
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import asdict
from pathlib import Path
from uuid import uuid4

from . import spec
from .collect import (
    CollectOptions,
    _check_commands,
    _check_smt,
    _slot_command,
    _terminate,
    _workload_env,
)
from .config import load_bundle, spec_config_path
from .instruction_trace import CHANNELS, PERIOD, export_curve, intervals
from .static import ensure_static, static_path
from .util import read_json, sha256_file, sha256_json, utc_now, write_json

SOURCE = Path(__file__).with_name("instruction_sampler.c")


def _command(command):
    return {k: str(v) if isinstance(v, Path) else v for k, v in asdict(command).items()}


def _policy(cpu):
    base = Path(f"/sys/devices/system/cpu/cpu{cpu}/cpufreq")
    return {
        f: (base / f).read_text().strip()
        for f in (
            "scaling_driver",
            "scaling_governor",
            "scaling_min_freq",
            "scaling_max_freq",
        )
        if (base / f).is_file()
    }


def _run(command, prefix, timeout, env, directory):
    with ExitStack() as stack:
        stdin = (
            stack.enter_context(command.stdin.open("rb"))
            if command.stdin
            else subprocess.DEVNULL
        )
        stdout = stack.enter_context(
            (command.stdout or directory / "stdout").open(
                "ab" if command.stdout_append else "wb"
            )
        )
        stderr = (
            subprocess.STDOUT
            if command.stderr_to_stdout
            else stack.enter_context(
                (command.stderr or directory / "stderr").open(
                    "ab" if command.stderr_append else "wb"
                )
            )
        )
        process = subprocess.Popen(
            [*prefix, *command.argv],
            cwd=command.cwd,
            env=env,
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
            start_new_session=True,
        )
        try:
            return process.wait(timeout=timeout)
        except BaseException:
            _terminate(process)
            raise


def _intact(base, entry):
    path = base / entry["raw"]
    return (
        "blocks" in entry
        and path.is_file()
        and path.stat().st_size == entry.get("raw_bytes")
    )


def _receipts(base, groups):
    receipts = []
    for group in groups:
        pointer = base / group / "current.json"
        if pointer.is_file():
            receipts.append(read_json(pointer))
        else:
            receipts.append(
                {
                    "group": group,
                    "complete": False,
                    "invocations": [],
                    "reason": "not collected",
                }
            )
    return receipts


def _published(base, groups):
    coverage = base / "coverage.json"
    if not coverage.is_file():
        return False
    report = read_json(coverage)
    return report["groups"] == _receipts(base, groups) and all(
        "csv" not in row or (base / row["csv"]).is_file()
        for row in report["invocations"]
    )


def _complete(base, group, n):
    pointer = base / group / "current.json"
    if not pointer.is_file():
        return False
    receipt = read_json(pointer)
    return (
        receipt["complete"]
        and len(receipt["invocations"]) == n
        and all(_intact(base, entry) for entry in receipt["invocations"])
    )


def _measure(
    base, group, channels, cpu, pmu, sampler, prepared, commands, checks, profile, force
):
    attempt = Path(tempfile.mkdtemp(prefix="run-", dir=base / group))
    receipt = {
        "group": group,
        "channels": channels,
        "cpu": cpu,
        "started": utc_now(),
        "invocations": [],
        "output_check": "pending" if checks else "skipped",
        "complete": False,
    }
    pointer = base / group / "current.json"
    previous = read_json(pointer) if pointer.is_file() else {}
    reusable = (
        previous.get("invocations", [])
        if previous.get("output_check") != "failed" and not force
        else []
    )
    entries = receipt["invocations"]
    timeout = profile.run.timeout_s
    env = _workload_env(profile.workload)
    if checks:
        specperl = next(
            (c.argv[0] for c in checks if Path(c.argv[0]).name == "specperl"), None
        )
        if specperl:
            env["SPEC"] = str(Path(specperl).resolve().parents[1])
    try:
        # Each event group gets its own SPEC outputs. Pass 2 still sees pass 1's files.
        with tempfile.TemporaryDirectory(
            prefix=".instruction-", dir=prepared.parent
        ) as tmp:
            cwd = Path(tmp)
            subprocess.run(
                ["cp", "-a", "--reflink=auto", str(prepared) + "/.", cwd], check=True
            )
            for index, original in enumerate(commands):
                command = _slot_command(original, prepared, cwd)
                if index < len(reusable) and _intact(base, reusable[index]):
                    # Replay the command to regenerate files for dependent invocations.
                    if _run(
                        command, ["taskset", "-c", str(cpu)], timeout, env, attempt
                    ):
                        raise ValueError(
                            f"dependency replay failed at invocation {index}"
                        )
                    entries.append(reusable[index])
                    continue
                raw = attempt / f"invocation-{index}.csv"
                prefix = [
                    "taskset",
                    "-c",
                    str(cpu),
                    str(sampler),
                    str(raw),
                    str(cpu),
                    str(pmu),
                    str(PERIOD),
                    "instructions",
                    *channels,
                    "--",
                ]
                entry = {
                    "invocation": index,
                    "raw": str(raw.relative_to(base)),
                    "exit_code": None,
                }
                entries.append(entry)
                rc = _run(command, prefix, timeout, env, attempt)
                entry["exit_code"] = rc
                if rc:
                    stderr = command.stderr or attempt / "stderr"
                    if command.stderr_to_stdout:
                        stderr = command.stdout or attempt / "stdout"
                    diagnostic = ""
                    if stderr.is_file():
                        with stderr.open("rb") as log:
                            log.seek(max(0, stderr.stat().st_size - 2048))
                            diagnostic = log.read().decode(errors="replace").strip()
                    raise ValueError(f"invocation {index} returned {rc}: {diagnostic}")
                # Check the committed exit snapshot before counting a run as reusable.
                entry["blocks"] = sum(1 for _ in intervals(raw, channels))
                entry["raw_bytes"] = raw.stat().st_size
                # Persist counts before publishing their checkpoint across a power loss.
                with raw.open("rb") as trace:
                    os.fsync(trace.fileno())
                write_json(attempt / "receipt.json", receipt, durable=True)
                if not force and not previous.get("complete"):
                    write_json(pointer, receipt, durable=True)
            for check in checks:
                relocated = _slot_command(check, prepared, cwd)
                rc = _run(relocated, [], timeout, env, attempt)
                if rc:
                    receipt["output_check"] = "failed"
                    raise ValueError(
                        f"SPEC output comparison failed ({rc}): {check.argv}"
                    )
            receipt["output_check"] = "passed" if checks else "skipped"
            receipt["complete"] = True
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        receipt["reason"] = str(exc)
    finally:
        receipt["finished"] = utc_now()
        write_json(attempt / "receipt.json", receipt, durable=True)
    write_json(base / group / "current.json", receipt, durable=True)


def _publish(base, plan, groups):
    receipts = _receipts(base, groups)
    # Publish one generation atomically via coverage.json. A failed retry must
    # never expose CSVs from a previous generation as the current measurement.
    generation = Path("exports") / uuid4().hex
    freq = plan["frequency_ghz"] + "GHz"
    folder = generation / plan["machine"] / "spec_2017" / ("spec_2017_" + freq.lower())
    results = []
    for index in range(len(plan["commands"])):
        row = {"invocation": index, "collected": False, "decodable": False}
        results.append(row)
        traces = []
        for receipt in receipts:
            entries = receipt["invocations"]
            if (
                len(entries) <= index
                or not _intact(base, entries[index])
                or receipt["output_check"] not in {"skipped", "passed"}
            ):
                row["reason"] = (
                    receipt.get("reason", "incomplete group") + f" ({receipt['group']})"
                )
                break
            traces.append((base / entries[index]["raw"], receipt["channels"]))
        else:
            path = (
                folder
                / f"aligned_spec_{plan['benchmark']}_{freq}_cpu{plan['core_group_cpu']}_phase{index}.csv"
            )
            row.update(export_curve(traces, base / path), collected=True, csv=str(path))
    report = {
        "plan": "../plan.json",
        "repeat": int(base.name.split("-")[-1]),
        "groups": receipts,
        "planned": len(results),
        "collected": sum(r["collected"] for r in results),
        "decodable": sum(r["decodable"] for r in results),
        "scan_root": str(generation),
        "invocations": results,
    }
    write_json(base / "coverage.json", report)
    return report


def collect_instructions(
    opts: CollectOptions, *, frequency=None, force=False, check_only=False
):
    bundle = load_bundle(opts.machine, opts.profile, opts.config, opts.root)
    profile = bundle.profile
    if profile.workload.parallel != "single":
        raise ValueError("instruction collection requires one SPEC copy and one thread")
    if opts.with_system:
        raise ValueError("--with-system belongs to collect-stat")
    repeats = profile.run.repeats if opts.repeats is None else opts.repeats
    if repeats < 1:
        raise ValueError("--repeat must be positive")
    pool = opts.affinity or profile.run.affinity
    if not pool:
        raise ValueError("an instruction collection needs a CPU")
    _check_smt(pool)
    core = bundle.machine.group_for_cpu(pool[0])
    if core is None or not set(pool) <= set(core.cpus):
        raise ValueError("choose CPUs from one configured core group")
    config_file = opts.root / "machines" / opts.machine / "instruction.toml"
    cfg = tomllib.loads(config_file.read_text()).get(core.name)
    if cfg is None:
        raise ValueError(f"{config_file}: missing core group {core.name}")
    freq = frequency or cfg.get("frequency_ghz")
    if (
        not isinstance(freq, str)
        or not re.fullmatch(r"[0-9]+\.[0-9]+", freq)
        or float(freq) <= 0
    ):
        raise ValueError("provide a positive decimal --frequency-ghz label, e.g. 4.2")
    groups = cfg["groups"]
    names = opts.groups if opts.groups is not None else list(groups)
    if (
        not names
        or len(names) != len(set(names))
        or any(name not in groups for name in names)
    ):
        raise ValueError(f"instruction event groups available: {list(groups)}")
    channels = [c for cols in groups.values() for c in cols]
    if (
        any(not re.fullmatch(r"[\w-]+", g) for g in groups)
        or any(not cols for cols in groups.values())
        or set(channels) - set(CHANNELS)
        or len(channels) != len(set(channels))
    ):
        raise ValueError(f"invalid or duplicate instruction event channels: {groups}")
    prepared = spec.find_run_dir(
        opts.machine,
        opts.config,
        opts.bench,
        profile.run.size,
        profile.run.tune,
        repository=opts.root,
    )
    commands = _check_commands(
        bundle, opts.bench, spec.invoke(prepared, opts.machine, repository=opts.root)
    )
    checks = (
        []
        if opts.skip_correctness
        else spec.invoke(prepared, opts.machine, "compare.cmd", repository=opts.root)
    )
    if any(c.cwd != prepared for c in [*commands, *checks]):
        raise ValueError("single-copy commands must share the prepared SPEC directory")
    binaries = {(c.cwd / c.argv[0]).resolve() for c in commands}
    cpus = pool[: len(groups)]
    plan = {
        "schema_version": 1,
        "alignment": "perfcount_x86_sample_index",
        "suite": "spec_2017",
        "scope": "invocation",
        "machine": opts.machine,
        "fingerprint": bundle.machine.fingerprint,
        "core_group": core.name,
        "core_group_cpu": min(core.cpus),
        "cpu_pool": cpus,
        "concurrent_groups": len(cpus),
        "pmu": core.pmu,
        "frequency_ghz": freq,
        "frequency_source": "experiment label",
        "cpufreq_policy": {str(cpu): _policy(cpu) for cpu in cpus},
        "benchmark": opts.bench,
        "size": profile.run.size,
        "tune": profile.run.tune,
        "profile": opts.profile,
        "workload": profile.workload.model_dump(),
        "config": opts.config,
        "config_sha256": sha256_file(
            spec_config_path(opts.machine, opts.config, opts.root)
        ),
        "binary_sha256": {str(b): sha256_file(b) for b in sorted(binaries)},
        "sample_period_instructions": PERIOD,
        "exclude_kernel": True,
        "groups": groups,
        "event_mapping": {c: c.replace("_", "-") for c in ["instructions", *channels]},
        "sampler_sha256": sha256_file(SOURCE),
        "commands": [_command(c) for c in commands],
        "output_checks": [_command(c) for c in checks],
    }
    root = (
        opts.root
        / "data/instruction"
        / opts.machine
        / core.name
        / (freq + "GHz")
        / opts.config
        / opts.bench
        / profile.run.size
        / sha256_json(plan)[:20]
    ).resolve()
    if opts.dry_run:
        print(json.dumps({**plan, "requested_groups": names}, indent=2))
        print(f"destination: {root}")
        return 0
    if check_only:
        return int(
            not all(
                all(_complete(root / f"repeat-{r}", g, len(commands)) for g in names)
                and _published(root / f"repeat-{r}", groups)
                for r in range(1, repeats + 1)
            )
        )
    if bundle.machine.hostname.casefold() != os.uname().nodename.casefold():
        raise ValueError(
            f"{opts.machine} is configured for hostname {bundle.machine.hostname}"
        )
    pmu = (
        0
        if core.pmu in {"", "cpu"}
        else int(
            (Path("/sys/bus/event_source/devices") / core.pmu / "type").read_text()
        )
    )
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".lock").open("a") as lock, tempfile.TemporaryDirectory() as tmp:
        fcntl.flock(lock, fcntl.LOCK_EX)
        write_json(root / "plan.json", plan)
        ensure_static(bundle.machine, opts.machine, opts.root)
        shutil.copyfile(static_path(opts.root, opts.machine), root / "static.toml")
        shutil.copyfile(config_file.parent / "machine.toml", root / "machine.toml")
        sampler = Path(tmp) / "instruction-sampler"
        subprocess.run(
            ["cc", "-O2", "-std=c11", str(SOURCE), "-o", sampler], check=True
        )
        success = True
        for r in range(1, repeats + 1):
            base = root / f"repeat-{r}"
            pending = []
            for name in names:
                (base / name).mkdir(parents=True, exist_ok=True)
                if force or not _complete(base, name, len(commands)):
                    pending.append(name)

            # One serial queue per core avoids overlapping two group passes.
            def worker(base, cpu, queue):
                for name in queue:
                    _measure(
                        base,
                        name,
                        groups[name],
                        cpu,
                        pmu,
                        sampler,
                        prepared,
                        commands,
                        checks,
                        profile,
                        force,
                    )

            with ThreadPoolExecutor(max_workers=len(cpus)) as executor:
                jobs = [
                    executor.submit(
                        worker,
                        base,
                        cpu,
                        [g for g in list(groups)[i :: len(cpus)] if g in pending],
                    )
                    for i, cpu in enumerate(cpus)
                ]
                for job in jobs:
                    job.result()
            if pending or not _published(base, groups):
                report = _publish(base, plan, groups)
            else:
                report = read_json(base / "coverage.json")
            print(
                f"{base}/coverage.json: {report['collected']}/{report['planned']} collected, "
                f"{report['decodable']} decodable"
            )
            success &= all(
                entry["complete"]
                for entry in report["groups"]
                if entry["group"] in names
            )
            if not success and not opts.keep_going:
                break
    return 0 if success else 1
