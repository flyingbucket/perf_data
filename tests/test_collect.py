"""Collection orchestration tests: sampling, affinity pools and scheduling."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import perf_data.collect as collect_module
from perf_data.collect import CollectError, CollectOptions, CommandOutcome
from perf_data.spec import SpecCommand
from perf_data.validate import ValidationResult


def _write_fake_bundle(tmp_path: Path) -> None:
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
cpus = [0, 1, 2, 3]
pmu = "cpu"
""",
        encoding="utf-8",
    )
    (machine_dir / "profiles" / "profile.toml").write_text(
        """\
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
groups = ["base"]
""",
        encoding="utf-8",
    )
    (machine_dir / "events" / "base.toml").write_text(
        """\
schema_version = 1
name = "base"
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
        "collect",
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


@pytest.mark.parametrize("text", ["", "0,0", "abc", "1-"])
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
    from perf_data import cli

    captured: list[CollectOptions] = []
    monkeypatch.setattr(
        cli, "collect", lambda options: captured.append(options) or []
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
