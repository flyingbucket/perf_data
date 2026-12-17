"""Collection orchestration: build run directories from SPEC commands."""

from __future__ import annotations

import json
import os
import queue
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import datetime, UTC
from pathlib import Path

from .config import (
    ConfigBundle,
    Profile,
    WorkloadSection,
    benchmark_kind,
    load_bundle,
    machine_dir,
    repo_root,
    spec_config_path,
    spec_label,
)
from .meta import (
    SCHEMA_VERSION,
    env_subset,
    experiment_key,
    machine_context,
    run_hashes,
    software_state,
    spec_context,
)
from .spec import SpecCommand, find_run_dir, invoke, run_size, spec_root
from .static import ensure_static
from .stat import event_leaf, parse_perf_stat, summarize, write_stat_csv
from .system import SystemSampler
from .util import monotonic_raw_ns, sanitize_name, utc_now, write_json
from .validate import validate_run


class CollectError(RuntimeError):
    """Raised when a collection cannot start or must stop."""


@dataclass
class CollectOptions:
    machine: str
    profile: str
    config: str
    bench: str
    repeats: int | None = None
    groups: list[str] | None = None
    dry_run: bool = False
    keep_going: bool = False
    skip_correctness: bool = False
    with_system: bool = False
    affinity: list[int] | None = None
    root: Path = field(default_factory=repo_root)


@dataclass
class CopyOutcome:
    argv: list[str]
    cwd: Path
    returncode: int
    stdout_path: Path
    stderr_path: Path


@dataclass
class CommandOutcome:
    returncode: int
    timed_out: bool
    stdout_path: Path
    stderr_path: Path
    allowed_cpus: list[int]
    copies: list[CopyOutcome] = field(default_factory=list)


@dataclass
class CollectionSummary:
    run_dir: Path
    run_id: str
    status: str
    flags: list[str]
    duration_s: float


def collect(options: CollectOptions) -> list[CollectionSummary]:
    bundle = load_bundle(options.machine, options.profile, options.config, options.root)
    if options.affinity is not None:
        bundle = _override_affinity(bundle, options.affinity)
    profile = bundle.profile
    groups = _select_groups(bundle, options.groups)
    _check_affinity(bundle, groups)

    prepared = find_run_dir(
        options.machine,
        options.config,
        options.bench,
        profile.run.size,
        profile.run.tune,
    )
    commands = _check_commands(bundle, options.bench, invoke(prepared, options.machine))
    return _run_collection(options, bundle, groups, commands, None, allow_correctness=True)


def collect_commands(
    options: CollectOptions, commands: list[SpecCommand]
) -> list[CollectionSummary]:
    """Collect with caller-supplied commands (microbenchmarks).

    Same event groups, profile schema, validation, slot scheduling, repeats,
    meta and indexing as collect(); only the specinvoke command source is
    replaced. SPEC correctness pre-run is skipped (no reference outputs).
    """
    bundle = load_bundle(options.machine, options.profile, options.config, options.root)
    if options.affinity is not None:
        bundle = _override_affinity(bundle, options.affinity)
    groups = _select_groups(bundle, options.groups)
    _check_affinity(bundle, groups)
    commands = _check_commands(bundle, options.bench, commands)
    return _run_collection(options, bundle, groups, commands, None, allow_correctness=False)


def _run_collection(
    options: CollectOptions,
    bundle: ConfigBundle,
    groups: list[str],
    commands: list[SpecCommand],
    correctness: dict | None,
    allow_correctness: bool = False,
) -> list[CollectionSummary]:
    batch_id = _batch_id()

    plan = _plan(options, bundle, groups, commands, batch_id)

    if options.dry_run:
        _print_plan(plan)
        return []

    try:
        static_file = ensure_static(bundle.machine, options.machine, options.root)
    except OSError as exc:
        print(f"warning: could not write static snapshot: {exc}", file=sys.stderr)
    else:
        if static_file is not None:
            print(f"static    {static_file}")

    if allow_correctness and not options.skip_correctness:
        correctness = _correctness_check(options, bundle, commands)

    summaries: list[CollectionSummary] = []
    repeats = options.repeats or bundle.profile.run.repeats
    if options.affinity is not None:
        return _collect_parallel(
            options, bundle, groups, commands, batch_id, correctness, repeats
        )
    stop = False
    for repeat in range(1, repeats + 1):
        for group in groups:
            if stop:
                break
            summary = _collect_one(
                options,
                bundle,
                group,
                commands,
                batch_id,
                repeat,
                correctness,
            )
            summaries.append(summary)
            if summary.status == "invalid" and not options.keep_going:
                stop = True
        if stop:
            break
    return summaries


def _override_affinity(bundle: ConfigBundle, pool: list[int]) -> ConfigBundle:
    """Replace the profile affinity with a CLI-provided pool of usable CPUs."""

    profile = bundle.profile
    units = (
        profile.workload.copies
        if profile.workload.kind == "rate"
        else profile.workload.threads
    )
    if units > len(pool):
        raise CollectError(
            f"{profile.workload.kind} workload needs {units} CPUs, "
            f"got affinity={len(pool)}"
        )
    if len(pool) > units:
        _check_smt(pool)
    return bundle.model_copy(
        update={
            "profile": profile.model_copy(
                update={"run": profile.run.model_copy(update={"affinity": pool})}
            )
        }
    )


def _check_smt(pool: list[int], sys_root: Path = Path("/sys")) -> None:
    """Reject pools that place concurrent runs on SMT siblings of one core."""

    pool_set = set(pool)
    for cpu in pool:
        path = (
            sys_root
            / "devices"
            / "system"
            / "cpu"
            / f"cpu{cpu}"
            / "topology"
            / "thread_siblings_list"
        )
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        shared = sorted(pool_set & set(_parse_cpu_list(text)))
        if len(shared) > 1:
            raise CollectError(
                f"affinity CPUs {shared} are SMT siblings of one physical core; "
                "parallel runs must use distinct physical cores"
            )


def parse_affinity(text: str) -> list[int]:
    """Parse a CLI CPU pool such as ``0,2,4-6`` into a list of CPU ids."""

    cpus = _parse_cpu_list(text)
    if not cpus:
        raise ValueError(f"affinity list is empty: {text!r}")
    if len(set(cpus)) != len(cpus):
        raise ValueError(f"affinity list contains duplicate CPUs: {text!r}")
    return cpus


def _clone_run_dir(source: Path, slot: int) -> Path:
    """Copy a SPEC run dir so concurrent slots never share output files.

    The clone sits beside the original, so relative ``../run_.../exe`` paths in
    the SPEC plan still resolve. ``cp --reflink=auto`` shares extents on CoW
    filesystems and falls back to a plain copy elsewhere.
    """

    target = source.with_name(f"{source.name}.slot{slot}")
    if target.exists():
        shutil.rmtree(target)
    completed = subprocess.run(
        ["cp", "-a", "--reflink=auto", str(source), str(target)],
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        shutil.rmtree(target, ignore_errors=True)
        raise CollectError(
            f"cannot clone run directory {source} -> {target}: "
            f"{completed.stderr.strip()}"
        )
    return target


def _relocate(path: Path | None, source: Path, target: Path) -> Path | None:
    """Move a path into the clone when it lives under the original run dir."""

    if path is None:
        return None
    try:
        relative = path.relative_to(source)
    except ValueError:
        return path
    return target / relative


def _slot_command(command: SpecCommand, source: Path, target: Path) -> SpecCommand:
    argv = [
        str(_relocate(Path(token), source, target)) if token.startswith("/") else token
        for token in command.argv
    ]
    return replace(
        command,
        argv=argv,
        cwd=target,
        stdin=_relocate(command.stdin, source, target),
        stdout=_relocate(command.stdout, source, target),
        stderr=_relocate(command.stderr, source, target),
    )


def _prepare_slots(
    commands: list[SpecCommand], count: int
) -> tuple[list[list[SpecCommand]], list[Path]]:
    """Give every parallel slot its own run directory.

    Slot zero keeps the prepared directory. Without isolation, concurrent runs
    of one benchmark write the same logs and history files, which corrupts
    validation output and serialises their I/O.
    """

    per_slot = [commands]
    clones: list[Path] = []
    if count <= 1:
        return per_slot, clones
    for slot in range(1, count):
        mapping: dict[Path, Path] = {}
        relocated: list[SpecCommand] = []
        try:
            for command in commands:
                source = command.cwd
                target = mapping.get(source)
                if target is None:
                    target = _clone_run_dir(source, slot)
                    mapping[source] = target
                    clones.append(target)
                    print(f"slot {slot} run dir {target}")
                relocated.append(_slot_command(command, source, target))
        except BaseException:
            for clone in clones:
                shutil.rmtree(clone, ignore_errors=True)
            raise
        per_slot.append(relocated)
    return per_slot, clones


def _collect_parallel(
    options: CollectOptions,
    bundle: ConfigBundle,
    groups,
    commands: list[SpecCommand],
    batch_id: str,
    correctness: dict | None,
    repeats: int,
) -> list[CollectionSummary]:
    """Schedule runs across the affinity pool, one slot of CPUs per run.

    A run holds its CPUs until it finishes; queued runs wait for a free slot.
    """

    profile = bundle.profile
    units = (
        profile.workload.copies
        if profile.workload.kind == "rate"
        else profile.workload.threads
    )
    pool = profile.run.affinity
    slots = [pool[i : i + units] for i in range(0, len(pool) - units + 1, units)]
    if options.with_system and len(slots) > 1:
        print(
            "warning: --with-system samples system-wide state; "
            "concurrent runs contaminate those samples",
            file=sys.stderr,
        )
    runs = [(repeat, group) for repeat in range(1, repeats + 1) for group in groups]
    slot_commands, clones = _prepare_slots(commands, len(slots))
    free: queue.Queue = queue.Queue()
    for index, slot in enumerate(slots):
        free.put((index, slot))
    stop = threading.Event()
    errors: list[CollectError] = []
    errors_lock = threading.Lock()

    def run_one(repeat: int, group) -> CollectionSummary | None:
        if stop.is_set():
            return None
        index, cpus = free.get()
        if stop.is_set():
            free.put((index, cpus))
            return None
        try:
            run_id = _run_id(batch_id, profile, group.name, repeat)
            print(f"run {run_id} cpus={cpus}")
            run_bundle = bundle.model_copy(
                update={
                    "profile": profile.model_copy(
                        update={
                            "run": profile.run.model_copy(
                                update={"affinity": cpus}
                            )
                        }
                    )
                }
            )
            summary = _collect_one(
                options,
                run_bundle,
                group,
                slot_commands[index],
                batch_id,
                repeat,
                correctness,
            )
            if summary.status == "invalid" and not options.keep_going:
                stop.set()
            return summary
        except CollectError as exc:
            with errors_lock:
                errors.append(exc)
            stop.set()
            return None
        except BaseException:
            stop.set()
            raise
        finally:
            free.put((index, cpus))

    executor = ThreadPoolExecutor(max_workers=len(slots))
    try:
        futures = [executor.submit(run_one, repeat, group) for repeat, group in runs]
        summaries = [future.result() for future in futures]
    except BaseException:
        stop.set()
        executor.shutdown(wait=True, cancel_futures=True)
        raise
    finally:
        for clone in clones:
            shutil.rmtree(clone, ignore_errors=True)
    executor.shutdown(wait=True)
    if errors:
        raise errors[0]
    return [summary for summary in summaries if summary is not None]


def _group_commands(commands: list[SpecCommand]) -> list[list[SpecCommand]]:
    """Group commands by SPEC copy, keeping copy and command order."""

    groups: dict[int, list[SpecCommand]] = {}
    for command in commands:
        groups.setdefault(command.copy, []).append(command)
    return [groups[copy] for copy in sorted(groups)]


def _check_commands(
    bundle: ConfigBundle, bench: str, commands: list[SpecCommand]
) -> list[SpecCommand]:
    workload = bundle.profile.workload
    bench_kind = benchmark_kind(bench)
    if bench_kind is None:
        raise CollectError(f"benchmark {bench!r} has no _r or _s suffix")
    if workload.kind != bench_kind:
        raise CollectError(
            f"profile {bundle.profile.name!r} is {workload.kind}, "
            f"but benchmark {bench!r} is {bench_kind}"
        )
    expected = workload.copies if workload.kind == "rate" else 1
    copies = _group_commands(commands)
    if len(copies) != expected:
        raise CollectError(
            f"profile wants {expected} benchmark copy/copies, "
            f"specinvoke produced {len(copies)} copy/copies "
            f"({len(commands)} command(s))"
        )
    return commands


def _collect_one(
    options: CollectOptions,
    bundle: ConfigBundle,
    group,
    commands: list[SpecCommand],
    batch_id: str,
    repeat: int,
    correctness: dict | None,
) -> CollectionSummary:
    profile = bundle.profile
    run_id = _run_id(batch_id, profile, group.name, repeat)
    raw_root = (
        options.root
        / "data"
        / "raw"
        / options.machine
        / options.config
        / options.bench
        / profile.run.size
    )
    run_dir = raw_root / run_id
    if run_dir.exists():
        raise CollectError(f"run directory already exists: {run_dir}")
    run_dir.mkdir(parents=True)

    start_utc = utc_now()
    start_mono = monotonic_raw_ns()
    sampler = None
    if options.with_system:
        sampler = SystemSampler(
            interval_ms=profile.perf.interval_ms,
            cpus=profile.run.affinity,
            output=run_dir / "system.csv",
        )
        sampler.start()
    try:
        outcome = _execute(commands, run_dir, profile, group)
    finally:
        if sampler is not None:
            sampler.stop()
    end_mono = monotonic_raw_ns()
    end_utc = utc_now()

    stat_rows = []
    stat_perf = run_dir / "stat.perf.csv"
    if stat_perf.is_file():
        stat_rows = parse_perf_stat(stat_perf, start_mono)
        write_stat_csv(run_dir / "stat.csv", stat_rows)

    output_match, specdiff_path = _check_outputs(
        options, bundle, commands, run_dir, outcome, correctness
    )
    _copy_produced_outputs(bundle, commands, run_dir, outcome)

    summary = summarize(stat_rows)
    migrations = _event_total(stat_rows, "cpu-migrations")
    meta = _build_meta(
        options,
        bundle,
        group,
        commands,
        run_id,
        batch_id,
        repeat,
        start_utc,
        end_utc,
        start_mono,
        end_mono,
        outcome,
        output_match,
        specdiff_path,
        summary,
        migrations,
    )
    meta["perf"]["event_group_hash"] = meta["hashes"]["event_group_sha256"]
    result = validate_run(meta, profile, run_dir, group.events)
    meta["status"] = result.status
    meta["quality_flags"] = result.quality_flags
    meta["validation"].update(
        {
            "enabled_min_pct": summary["enabled_min_pct"],
            "cpu_migrations": migrations,
        }
    )
    write_json(run_dir / "meta.json", meta)

    duration = (end_mono - start_mono) / 1e9
    return CollectionSummary(
        run_dir=run_dir,
        run_id=run_id,
        status=result.status,
        flags=result.quality_flags,
        duration_s=duration,
    )


def _execute(
    commands: list[SpecCommand],
    run_dir: Path,
    profile: Profile,
    group,
) -> CommandOutcome:
    env = _workload_env(profile.workload)
    groups = _group_commands(commands)
    if len(groups) == 1 and len(groups[0]) == 1:
        return _execute_single(groups[0][0], run_dir, profile, group, env)
    return _execute_multi(groups, run_dir, profile, group, env)


def _execute_single(
    command: SpecCommand,
    run_dir: Path,
    profile: Profile,
    group,
    env: dict[str, str],
) -> CommandOutcome:
    perf_argv = _perf_argv(run_dir, profile, group, command.argv)
    stdout_path = run_dir / "bench.stdout"
    stderr_path = run_dir / "bench.stderr"
    returncode, timed_out, allowed = _run_process(
        perf_argv,
        cwd=command.cwd,
        stdout_path=stdout_path,
        stderr_path=stderr_path,
        stdin_command=command,
        timeout_s=profile.run.timeout_s,
        expected_cpus=profile.run.affinity,
        env=env,
    )
    copies = [
        CopyOutcome(
            argv=command.argv,
            cwd=command.cwd,
            returncode=returncode,
            stdout_path=stdout_path,
            stderr_path=stderr_path,
        )
    ]
    return CommandOutcome(
        returncode=returncode,
        timed_out=timed_out,
        stdout_path=stdout_path,
        stderr_path=stderr_path,
        allowed_cpus=allowed,
        copies=copies,
    )


def _execute_multi(
    groups: list[list[SpecCommand]],
    run_dir: Path,
    profile: Profile,
    group,
    env: dict[str, str],
) -> CommandOutcome:
    _jobs, copies = _write_jobs(groups, run_dir)
    jobs_path = run_dir / "commands.json"
    result_path = run_dir / "commands.result.json"
    launcher = [
        sys.executable,
        "-m",
        "perf_data.launch",
        str(jobs_path),
        str(result_path),
    ]
    perf_argv = _perf_argv(run_dir, profile, group, launcher)
    stdout_path = run_dir / "bench.stdout"
    stderr_path = run_dir / "bench.stderr"
    returncode, timed_out, allowed = _run_process(
        perf_argv,
        cwd=groups[0][0].cwd,
        stdout_path=stdout_path,
        stderr_path=stderr_path,
        stdin_command=None,
        timeout_s=profile.run.timeout_s,
        expected_cpus=profile.run.affinity,
        env=env,
    )
    results = _read_results(result_path)
    for index, copy in enumerate(copies):
        copy.returncode = results.get(index, returncode)
    return CommandOutcome(
        returncode=returncode,
        timed_out=timed_out,
        stdout_path=stdout_path,
        stderr_path=stderr_path,
        allowed_cpus=allowed,
        copies=copies,
    )


def _perf_argv(
    run_dir: Path,
    profile: Profile,
    group,
    target: list[str],
) -> list[str]:
    return [
        "taskset",
        "-c",
        ",".join(str(cpu) for cpu in profile.run.affinity),
        "perf",
        "stat",
        "-I",
        str(profile.perf.interval_ms),
        "-x,",
        "-o",
        str(run_dir / "stat.perf.csv"),
        "-e",
        ",".join(group.events),
        "--",
        *target,
    ]


def _run_process(
    argv: list[str],
    *,
    cwd: Path,
    stdout_path: Path,
    stderr_path: Path,
    stdin_command: SpecCommand | None,
    timeout_s: int,
    expected_cpus: list[int],
    env: dict[str, str],
) -> tuple[int, bool, list[int]]:
    timed_out = False
    allowed: list[int] = []
    with (
        stdout_path.open("wb") as stdout_handle,
        stderr_path.open("wb") as stderr_handle,
    ):
        stdin_handle = (
            _open_stdin(stdin_command) if stdin_command else subprocess.DEVNULL
        )
        try:
            process = subprocess.Popen(
                argv,
                cwd=cwd,
                stdin=stdin_handle,
                stdout=stdout_handle,
                stderr=stderr_handle,
                env=env,
                start_new_session=True,
            )
        except OSError as exc:
            raise CollectError(f"cannot start perf: {exc}") from exc
        finally:
            _close_stdin(stdin_handle)
        allowed = _read_allowed_cpus(process.pid, expected_cpus)
        try:
            returncode = process.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            timed_out = True
            _terminate(process)
            returncode = (
                process.returncode
                if process.returncode is not None
                else -signal.SIGKILL
            )
    return returncode, timed_out, allowed


def _workload_env(workload: WorkloadSection) -> dict[str, str]:
    env = os.environ.copy()
    if workload.kind == "speed":
        env["OMP_NUM_THREADS"] = str(workload.threads)
        env["OMP_THREAD_LIMIT"] = str(workload.threads)
    else:
        env["OMP_NUM_THREADS"] = "1"
        env["OMP_THREAD_LIMIT"] = "1"
    return env


def _write_jobs(
    groups: list[list[SpecCommand]], run_dir: Path
) -> tuple[list[dict], list[CopyOutcome]]:
    jobs: list[dict] = []
    copies: list[CopyOutcome] = []
    for index, group in enumerate(groups):
        stdout_path = run_dir / f"copy-{index:02d}.stdout"
        stderr_path = run_dir / f"copy-{index:02d}.stderr"
        first = group[0]
        jobs.append(
            {
                "cwd": str(first.cwd),
                "stdout": str(stdout_path),
                "stderr": str(stderr_path),
                "commands": [
                    {
                        "argv": command.argv,
                        "cwd": str(command.cwd),
                        "stdin": str(command.stdin) if command.stdin else None,
                        "stderr_to_stdout": command.stderr_to_stdout,
                    }
                    for command in group
                ],
            }
        )
        copies.append(
            CopyOutcome(
                argv=first.argv,
                cwd=first.cwd,
                returncode=0,
                stdout_path=stdout_path,
                stderr_path=stderr_path,
            )
        )
    write_json(run_dir / "commands.json", jobs)
    return jobs, copies


def _read_results(path: Path) -> dict[int, int]:
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    results: dict[int, int] = {}
    for item in payload:
        try:
            results[int(item["index"])] = int(item["returncode"])
        except (KeyError, TypeError, ValueError):
            continue
    return results


def _open_stdin(command: SpecCommand):
    if command.stdin and command.stdin.is_file():
        return command.stdin.open("rb")
    return subprocess.DEVNULL


def _close_stdin(handle) -> None:
    if hasattr(handle, "close"):
        handle.close()


def _terminate(process: subprocess.Popen) -> None:
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        process.wait(timeout=10)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        return
    process.wait(timeout=10)


def _read_allowed_cpus(pid: int, expected: list[int]) -> list[int]:
    """Read the child affinity mask, retrying until taskset has exec'd."""

    deadline = time.monotonic() + 0.5
    last: list[int] = []
    while True:
        try:
            status = Path(f"/proc/{pid}/status").read_text(
                encoding="utf-8", errors="replace"
            )
        except OSError:
            return last
        for line in status.splitlines():
            if line.startswith("Cpus_allowed_list:"):
                last = _parse_cpu_list(line.split(":", 1)[1].strip())
                if set(last) == set(expected):
                    return last
        if time.monotonic() >= deadline:
            return last
        time.sleep(0.005)


def _parse_cpu_list(text: str) -> list[int]:
    cpus: list[int] = []
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            start, end = part.split("-", 1)
            lo, hi = int(start), int(end)
            if lo > hi:
                raise ValueError(f"reversed CPU range: {part!r}")
            cpus.extend(range(lo, hi + 1))
        else:
            cpus.append(int(part))
    return cpus


def _correctness_check(
    options: CollectOptions,
    bundle: ConfigBundle,
    commands: list[SpecCommand],
) -> dict:
    """Run once without perf and compare against SPEC reference outputs."""

    profile = bundle.profile
    groups = _group_commands(commands)
    with tempfile.TemporaryDirectory(prefix="perf-data-check-") as directory:
        base = Path(directory)
        if len(groups) == 1 and len(groups[0]) == 1:
            command = groups[0][0]
            copy = CopyOutcome(
                argv=command.argv,
                cwd=command.cwd,
                returncode=0,
                stdout_path=base / "bench.stdout",
                stderr_path=base / "bench.stderr",
            )
            returncode, timed_out, _ = _run_process(
                command.argv,
                cwd=command.cwd,
                stdout_path=copy.stdout_path,
                stderr_path=copy.stderr_path,
                stdin_command=command,
                timeout_s=profile.run.timeout_s,
                expected_cpus=profile.run.affinity,
                env=_workload_env(profile.workload),
            )
            copy.returncode = returncode
            copies = [copy]
        else:
            _, copies = _write_jobs(groups, base)
            jobs_path = base / "commands.json"
            result_path = base / "commands.result.json"
            returncode, timed_out, _ = _run_process(
                [
                    sys.executable,
                    "-m",
                    "perf_data.launch",
                    str(jobs_path),
                    str(result_path),
                ],
                cwd=groups[0][0].cwd,
                stdout_path=base / "launcher.stdout",
                stderr_path=base / "launcher.stderr",
                stdin_command=None,
                timeout_s=profile.run.timeout_s,
                expected_cpus=profile.run.affinity,
                env=_workload_env(profile.workload),
            )
            results = _read_results(result_path)
            for index, copy in enumerate(copies):
                copy.returncode = results.get(index, returncode)
        match, detail = _compare_outputs(bundle, options.bench, profile, copies)
    record = {
        "timestamp_utc": utc_now(),
        "argv": commands[0].argv,
        "cwd": str(commands[0].cwd),
        "copies": len(copies),
        "returncode": returncode,
        "timed_out": timed_out,
        "output_match": match,
        "detail": detail,
    }
    prepared_dir = (
        options.root
        / "data"
        / "prepared"
        / options.machine
        / options.config
        / options.bench
        / profile.run.size
    )
    write_json(prepared_dir / "correctness.json", record)
    if timed_out or returncode != 0 or not match:
        raise CollectError(
            f"correctness check failed for {options.bench}: rc={returncode} "
            f"timed_out={timed_out} output_match={match}\n{detail}"
        )
    return record


def _check_outputs(
    options: CollectOptions,
    bundle: ConfigBundle,
    commands: list[SpecCommand],
    run_dir: Path,
    outcome: CommandOutcome,
    correctness: dict | None,
) -> tuple[bool, Path | None]:
    profile = bundle.profile
    if not profile.validation.outputs:
        return outcome.returncode == 0 and not outcome.timed_out, None
    if correctness is not None and not correctness["output_match"]:
        return False, None
    match, detail = _compare_outputs(bundle, options.bench, profile, outcome.copies)
    specdiff_path = run_dir / "specdiff.txt"
    specdiff_path.write_text(detail or "", encoding="utf-8")
    return match, specdiff_path


def _compare_outputs(
    bundle: ConfigBundle,
    bench: str,
    profile: Profile,
    copies: list[CopyOutcome],
) -> tuple[bool, str]:
    root = spec_root(bundle.machine)
    specdiff = root / "bin" / "specdiff"
    details: list[str] = []
    all_match = True
    for index, copy in enumerate(copies):
        for mapping in profile.validation.outputs:
            expected = _reference_path(bundle, bench, profile, mapping.expected)
            actual = _resolve_actual(copy, mapping.actual)
            prefix = f"copy {index}: " if len(copies) > 1 else ""
            if expected is None or not expected.is_file():
                all_match = False
                details.append(f"{prefix}missing reference: {mapping.expected}")
                continue
            if actual is None or not actual.is_file():
                all_match = False
                details.append(f"{prefix}missing output: {mapping.actual}")
                continue
            if specdiff.is_file():
                completed = subprocess.run(
                    [str(specdiff), str(expected), str(actual)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                match = completed.returncode == 0
                details.append(
                    f"{prefix}{mapping.expected} vs {mapping.actual}: "
                    f"rc={completed.returncode} "
                    f"{completed.stdout.strip()}{completed.stderr.strip()}"
                )
            else:
                match = expected.read_bytes() == actual.read_bytes()
                details.append(
                    f"{prefix}{mapping.expected} vs {mapping.actual}: exact={match}"
                )
            all_match = all_match and match
    return all_match, "\n".join(details)


def _resolve_actual(copy: CopyOutcome, actual: str) -> Path | None:
    """Resolve a benchmark output for one copy.

    ``bench.stdout`` means the captured stdout of that copy. Other names first
    look beside the captured output, then in the copy working directory.
    """

    if actual == "bench.stdout":
        return copy.stdout_path
    if copy.stdout_path.parent.joinpath(actual).is_file():
        return copy.stdout_path.parent / actual
    candidate = copy.cwd / actual
    return candidate if candidate.is_file() else None


def _reference_path(
    bundle: ConfigBundle,
    bench: str,
    profile: Profile,
    expected: str,
) -> Path:
    """SPEC reference outputs live under benchspec/CPU/<bench>/data/<size>/output."""

    return (
        spec_root(bundle.machine)
        / "benchspec"
        / "CPU"
        / bench
        / "data"
        / run_size(profile.run.size, bench)
        / "output"
        / expected
    )


def _copy_produced_outputs(
    bundle: ConfigBundle,
    commands: list[SpecCommand],
    run_dir: Path,
    outcome: CommandOutcome,
) -> None:
    for index, copy in enumerate(outcome.copies):
        target_dir = (
            run_dir if len(outcome.copies) == 1 else run_dir / f"copy-{index:02d}"
        )
        for mapping in bundle.profile.validation.outputs:
            if mapping.actual == "bench.stdout":
                continue
            source = copy.cwd / mapping.actual
            if source.is_file():
                target_dir.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target_dir / mapping.actual)


def _build_meta(
    options: CollectOptions,
    bundle: ConfigBundle,
    group,
    commands: list[SpecCommand],
    run_id: str,
    batch_id: str,
    repeat: int,
    start_utc: str,
    end_utc: str,
    start_mono: int,
    end_mono: int,
    outcome: CommandOutcome,
    output_match: bool,
    specdiff_path: Path | None,
    summary: dict,
    migrations: float | None,
) -> dict:
    profile = bundle.profile
    machine = bundle.machine
    first = commands[0]
    profile_path = (
        machine_dir(options.machine, options.root) / "profiles" / f"{profile.name}.toml"
    )
    return {
        "schema_version": SCHEMA_VERSION,
        "run_id": run_id,
        "experiment_key": experiment_key(
            options.machine,
            options.config,
            options.bench,
            profile.run.size,
            profile.name,
            batch_id,
            repeat,
        ),
        "status": "invalid",
        "quality_flags": [],
        "machine": {**machine_context(machine), "name": options.machine},
        "software": software_state(),
        "spec": {
            **spec_context(
                options.machine,
                options.config,
                options.bench,
                profile.run.size,
                profile.run.tune,
                machine,
            ),
            "label": spec_label(
                spec_config_path(options.machine, options.config, options.root)
            ),
        },
        "workload": {
            **profile.workload.model_dump(),
            "class": profile.workload.class_name,
        },
        "run": {
            "affinity": profile.run.affinity,
            "timeout_s": profile.run.timeout_s,
            "repeat": repeat,
            "profile": profile.name,
            "batch_id": batch_id,
            "system_sample": options.with_system,
        },
        "perf": {
            "event_group": group.name,
            "event_group_hash": None,
            "events": group.events,
            "interval_ms": profile.perf.interval_ms,
            "enabled_min_pct": summary["enabled_min_pct"],
        },
        "timing": {
            "start_utc": start_utc,
            "end_utc": end_utc,
            "duration_s": round((end_mono - start_mono) / 1e9, 6),
            "start_mono_ns": start_mono,
            "end_mono_ns": end_mono,
        },
        "validation": {
            "exit_code": outcome.returncode,
            "timed_out": outcome.timed_out,
            "output_match": output_match,
            "specdiff_path": str(specdiff_path) if specdiff_path else None,
            "actual_cpus": outcome.allowed_cpus,
            "cpu_migrations": migrations,
            "enabled_min_pct": summary["enabled_min_pct"],
        },
        "hashes": run_hashes(
            first.argv,
            first.cwd,
            options.machine,
            options.config,
            profile,
            group,
            profile_path,
            machine,
        ),
        "command": {
            "argv": first.raw,
            "cwd": str(first.cwd),
            "commands": [
                {
                    "argv": command.argv,
                    "cwd": str(command.cwd),
                    "stdin": str(command.stdin) if command.stdin else None,
                    "stdout": str(command.stdout) if command.stdout else None,
                    "stderr": str(command.stderr) if command.stderr else None,
                }
                for command in commands
            ],
            "env_subset": env_subset(),
        },
        "notes": "",
    }


def _event_total(rows, base: str) -> float | None:
    total = None
    for row in rows:
        if event_leaf(row.event) == base and row.value is not None:
            total = (total or 0) + row.value
    return total


def _batch_id() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")


def _run_id(batch_id: str, profile: Profile, group: str, repeat: int) -> str:
    return (
        f"{batch_id}_{sanitize_name(profile.name)}_{sanitize_name(group)}_r{repeat:02d}"
    )


def _select_groups(bundle: ConfigBundle, requested: list[str] | None):
    if not requested:
        return list(bundle.events.values())
    groups = []
    for name in requested:
        if name not in bundle.events:
            raise CollectError(
                f"group {name!r} is not in profile {bundle.profile.name!r}; "
                f"available: {', '.join(bundle.events)}"
            )
        groups.append(bundle.events[name])
    return groups


def _check_affinity(bundle: ConfigBundle, groups) -> None:
    machine = bundle.machine
    profile = bundle.profile
    known = set(machine.all_cpus())
    unknown = [cpu for cpu in profile.run.affinity if cpu not in known]
    if unknown:
        raise CollectError(f"affinity CPUs {unknown} are not listed in machine.toml")

    for group in groups:
        if group.pmu in ("", "software", "all"):
            continue
        mismatched = [
            cpu
            for cpu in profile.run.affinity
            if machine.pmu_for_cpu(cpu) not in (None, group.pmu)
        ]
        if mismatched:
            raise CollectError(
                f"event group {group.name!r} targets PMU {group.pmu!r}, "
                f"but CPUs {mismatched} use a different PMU; use a homogeneous "
                "affinity or a different event group"
            )


def _plan(
    options: CollectOptions,
    bundle: ConfigBundle,
    groups,
    commands: list[SpecCommand],
    batch_id: str,
) -> list[str]:
    workload = bundle.profile.workload
    lines = [
        f"machine   {options.machine}",
        f"config    {options.config}",
        f"benchmark {options.bench} size={bundle.profile.run.size}",
        (
            f"workload  {workload.class_name} copies={workload.copies} "
            f"threads={workload.threads}"
        ),
        f"profile   {bundle.profile.name} affinity={bundle.profile.run.affinity}",
        f"commands  {len(commands)} in {len(_group_commands(commands))} copy/copies",
        f"cwd       {commands[0].cwd}",
    ]
    if options.affinity is not None:
        units = workload.copies if workload.kind == "rate" else workload.threads
        pool = bundle.profile.run.affinity
        lines.append(f"pool      {pool} slots={len(pool) // units}")
    lines.append("runs:")
    for repeat in range(1, (options.repeats or bundle.profile.run.repeats) + 1):
        for group in groups:
            lines.append(
                f"  {_run_id(batch_id, bundle.profile, group.name, repeat)} "
                f"events={','.join(group.events)}"
            )
    return lines


def _print_plan(lines: list[str]) -> None:
    for line in lines:
        print(line)


def validate_existing(run_id: str, root: Path | None = None) -> CollectionSummary:
    """Re-run validation for an existing run and update its metadata."""

    from .config import load_profile
    from .util import read_json

    root = root or repo_root()
    matches = list((root / "data" / "raw").glob(f"**/{run_id}/meta.json"))
    if not matches:
        raise CollectError(f"run not found under data/raw: {run_id}")
    if len(matches) > 1:
        raise CollectError(f"run id is ambiguous: {run_id}")
    meta_path = matches[0]
    meta = read_json(meta_path)
    machine_name = meta["machine"]["name"]
    profile = load_profile(machine_name, meta["run"]["profile"], root)
    events = meta["perf"]["events"]
    result = validate_run(meta, profile, meta_path.parent, events)
    meta["status"] = result.status
    meta["quality_flags"] = result.quality_flags
    write_json(meta_path, meta)
    return CollectionSummary(
        run_dir=meta_path.parent,
        run_id=run_id,
        status=result.status,
        flags=result.quality_flags,
        duration_s=float(meta.get("timing", {}).get("duration_s") or 0.0),
    )
