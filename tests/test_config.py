from __future__ import annotations

import tomllib
from pathlib import Path

import pytest
from pydantic import ValidationError

from perf_data.config import (
    CoreGroup,
    EventGroup,
    MachineConfig,
    Profile,
    load_bundle,
    load_machine,
    spec_label,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_load_machine() -> None:
    machine = load_machine("magi_tp", REPO_ROOT)
    assert machine.machine_id == "magi_tp"
    assert machine.hostname == "MAGI-tp"
    assert machine.all_cpus() == list(range(16))
    assert machine.group_for_cpu(0).pmu == "cpu_core"
    assert machine.group_for_cpu(8).role == "efficiency"
    assert machine.pmu_for_cpu(0) == "cpu_core"
    assert machine.pmu_for_cpu(8) == "cpu_atom"


def test_machine_rejects_overlap() -> None:
    with pytest.raises(ValidationError):
        MachineConfig(
            machine_id="x",
            hostname="x",
            cpu_model="x",
            spec_root="benchmark/cpu2017",
            core_groups=[
                CoreGroup(name="p", cpus=[0, 1], pmu="cpu_core"),
                CoreGroup(name="e", cpus=[1, 2], pmu="cpu_atom"),
            ],
        )


def test_event_group_pmu_prefix() -> None:
    group = EventGroup(name="base", pmu="cpu_core", events=["cpu_core/cycles/"])
    assert group.events == ["cpu_core/cycles/"]

    with pytest.raises(ValidationError):
        EventGroup(name="base", pmu="cpu_core", events=["cycles"])


def test_event_group_software_accepts_bare_names() -> None:
    group = EventGroup(
        name="system", pmu="software", events=["task-clock", "cpu-migrations"]
    )
    assert group.events[0] == "task-clock"


def test_profile_copies_fit_affinity() -> None:
    with pytest.raises(ValidationError):
        Profile.model_validate(
            {
                "name": "bad",
                "workload": {
                    "kind": "rate",
                    "parallel": "multi",
                    "copies": 2,
                },
                "run": {
                    "size": "test",
                    "affinity": [0],
                },
                "perf": {"groups": ["base"]},
            }
        )


def test_workload_axes_must_match() -> None:
    with pytest.raises(ValidationError):
        Profile.model_validate(
            {
                "name": "bad",
                "workload": {
                    "kind": "rate",
                    "parallel": "single",
                    "copies": 2,
                },
                "run": {"size": "test", "affinity": [0, 1]},
                "perf": {"groups": ["base"]},
            }
        )


def test_four_workload_classes_load() -> None:
    expected = {
        "rate_single_p": "rate_single",
        "rate_multi_p": "rate_multi",
        "speed_single_p": "speed_single",
        "speed_multi_p": "speed_multi",
    }
    for name, class_name in expected.items():
        profile = Profile.model_validate(
            tomllib.loads(
                (REPO_ROOT / "machines/magi_tp/profiles" / f"{name}.toml").read_text()
            )
        )
        assert profile.workload.class_name == class_name


def test_load_bundle_resolves_groups() -> None:
    bundle = load_bundle("magi_tp", "rate_single_p", "gcc16_native_base", REPO_ROOT)
    assert set(bundle.events) == {
        "base",
        "tlb_load",
        "tlb_walk",
        "cache_l1",
        "cache_llc",
        "branch_inst",
        "branch_miss",
        "stall_cycles",
        "stall_resource",
        "l2_demand",
        "l2_miss",
        "memory_inst",
        "memory_level",
        "frontend_stalls",
        "frontend_uops",
        "fp_scalar",
        "fp_128b",
        "fp_256b",
        "system",
    }
    assert bundle.profile.run.affinity == [0]
    assert bundle.profile.workload.class_name == "rate_single"


def test_magi_tp_cpu_core_groups_fit_counters() -> None:
    fixed = {f"cpu_core/{name}/" for name in ("cycles", "instructions", "ref-cycles")}
    for path in sorted((REPO_ROOT / "machines/magi_tp/events").glob("*.toml")):
        data = tomllib.loads(path.read_text())
        if data.get("pmu") != "cpu_core":
            continue
        gp_events = [event for event in data["events"] if event not in fixed]
        assert len(gp_events) <= 4, f"{path.name} has {len(gp_events)} GP events"


def test_amd_bundle_uses_generic_events() -> None:
    bundle = load_bundle("magi_desktop", "rate_multi", "gcc16_native_base", REPO_ROOT)
    assert bundle.profile.workload.class_name == "rate_multi"
    assert bundle.profile.workload.copies == 8
    assert bundle.events["base"].pmu == ""
    assert bundle.events["base"].events[0] == "cycles"


def test_spec_label_from_cfg() -> None:
    cfg = REPO_ROOT / "machines/magi_tp/spec/gcc16_native_base.cfg"
    assert spec_label(cfg) == "mytest-m64"


def test_spec_label_respects_bits(tmp_path: Path) -> None:
    cfg = tmp_path / "test.cfg"
    cfg.write_text("%define label demo\n%   define bits 32\n", encoding="utf-8")
    assert spec_label(cfg) == "demo-m32"


def test_spec_label_requires_bits(tmp_path: Path) -> None:
    cfg = tmp_path / "test.cfg"
    cfg.write_text("%define label demo\n", encoding="utf-8")
    with pytest.raises(ValueError):
        spec_label(cfg)
