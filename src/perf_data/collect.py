"""Collection orchestration: build run directories from SPEC commands."""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .config import (
    ConfigBundle,
    Profile,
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
from .spec import SpecCommand, find_run_dir, invoke, spec_root
from .stat import parse_perf_stat, summarize, write_stat_csv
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
    root: Path = field(default_factory=repo_root)


@dataclass
class CommandOutcome:
    returncode: int
    timed_out: bool
    stdout_path: Path
    stderr_path: Path
    allowed_cpus: list[int]


@dataclass
class CollectionSummary:
    run_dir: Path
    run_id: str
    status: str
    flags: list[str]
    duration_s: float


def collect(options: CollectOptions) -> list[CollectionSummary]:
    bundle = load_bundle(options.machine, options.profile, options.config, options.root)
    profile = bundle.profile
    groups = _select_groups(bundle, options.groups)
    _check_affinity(bundle, groups)

    prepared = find_run_dir(
        options.machine,
        options.config,
        options.bench,
        profile.run.size,
    )
    commands = invoke(prepared, options.machine)
    if len(commands) != 1:
        raise CollectError(
            f"collect supports one benchmark command per run, got {len(commands)}; "
            "multi-copy collection is not implemented yet"
        )
    command = commands[0]
    batch_id = _batch_id()

    plan = _plan(options, bundle, groups, command, batch_id)

    if options.dry_run:
        _print_plan(plan)
        return []

    correctness = None
    if not options.skip_correctness:
        correctness = _correctness_check(options, bundle, command)

    summaries: list[CollectionSummary] = []
    stop = False
    for repeat in range(1, (options.repeats or profile.run.repeats) + 1):
        for group in groups:
            if stop:
                break
            summary = _collect_one(
                options,
                bundle,
                group,
                command,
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


def _collect_one(
    options: CollectOptions,
    bundle: ConfigBundle,
    group,
    command: SpecCommand,
    batch_id: str,
    repeat: int,
    correctness: dict | None,
) -> CollectionSummary:
    machine = bundle.machine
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
    sampler = SystemSampler(
        interval_ms=profile.perf.interval_ms,
        cpus=profile.run.affinity,
        output=run_dir / "system.csv",
    )
    sampler.start()
    try:
        outcome = _execute(command, run_dir, profile, group)
    finally:
        sampler.stop()
    end_mono = monotonic_raw_ns()
    end_utc = utc_now()

    stat_rows = []
    stat_perf = run_dir / "stat.perf.csv"
    if stat_perf.is_file():
        stat_rows = parse_perf_stat(stat_perf, start_mono)
        write_stat_csv(run_dir / "stat.csv", run_id, stat_rows)

    output_match, specdiff_path = _check_outputs(
        options, bundle, command, run_dir, outcome, correctness
    )
    _copy_produced_outputs(bundle, command, run_dir)

    summary = summarize(stat_rows)
    migrations = _event_total(stat_rows, "cpu-migrations")
    meta = _build_meta(
        options,
        bundle,
        group,
        command,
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
    command: SpecCommand,
    run_dir: Path,
    profile: Profile,
    group,
) -> CommandOutcome:
    perf_argv = [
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
        *command.argv,
    ]
    stdout_path = run_dir / "bench.stdout"
    stderr_path = run_dir / "bench.stderr"
    timed_out = False
    allowed: list[int] = []
    with (
        stdout_path.open("wb") as stdout_handle,
        stderr_path.open("wb") as stderr_handle,
    ):
        stdin_handle = _open_stdin(command)
        try:
            process = subprocess.Popen(
                perf_argv,
                cwd=command.cwd,
                stdin=stdin_handle,
                stdout=stdout_handle,
                stderr=stderr_handle,
                start_new_session=True,
            )
        except OSError as exc:
            raise CollectError(f"cannot start perf: {exc}") from exc
        finally:
            _close_stdin(stdin_handle)
        allowed = _read_allowed_cpus(process.pid, profile.run.affinity)
        try:
            returncode = process.wait(timeout=profile.run.timeout_s)
        except subprocess.TimeoutExpired:
            timed_out = True
            _terminate(process)
            returncode = (
                process.returncode
                if process.returncode is not None
                else -signal.SIGKILL
            )
    return CommandOutcome(
        returncode=returncode,
        timed_out=timed_out,
        stdout_path=stdout_path,
        stderr_path=stderr_path,
        allowed_cpus=allowed,
    )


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
            cpus.extend(range(int(start), int(end) + 1))
        else:
            cpus.append(int(part))
    return cpus


def _correctness_check(
    options: CollectOptions,
    bundle: ConfigBundle,
    command: SpecCommand,
) -> dict:
    """Run once without perf and compare against SPEC reference outputs."""

    profile = bundle.profile
    with _temporary_files() as paths:
        stdout_path, stderr_path = paths
        timed_out = False
        with stdout_path.open("wb") as out, stderr_path.open("wb") as err:
            stdin_handle = _open_stdin(command)
            try:
                process = subprocess.Popen(
                    command.argv,
                    cwd=command.cwd,
                    stdin=stdin_handle,
                    stdout=out,
                    stderr=err,
                    start_new_session=True,
                )
            except OSError as exc:
                raise CollectError(f"cannot start benchmark: {exc}") from exc
            finally:
                _close_stdin(stdin_handle)
            try:
                returncode = process.wait(timeout=profile.run.timeout_s)
            except subprocess.TimeoutExpired:
                timed_out = True
                _terminate(process)
                returncode = (
                    process.returncode
                    if process.returncode is not None
                    else -signal.SIGKILL
                )
        match, detail = _compare_outputs(
            bundle, options.bench, command, profile, stdout_path
        )
    record = {
        "timestamp_utc": utc_now(),
        "argv": command.argv,
        "cwd": str(command.cwd),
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


class _temporary_files:
    def __init__(self) -> None:
        self.directory = None
        self.stdout = None
        self.stderr = None

    def __enter__(self):
        import tempfile

        self.directory = tempfile.TemporaryDirectory(prefix="perf-data-check-")
        base = Path(self.directory.name)
        self.stdout = base / "bench.stdout"
        self.stderr = base / "bench.stderr"
        return self.stdout, self.stderr

    def __exit__(self, *exc) -> None:
        if self.directory is not None:
            self.directory.cleanup()


def _check_outputs(
    options: CollectOptions,
    bundle: ConfigBundle,
    command: SpecCommand,
    run_dir: Path,
    outcome: CommandOutcome,
    correctness: dict | None,
) -> tuple[bool, Path | None]:
    profile = bundle.profile
    if not profile.validation.outputs:
        return outcome.returncode == 0 and not outcome.timed_out, None
    if correctness is not None and not correctness["output_match"]:
        return False, None
    stdout_path = outcome.stdout_path
    match, detail = _compare_outputs(
        bundle, options.bench, command, profile, stdout_path
    )
    specdiff_path = run_dir / "specdiff.txt"
    specdiff_path.write_text(detail or "", encoding="utf-8")
    return match, specdiff_path


def _compare_outputs(
    bundle: ConfigBundle,
    bench: str,
    command: SpecCommand,
    profile: Profile,
    stdout_path: Path,
) -> tuple[bool, str]:
    root = spec_root(bundle.machine)
    specdiff = root / "bin" / "specdiff"
    details: list[str] = []
    all_match = True
    for mapping in profile.validation.outputs:
        expected = _reference_path(bundle, bench, profile, mapping.expected)
        actual = run_dir_relative(stdout_path, command, mapping.actual)
        if expected is None or not expected.is_file():
            all_match = False
            details.append(f"missing reference: {mapping.expected}")
            continue
        if actual is None or not actual.is_file():
            all_match = False
            details.append(f"missing output: {mapping.actual}")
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
                f"{mapping.expected} vs {mapping.actual}: rc={completed.returncode} "
                f"{completed.stdout.strip()}{completed.stderr.strip()}"
            )
        else:
            match = expected.read_bytes() == actual.read_bytes()
            details.append(f"{mapping.expected} vs {mapping.actual}: exact={match}")
        all_match = all_match and match
    return all_match, "\n".join(details)


def run_dir_relative(
    stdout_path: Path, command: SpecCommand, actual: str
) -> Path | None:
    """Resolve an actual output: raw run file first, then SPEC working directory."""

    if actual == stdout_path.name:
        return stdout_path
    if stdout_path.parent.joinpath(actual).is_file():
        return stdout_path.parent / actual
    candidate = command.cwd / actual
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
        / profile.run.size
        / "output"
        / expected
    )


def _copy_produced_outputs(
    bundle: ConfigBundle, command: SpecCommand, run_dir: Path
) -> None:
    for mapping in bundle.profile.validation.outputs:
        if mapping.actual == "bench.stdout":
            continue
        source = command.cwd / mapping.actual
        if source.is_file():
            shutil.copy2(source, run_dir / mapping.actual)


def _build_meta(
    options: CollectOptions,
    bundle: ConfigBundle,
    group,
    command: SpecCommand,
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
        "run": {
            "copies": profile.run.copies,
            "threads": 1,
            "affinity": profile.run.affinity,
            "timeout_s": profile.run.timeout_s,
            "repeat": repeat,
            "profile": profile.name,
            "batch_id": batch_id,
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
            command.argv,
            command.cwd,
            options.machine,
            options.config,
            profile,
            group,
            profile_path,
            machine,
        ),
        "command": {
            "argv": command.raw,
            "cwd": str(command.cwd),
            "env_subset": env_subset(),
        },
        "notes": "",
    }


def _event_total(rows, base: str) -> float | None:
    total = None
    for row in rows:
        name = row.event[:-2] if row.event.endswith(("/u", "/k")) else row.event
        if name == base and row.value is not None:
            total = (total or 0) + row.value
    return total


def _batch_id() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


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
    if len(profile.run.affinity) > 1:
        raise CollectError(
            "collect supports one CPU at a time; multi-copy profiles are not implemented"
        )
    cpu = profile.run.affinity[0]
    expected_pmu = machine.pmu_for_cpu(cpu)
    if expected_pmu:
        for group in groups:
            if group.pmu not in ("", "software", "all", expected_pmu):
                raise CollectError(
                    f"event group {group.name!r} targets PMU {group.pmu!r}, "
                    f"but CPU {cpu} uses {expected_pmu!r}"
                )


def _plan(
    options: CollectOptions,
    bundle: ConfigBundle,
    groups,
    command: SpecCommand,
    batch_id: str,
) -> list[str]:
    lines = [
        f"machine   {options.machine}",
        f"config    {options.config}",
        f"benchmark {options.bench} size={bundle.profile.run.size}",
        f"profile   {bundle.profile.name} affinity={bundle.profile.run.affinity}",
        f"command   {command.raw}",
        f"cwd       {command.cwd}",
        "runs:",
    ]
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
