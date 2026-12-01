from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from perf_data.config import (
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
    assert machine.hostname == "MAGI-tp"
    assert set(machine.p_cores).isdisjoint(machine.e_cores)


def test_machine_rejects_overlap() -> None:
    with pytest.raises(ValidationError):
        MachineConfig(
            hostname="x",
            cpu_model="x",
            p_cores=[0, 1],
            e_cores=[1, 2],
            l3_kib=1,
            pmu_p="cpu_core",
            pmu_e="cpu_atom",
            spec_root="benchmark/cpu2017",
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
                "run": {
                    "size": "test",
                    "copies": 2,
                    "affinity": [0],
                },
                "perf": {"groups": ["base"]},
            }
        )


def test_load_bundle_resolves_groups() -> None:
    bundle = load_bundle("magi_tp", "single_p", "gcc16_native_base", REPO_ROOT)
    assert set(bundle.events) == {"base", "cache"}
    assert bundle.profile.run.affinity == [0]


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
