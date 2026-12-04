"""Collection orchestration tests: sampling, affinity pools and scheduling."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import perf_data.collect as collect_module
from perf_data.collect import CollectOptions, CommandOutcome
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
