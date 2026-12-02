from __future__ import annotations

from pathlib import Path

import pytest

from perf_data.config import MachineConfig, load_machine
from perf_data.detect import (
    default_machine_id,
    detect,
    parse_cpu_list,
    render_toml,
    unique_machine_id,
    write_machine,
)


def test_parse_cpu_list() -> None:
    assert parse_cpu_list("0-2,5,7-8\n") == [0, 1, 2, 5, 7, 8]


def test_system_id_does_not_depend_on_root(tmp_path: Path, monkeypatch) -> None:
    machine_id = tmp_path / "machine-id"
    machine_id.write_text("stable-machine-id\n", encoding="utf-8")
    product_uuid = tmp_path / "product_uuid"
    product_uuid.write_text("root-only-uuid\n", encoding="utf-8")
    monkeypatch.setattr("perf_data.detect._MACHINE_ID", machine_id)
    monkeypatch.setattr("perf_data.detect._DMI_UUID", product_uuid)

    from perf_data.detect import _system_id

    assert _system_id() == "stable-machine-id"


def test_default_machine_id() -> None:
    assert default_machine_id("MAGI-tp") == "magi_tp"
    assert default_machine_id("localhost.localdomain") == "localhost_localdomain"
    assert default_machine_id("---") == "machine"


def _fake_system(tmp_path: Path, *, hybrid: bool = True) -> Path:
    sys_root = tmp_path / "sys"
    devices = sys_root / "bus" / "event_source" / "devices"
    if hybrid:
        (devices / "cpu_core").mkdir(parents=True)
        (devices / "cpu_core" / "cpus").write_text("0-1\n", encoding="utf-8")
        (devices / "cpu_atom").mkdir(parents=True)
        (devices / "cpu_atom" / "cpus").write_text("2-3\n", encoding="utf-8")
    else:
        (devices / "cpu").mkdir(parents=True)
        (devices / "cpu" / "cpus").write_text("0-3\n", encoding="utf-8")

    cpu_base = sys_root / "devices" / "system" / "cpu"
    for cpu in range(4):
        cpu_dir = cpu_base / f"cpu{cpu}"
        (cpu_dir / "topology").mkdir(parents=True)
        siblings = "0-1" if cpu < 2 else str(cpu)
        (cpu_dir / "topology" / "thread_siblings_list").write_text(
            f"{siblings}\n", encoding="utf-8"
        )
        (cpu_dir / "cpufreq").mkdir()
        (cpu_dir / "cpufreq" / "cpuinfo_max_freq").write_text(
            "4000000\n" if cpu < 2 else "3000000\n", encoding="utf-8"
        )
        if cpu == 0:
            (cpu_dir / "cpufreq" / "scaling_governor").write_text(
                "performance\n", encoding="utf-8"
            )
        cache = cpu_dir / "cache" / "index3"
        cache.mkdir(parents=True)
        (cache / "size").write_text("18432K\n", encoding="utf-8")

    node = sys_root / "devices" / "system" / "node"
    node.mkdir(parents=True)
    (node / "online").write_text("0\n", encoding="utf-8")
    return sys_root


def _cpuinfo(tmp_path: Path) -> Path:
    path = tmp_path / "cpuinfo"
    path.write_text("model name\t: Fake CPU\n", encoding="utf-8")
    return path


def test_detect_hybrid_groups(tmp_path: Path) -> None:
    machine = detect(
        tmp_path,
        sys_root=_fake_system(tmp_path),
        cpuinfo_path=_cpuinfo(tmp_path),
        hostname="MAGI-tp",
        spec_root="benchmark/cpu2017",
    )
    assert machine.machine_id == "magi_tp"
    assert machine.cpu_model == "Fake CPU"
    assert machine.numa_nodes == 1
    assert machine.l3_kib == 18432
    assert machine.governor == "performance"
    assert [group.name for group in machine.core_groups] == ["p", "e"]
    assert machine.core_groups[0].smt is True
    assert machine.core_groups[0].max_mhz == 4000
    assert machine.fingerprint


def test_detect_single_pmu(tmp_path: Path) -> None:
    machine = detect(
        tmp_path,
        sys_root=_fake_system(tmp_path, hybrid=False),
        cpuinfo_path=_cpuinfo(tmp_path),
        hostname="generic",
        spec_root="benchmark/cpu2017",
    )
    assert [(group.name, group.pmu) for group in machine.core_groups] == [
        ("all", "cpu")
    ]


def test_detect_cpu_pmu_without_cpus_file(tmp_path: Path) -> None:
    sys_root = _fake_system(tmp_path, hybrid=False)
    (sys_root / "bus/event_source/devices/cpu/cpus").unlink()
    (sys_root / "devices/system/cpu/online").write_text("0-3\n", encoding="utf-8")

    machine = detect(
        tmp_path,
        sys_root=sys_root,
        cpuinfo_path=_cpuinfo(tmp_path),
        hostname="MAGI-desktop",
        spec_root="benchmark/cpu2017",
    )
    assert machine.machine_id == "magi_desktop"
    assert [(group.name, group.cpus, group.pmu) for group in machine.core_groups] == [
        ("all", [0, 1, 2, 3], "cpu")
    ]


def test_render_round_trip(tmp_path: Path) -> None:
    import tomllib

    machine = detect(
        tmp_path,
        sys_root=_fake_system(tmp_path),
        cpuinfo_path=_cpuinfo(tmp_path),
        hostname="MAGI-tp",
        spec_root="benchmark/cpu2017",
    )
    rendered = render_toml(machine)
    reloaded = MachineConfig.model_validate(tomllib.loads(rendered))
    assert reloaded == machine


def test_write_and_collision_suffix(tmp_path: Path) -> None:
    first = detect(
        tmp_path,
        sys_root=_fake_system(tmp_path),
        cpuinfo_path=_cpuinfo(tmp_path),
        hostname="MAGI-tp",
        spec_root="benchmark/cpu2017",
    )
    path = write_machine(first, tmp_path)
    assert path.is_file()
    assert load_machine("magi_tp", tmp_path).fingerprint == first.fingerprint

    second = first.model_copy(update={"fingerprint": "0123456789abcdef"})
    machine_id, changed = unique_machine_id(
        tmp_path, first.machine_id, second.fingerprint
    )
    assert changed is True
    assert machine_id == "magi_tp-01234567"

    with pytest.raises(ValueError):
        write_machine(second, tmp_path)
