"""Collection orchestration tests: sampling, affinity pools and scheduling."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

import perf_data.collect as collect_module
from perf_data.collect import (
    CollectError,
    CollectOptions,
    CollectionSummary,
    CommandOutcome,
)
from perf_data.spec import SpecCommand
from perf_data.validate import ValidationResult


def _write_fake_bundle(tmp_path: Path, groups: tuple[str, ...] = ("base",)) -> None:
    machine_dir = tmp_path / "machines" / "fake"
    (machine_dir / "profiles").mkdir(parents=True)
    (machine_dir / "events").mkdir()
    (machine_dir / "machine.toml").write_text(
        """\
schema_version = 2
machine_id = "fake"
hostname = "fake-host"
cpu_model = "Fake CPU"
numa_nodes = 1
spec_root = "benchmark/cpu2017"
fingerprint = "0123456789abcdef"

[[core_groups]]
name = "all"
cpus = [0, 1, 2, 3, 4, 5, 6, 7]
pmu = "cpu"
""",
        encoding="utf-8",
    )
    groups_toml = ", ".join(f'"{name}"' for name in groups)
    (machine_dir / "profiles" / "profile.toml").write_text(
        f"""\
schema_version = 2
name = "profile"

[workload]
kind = "speed"
parallel = "single"
copies = 1
threads = 1

[run]
size = "test"
affinity = [0]

[perf]
groups = [{groups_toml}]
""",
        encoding="utf-8",
    )
    for name in groups:
        (machine_dir / "events" / f"{name}.toml").write_text(
            f"""\
schema_version = 1
name = "{name}"
pmu = ""
events = ["cycles"]
""",
            encoding="utf-8",
        )
    (machine_dir / "spec").mkdir()
    (machine_dir / "spec" / "config.cfg").write_text("", encoding="utf-8")


def _fake_sampler(monkeypatch) -> list:
    created: list = []

    class FakeSampler:
        def __init__(self, interval_ms: int, cpus: list[int], output: Path) -> None:
            self.interval_ms = interval_ms
            self.cpus = cpus
            self.output = output
            self.started = 0
            self.stopped = 0
            created.append(self)

        def start(self) -> None:
            self.started += 1

        def stop(self) -> None:
            self.stopped += 1

    monkeypatch.setattr(collect_module, "SystemSampler", FakeSampler)
    return created


def _stub_collect_one(monkeypatch, tmp_path: Path) -> None:
    """Stub the slow/external parts of _collect_one; keep meta writing real."""

    outcome = CommandOutcome(
        returncode=0,
        timed_out=False,
        stdout_path=tmp_path / "bench.stdout",
        stderr_path=tmp_path / "bench.stderr",
        allowed_cpus=[0],
        copies=[],
    )
    monkeypatch.setattr(collect_module, "_execute", lambda *a, **k: outcome)
    monkeypatch.setattr(collect_module, "_check_outputs", lambda *a, **k: (True, None))
    monkeypatch.setattr(collect_module, "_copy_produced_outputs", lambda *a, **k: None)
    monkeypatch.setattr(
        collect_module, "summarize", lambda *a, **k: {"enabled_min_pct": 100.0}
    )
    monkeypatch.setattr(
        collect_module,
        "validate_run",
        lambda *a, **k: ValidationResult(status="valid"),
    )
    monkeypatch.setattr(collect_module, "software_state", lambda: {})
    monkeypatch.setattr(collect_module, "spec_context", lambda *a, **k: {})
    monkeypatch.setattr(collect_module, "machine_context", lambda *a, **k: {})
    monkeypatch.setattr(collect_module, "env_subset", lambda: {})
    monkeypatch.setattr(collect_module, "experiment_key", lambda *a, **k: "key")
    monkeypatch.setattr(collect_module, "spec_label", lambda *a, **k: "fake-m64")
    monkeypatch.setattr(
        collect_module,
        "run_hashes",
        lambda *a, **k: {"event_group_sha256": "hash"},
    )


def _run_collect_one(tmp_path: Path, monkeypatch, *, with_system: bool):
    _write_fake_bundle(tmp_path)
    _stub_collect_one(monkeypatch, tmp_path)
    created = _fake_sampler(monkeypatch)
    bundle = collect_module.load_bundle("fake", "profile", "config", tmp_path)
    options = CollectOptions(
        machine="fake",
        profile="profile",
        config="config",
        bench="bench",
        with_system=with_system,
        root=tmp_path,
    )
    command = SpecCommand(argv=["./bench"], cwd=tmp_path, raw="./bench")
    summary = collect_module._collect_one(
        options, bundle, bundle.events["base"], [command], "batch", 1, None
    )
    meta = json.loads((summary.run_dir / "meta.json").read_text(encoding="utf-8"))
    return summary, meta, created


def test_collect_one_skips_sampler_by_default(tmp_path: Path, monkeypatch) -> None:
    _, meta, created = _run_collect_one(tmp_path, monkeypatch, with_system=False)
    assert created == []
    assert meta["run"]["system_sample"] is False


def test_collect_one_runs_sampler_with_flag(tmp_path: Path, monkeypatch) -> None:
    summary, meta, created = _run_collect_one(
        tmp_path, monkeypatch, with_system=True
    )
    assert len(created) == 1
    sampler = created[0]
    assert sampler.started == 1
    assert sampler.stopped == 1
    assert sampler.output == summary.run_dir / "system.csv"
    assert sampler.cpus == [0]
    assert meta["run"]["system_sample"] is True


def test_cli_with_system_flag(monkeypatch) -> None:
    from perf_data import cli

    captured: list[CollectOptions] = []
    monkeypatch.setattr(
        cli, "collect", lambda options: captured.append(options) or []
    )
    argv = [
        "collect-stat",
        "--machine",
        "fake",
        "--profile",
        "profile",
        "--config",
        "config",
        "--bench",
        "bench",
    ]
    assert cli.main(argv) == 0
    assert captured[0].with_system is False
    assert cli.main(argv + ["--with-system"]) == 0
    assert captured[1].with_system is True


def test_parse_affinity_list_and_ranges() -> None:
    assert collect_module.parse_affinity("0,2,4-6") == [0, 2, 4, 5, 6]


@pytest.mark.parametrize("text", ["", "0,0", "abc", "1-", "0,6-4"])
def test_parse_affinity_rejects_empty_duplicates_garbage(text: str) -> None:
    with pytest.raises(ValueError):
        collect_module.parse_affinity(text)


def _patch_dry_run(monkeypatch, tmp_path: Path, captured: list) -> None:
    _write_fake_bundle(tmp_path)
    monkeypatch.setattr(collect_module, "find_run_dir", lambda *a, **k: tmp_path)
    monkeypatch.setattr(collect_module, "invoke", lambda *a, **k: [])
    monkeypatch.setattr(collect_module, "_check_commands", lambda *a, **k: [])

    def fake_plan(options, bundle, groups, commands, batch_id):
        captured.append(bundle.profile.run.affinity)
        return []

    monkeypatch.setattr(collect_module, "_plan", fake_plan)
    monkeypatch.setattr(collect_module, "_print_plan", lambda *a, **k: None)


def _dry_run_options(tmp_path: Path, affinity: list[int], profile: str = "profile"):
    return CollectOptions(
        machine="fake",
        profile=profile,
        config="config",
        bench="bench",
        dry_run=True,
        affinity=affinity,
        root=tmp_path,
    )


def test_affinity_override_reaches_plan(tmp_path: Path, monkeypatch) -> None:
    captured: list = []
    _patch_dry_run(monkeypatch, tmp_path, captured)
    monkeypatch.setattr(collect_module, "_check_smt", lambda pool: None)
    collect_module.collect(_dry_run_options(tmp_path, [2, 3]))
    assert captured == [[2, 3]]


def test_affinity_unknown_cpu_rejected(tmp_path: Path, monkeypatch) -> None:
    _patch_dry_run(monkeypatch, tmp_path, [])
    with pytest.raises(CollectError, match="not listed in machine.toml"):
        collect_module.collect(_dry_run_options(tmp_path, [99]))


def test_affinity_pool_smaller_than_units_rejected(
    tmp_path: Path, monkeypatch
) -> None:
    _patch_dry_run(monkeypatch, tmp_path, [])
    (tmp_path / "machines" / "fake" / "profiles" / "multi.toml").write_text(
        """\
schema_version = 2
name = "multi"

[workload]
kind = "speed"
parallel = "multi"
copies = 1
threads = 4

[run]
size = "test"
affinity = [0, 1, 2, 3]

[perf]
groups = ["base"]
""",
        encoding="utf-8",
    )
    with pytest.raises(CollectError, match="needs 4 CPUs"):
        collect_module.collect(_dry_run_options(tmp_path, [0, 1], profile="multi"))


def test_check_smt_rejects_siblings(tmp_path: Path) -> None:
    sys_root = tmp_path / "sys"
    for cpu in (0, 8):
        topology = (
            sys_root / "devices" / "system" / "cpu" / f"cpu{cpu}" / "topology"
        )
        topology.mkdir(parents=True)
        (topology / "thread_siblings_list").write_text("0,8\n", encoding="utf-8")
    with pytest.raises(CollectError, match="SMT"):
        collect_module._check_smt([0, 8], sys_root=sys_root)
    collect_module._check_smt([0, 2], sys_root=sys_root)


def test_collect_checks_smt_only_when_parallel(tmp_path: Path, monkeypatch) -> None:
    calls: list = []
    monkeypatch.setattr(
        collect_module, "_check_smt", lambda pool, **k: calls.append(pool)
    )
    _patch_dry_run(monkeypatch, tmp_path, [])
    collect_module.collect(_dry_run_options(tmp_path, [2]))
    assert calls == []
    collect_module.collect(_dry_run_options(tmp_path, [2, 3]))
    assert calls == [[2, 3]]


def test_cli_affinity_flag(monkeypatch) -> None:
    from perf_data import cli, instruction

    captured: list[CollectOptions] = []
    monkeypatch.setattr(
        instruction, "collect_instructions", lambda options, **kwargs: captured.append(options) or 0
    )
    argv = [
        "collect",
        "--machine",
        "fake",
        "--profile",
        "profile",
        "--config",
        "config",
        "--bench",
        "bench",
        "--affinity",
        "2,3",
    ]
    assert cli.main(argv) == 0
    assert captured[0].affinity == [2, 3]
    assert cli.main(argv[:-1] + ["abc"]) == 2


def _patch_collect_run(monkeypatch, tmp_path: Path, fake_one, groups) -> None:
    _write_fake_bundle(tmp_path, groups=groups)
    monkeypatch.setattr(collect_module, "find_run_dir", lambda *a, **k: tmp_path)
    monkeypatch.setattr(collect_module, "invoke", lambda *a, **k: [])
    monkeypatch.setattr(collect_module, "_check_commands", lambda *a, **k: [])
    monkeypatch.setattr(collect_module, "ensure_static", lambda *a, **k: None)
    monkeypatch.setattr(collect_module, "_check_smt", lambda *a, **k: None)
    monkeypatch.setattr(collect_module, "_plan", lambda *a, **k: [])
    monkeypatch.setattr(collect_module, "_collect_one", fake_one)


def _run_options(tmp_path: Path, pool: list[int], **kwargs) -> CollectOptions:
    kwargs.setdefault("repeats", 1)
    return CollectOptions(
        machine="fake",
        profile="profile",
        config="config",
        bench="bench",
        skip_correctness=True,
        affinity=pool,
        root=tmp_path,
        **kwargs,
    )


def _summary(repeat: int, group_name: str, status: str = "valid") -> CollectionSummary:
    return CollectionSummary(
        run_dir=Path("."),
        run_id=f"r{repeat}-{group_name}",
        status=status,
        flags=[],
        duration_s=0.0,
    )


def test_parallel_runs_use_disjoint_cpus(tmp_path: Path, monkeypatch) -> None:
    groups = ("g0", "g1", "g2", "g3")
    barrier = threading.Barrier(4, timeout=5)
    seen: list[list[int]] = []
    lock = threading.Lock()

    def fake_one(options, bundle, group, commands, batch_id, repeat, correctness):
        with lock:
            seen.append(bundle.profile.run.affinity)
        barrier.wait()
        return _summary(repeat, group.name)

    _patch_collect_run(monkeypatch, tmp_path, fake_one, groups)
    summaries = collect_module.collect(_run_options(tmp_path, [0, 2, 4, 6]))
    assert len(summaries) == 4
    assert sorted(tuple(cpus) for cpus in seen) == [(0,), (2,), (4,), (6,)]


def test_parallelism_capped_by_pool(tmp_path: Path, monkeypatch) -> None:
    groups = tuple(f"g{i}" for i in range(6))
    lock = threading.Lock()
    active = 0
    peak = 0
    done: list[str] = []

    def fake_one(options, bundle, group, commands, batch_id, repeat, correctness):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        time.sleep(0.02)
        with lock:
            active -= 1
            done.append(group.name)
        return _summary(repeat, group.name)

    _patch_collect_run(monkeypatch, tmp_path, fake_one, groups)
    summaries = collect_module.collect(_run_options(tmp_path, [0, 2]))
    assert len(summaries) == 6
    assert len(done) == 6
    assert peak == 2


def test_core_held_until_run_finishes(tmp_path: Path, monkeypatch) -> None:
    groups = tuple(f"g{i}" for i in range(4))
    intervals: dict[int, list[tuple[float, float]]] = {}
    lock = threading.Lock()

    def fake_one(options, bundle, group, commands, batch_id, repeat, correctness):
        cpu = bundle.profile.run.affinity[0]
        start = time.monotonic()
        time.sleep(0.05)
        end = time.monotonic()
        with lock:
            intervals.setdefault(cpu, []).append((start, end))
        return _summary(repeat, group.name)

    _patch_collect_run(monkeypatch, tmp_path, fake_one, groups)
    collect_module.collect(_run_options(tmp_path, [0, 2]))
    assert sum(len(v) for v in intervals.values()) == 4
    for spans in intervals.values():
        spans.sort()
        for before, after in zip(spans, spans[1:]):
            assert after[0] >= before[1]


def test_summary_order_repeat_major(tmp_path: Path, monkeypatch) -> None:
    def fake_one(options, bundle, group, commands, batch_id, repeat, correctness):
        return _summary(repeat, group.name)

    _patch_collect_run(monkeypatch, tmp_path, fake_one, ("g0", "g1"))
    summaries = collect_module.collect(_run_options(tmp_path, [0, 2], repeats=2))
    assert [s.run_id for s in summaries] == ["r1-g0", "r1-g1", "r2-g0", "r2-g1"]


def test_invalid_stops_dispatch_without_keep_going(
    tmp_path: Path, monkeypatch
) -> None:
    calls: list[str] = []

    def fake_one(options, bundle, group, commands, batch_id, repeat, correctness):
        calls.append(group.name)
        status = "invalid" if group.name == "g0" else "valid"
        return _summary(repeat, group.name, status)

    _patch_collect_run(monkeypatch, tmp_path, fake_one, ("g0", "g1", "g2"))
    summaries = collect_module.collect(_run_options(tmp_path, [0]))
    assert calls == ["g0"]
    assert len(summaries) == 1
    assert summaries[0].status == "invalid"


def test_keep_going_runs_all(tmp_path: Path, monkeypatch) -> None:
    calls: list[str] = []

    def fake_one(options, bundle, group, commands, batch_id, repeat, correctness):
        calls.append(group.name)
        status = "invalid" if group.name == "g0" else "valid"
        return _summary(repeat, group.name, status)

    _patch_collect_run(monkeypatch, tmp_path, fake_one, ("g0", "g1", "g2"))
    summaries = collect_module.collect(
        _run_options(tmp_path, [0], keep_going=True)
    )
    assert calls == ["g0", "g1", "g2"]
    assert len(summaries) == 3


def test_collect_error_raises_after_inflight(tmp_path: Path, monkeypatch) -> None:
    errored = threading.Event()
    finished = threading.Event()
    calls: list[str] = []
    lock = threading.Lock()

    def fake_one(options, bundle, group, commands, batch_id, repeat, correctness):
        with lock:
            calls.append(group.name)
        if group.name == "g0":
            assert errored.wait(timeout=5)
            finished.set()
            return _summary(repeat, group.name)
        if group.name == "g1":
            errored.set()
            raise CollectError("boom")
        return _summary(repeat, group.name)

    _patch_collect_run(monkeypatch, tmp_path, fake_one, ("g0", "g1", "g2"))
    with pytest.raises(CollectError, match="boom"):
        collect_module.collect(_run_options(tmp_path, [0, 2]))
    assert finished.is_set()
    assert sorted(calls) == ["g0", "g1"]


def test_serial_path_unchanged_without_affinity(tmp_path: Path, monkeypatch) -> None:
    parallel_calls: list = []
    monkeypatch.setattr(
        collect_module,
        "_collect_parallel",
        lambda *a, **k: parallel_calls.append(a) or [],
    )

    def fake_one(options, bundle, group, commands, batch_id, repeat, correctness):
        assert bundle.profile.run.affinity == [0]
        return _summary(repeat, group.name)

    _patch_collect_run(monkeypatch, tmp_path, fake_one, ("base",))
    options = _run_options(tmp_path, [0])
    options.affinity = None
    summaries = collect_module.collect(options)
    assert parallel_calls == []
    assert len(summaries) == 1


def test_with_system_parallel_warns(tmp_path: Path, monkeypatch, capsys) -> None:
    def fake_one(options, bundle, group, commands, batch_id, repeat, correctness):
        return _summary(repeat, group.name)

    _patch_collect_run(monkeypatch, tmp_path, fake_one, ("base",))
    collect_module.collect(_run_options(tmp_path, [0, 2], with_system=True))
    assert "system" in capsys.readouterr().err


def test_dry_run_plan_shows_pool(tmp_path: Path, monkeypatch) -> None:
    _write_fake_bundle(tmp_path)
    command = SpecCommand(argv=["./bench"], cwd=tmp_path, raw="./bench")
    monkeypatch.setattr(collect_module, "find_run_dir", lambda *a, **k: tmp_path)
    monkeypatch.setattr(collect_module, "invoke", lambda *a, **k: [command])
    monkeypatch.setattr(
        collect_module, "_check_commands", lambda *a, **k: [command]
    )
    monkeypatch.setattr(collect_module, "_check_smt", lambda *a, **k: None)
    lines: list[str] = []
    monkeypatch.setattr(
        collect_module, "_print_plan", lambda plan: lines.extend(plan)
    )
    collect_module.collect(_run_options(tmp_path, [2, 3], dry_run=True))
    assert any("slots=2" in line for line in lines)


def test_cli_affinity_empty_string_rejected(monkeypatch) -> None:
    from perf_data import cli

    called: list[CollectOptions] = []
    monkeypatch.setattr(
        cli, "collect", lambda options: called.append(options) or []
    )
    argv = [
        "collect",
        "--machine",
        "fake",
        "--profile",
        "profile",
        "--config",
        "config",
        "--bench",
        "bench",
        "--affinity",
        "",
    ]
    assert cli.main(argv) == 2
    assert called == []


@pytest.mark.parametrize("exc_type", [OSError, KeyboardInterrupt])
def test_unexpected_error_stops_dispatch(tmp_path: Path, monkeypatch, exc_type) -> None:
    errored = threading.Event()
    finished = threading.Event()
    calls: list[str] = []
    lock = threading.Lock()

    def fake_one(options, bundle, group, commands, batch_id, repeat, correctness):
        with lock:
            calls.append(group.name)
        if group.name == "g0":
            assert errored.wait(timeout=5)
            time.sleep(0.05)
            finished.set()
            return _summary(repeat, group.name)
        if group.name == "g1":
            errored.set()
            raise exc_type("boom")
        return _summary(repeat, group.name)

    groups = tuple(f"g{i}" for i in range(6))
    _patch_collect_run(monkeypatch, tmp_path, fake_one, groups)
    with pytest.raises(exc_type):
        collect_module.collect(_run_options(tmp_path, [0, 2]))
    assert finished.is_set()
    assert sorted(calls) == ["g0", "g1"]


def test_invalid_stops_dispatch_with_two_slots(tmp_path: Path, monkeypatch) -> None:
    started: list[str] = []
    lock = threading.Lock()
    g1_started = threading.Event()

    def fake_one(options, bundle, group, commands, batch_id, repeat, correctness):
        with lock:
            started.append(group.name)
        if group.name == "g0":
            assert g1_started.wait(timeout=5)
            return _summary(repeat, group.name, "invalid")
        if group.name == "g1":
            g1_started.set()
            time.sleep(0.05)
        return _summary(repeat, group.name)

    groups = tuple(f"g{i}" for i in range(6))
    _patch_collect_run(monkeypatch, tmp_path, fake_one, groups)
    summaries = collect_module.collect(_run_options(tmp_path, [0, 2]))
    assert sorted(started) == ["g0", "g1"]
    assert [s.status for s in summaries] == ["invalid", "valid"]


def _patch_run_dir(monkeypatch, tmp_path: Path) -> Path:
    """Point the collector at a real run directory holding one input file."""

    base = tmp_path / "run_base_test_fake-m64.0000"
    base.mkdir()
    (base / "input.dat").write_text("payload", encoding="utf-8")
    command = SpecCommand(
        argv=["./bench", "input.dat"], cwd=base, raw="./bench input.dat"
    )
    monkeypatch.setattr(collect_module, "find_run_dir", lambda *a, **k: base)
    monkeypatch.setattr(collect_module, "invoke", lambda *a, **k: [command])
    monkeypatch.setattr(
        collect_module, "_check_commands", lambda *a, **k: [command]
    )
    return base


def test_parallel_slots_use_isolated_run_dirs(tmp_path: Path, monkeypatch) -> None:
    groups = ("g0", "g1")
    barrier = threading.Barrier(2, timeout=5)
    seen: list[Path] = []
    lock = threading.Lock()

    def fake_one(options, bundle, group, commands, batch_id, repeat, correctness):
        cwd = commands[0].cwd
        assert (cwd / "input.dat").read_text(encoding="utf-8") == "payload"
        with lock:
            seen.append(cwd)
        barrier.wait()
        return _summary(repeat, group.name)

    _patch_collect_run(monkeypatch, tmp_path, fake_one, groups)
    base = _patch_run_dir(monkeypatch, tmp_path)
    collect_module.collect(_run_options(tmp_path, [0, 2]))
    assert len(seen) == 2
    assert len(set(seen)) == 2
    assert base in seen
    assert not base.with_name(f"{base.name}.slot1").exists()


def test_single_slot_keeps_prepared_run_dir(tmp_path: Path, monkeypatch) -> None:
    seen: list[Path] = []

    def fake_one(options, bundle, group, commands, batch_id, repeat, correctness):
        seen.append(commands[0].cwd)
        return _summary(repeat, group.name)

    _patch_collect_run(monkeypatch, tmp_path, fake_one, ("g0", "g1"))
    base = _patch_run_dir(monkeypatch, tmp_path)
    collect_module.collect(_run_options(tmp_path, [0]))
    assert seen == [base, base]
    assert not base.with_name(f"{base.name}.slot1").exists()


def test_slot_command_relocates_only_paths_under_source(tmp_path: Path) -> None:
    source = tmp_path / "run.0000"
    target = tmp_path / "run.0000.slot1"
    command = SpecCommand(
        argv=[str(source / "bench"), "input.dat", "-O3"],
        cwd=source,
        raw="raw",
        stdin=source / "in.txt",
        stdout=source / "out.txt",
        stderr=tmp_path / "elsewhere.log",
    )
    moved = collect_module._slot_command(command, source, target)
    assert moved.cwd == target
    assert moved.argv == [str(target / "bench"), "input.dat", "-O3"]
    assert moved.stdin == target / "in.txt"
    assert moved.stdout == target / "out.txt"
    assert moved.stderr == tmp_path / "elsewhere.log"
    assert moved.raw == "raw"


def test_clones_removed_when_run_raises(tmp_path: Path, monkeypatch) -> None:
    def fake_one(options, bundle, group, commands, batch_id, repeat, correctness):
        raise OSError("boom")

    _patch_collect_run(monkeypatch, tmp_path, fake_one, ("g0", "g1"))
    base = _patch_run_dir(monkeypatch, tmp_path)
    with pytest.raises(OSError):
        collect_module.collect(_run_options(tmp_path, [0, 2]))
    assert not base.with_name(f"{base.name}.slot1").exists()
