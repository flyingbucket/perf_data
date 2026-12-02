from __future__ import annotations

import shutil
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest

from perf_data.collect import CollectOptions
from perf_data.config import CoreGroup, MachineConfig
from perf_data.static import (
    _run_dmidecode,
    detect_static,
    ensure_static,
    write_static,
)


def _machine() -> MachineConfig:
    return MachineConfig(
        machine_id="fake",
        hostname="fake-host",
        cpu_model="Fake CPU",
        numa_nodes=1,
        l3_kib=16384,
        spec_root="benchmark/cpu2017",
        fingerprint="0123456789abcdef",
        core_groups=[
            CoreGroup(name="all", role="standard", cpus=[0, 1, 2, 3], pmu="cpu")
        ],
    )


def _add_cache(
    sys_root: Path,
    *,
    cpu: int,
    level: int,
    size: str,
    shared: str,
    cache_type: str = "Unified",
    ways: int = 16,
    line: int = 64,
) -> None:
    cache_root = sys_root / "devices" / "system" / "cpu" / f"cpu{cpu}" / "cache"
    indexes = [
        int(path.name[5:])
        for path in cache_root.glob("index*")
        if path.name[5:].isdigit()
    ]
    index = max(indexes, default=-1) + 1
    directory = cache_root / f"index{index}"
    directory.mkdir(parents=True)
    for name, value in {
        "level": str(level),
        "type": cache_type,
        "size": size,
        "ways_of_associativity": str(ways),
        "coherency_line_size": str(line),
        "shared_cpu_list": shared,
    }.items():
        (directory / name).write_text(f"{value}\n", encoding="utf-8")


def _fake_static_system(tmp_path: Path) -> Path:
    sys_root = tmp_path / "sys"
    cpu_base = sys_root / "devices" / "system" / "cpu"
    cpu_base.mkdir(parents=True, exist_ok=True)
    (cpu_base / "online").write_text("0-3\n", encoding="utf-8")
    for cpu in range(4):
        core_id = cpu // 2
        siblings = "0-1" if cpu < 2 else "2-3"
        topology = cpu_base / f"cpu{cpu}" / "topology"
        topology.mkdir(parents=True, exist_ok=True)
        (topology / "thread_siblings_list").write_text(siblings + "\n", encoding="utf-8")
        (topology / "core_id").write_text(f"{core_id}\n", encoding="utf-8")
        (topology / "physical_package_id").write_text("0\n", encoding="utf-8")
        cpufreq = cpu_base / f"cpu{cpu}" / "cpufreq"
        cpufreq.mkdir(exist_ok=True)
        max_freq = "4000000" if cpu < 2 else "3000000"
        (cpufreq / "cpuinfo_max_freq").write_text(max_freq + "\n", encoding="utf-8")
        (cpufreq / "cpuinfo_min_freq").write_text("400000\n", encoding="utf-8")
        _add_cache(
            sys_root,
            cpu=cpu,
            level=1,
            cache_type="Data",
            size="32K",
            shared=siblings,
            ways=8,
        )
        _add_cache(
            sys_root,
            cpu=cpu,
            level=1,
            cache_type="Instruction",
            size="32K",
            shared=siblings,
            ways=8,
        )
        _add_cache(
            sys_root, cpu=cpu, level=2, size="1024K", shared=siblings, ways=16
        )
        _add_cache(
            sys_root, cpu=cpu, level=3, size="16384K", shared="0-3", ways=16
        )

    node = sys_root / "devices" / "system" / "node" / "node0"
    node.mkdir(parents=True, exist_ok=True)
    (node / "meminfo").write_text("Node 0 MemTotal: 16000000 kB\n", encoding="utf-8")
    (node / "cpulist").write_text("0-3\n", encoding="utf-8")
    (node / "distance").write_text("10\n", encoding="utf-8")

    dmi = sys_root / "class" / "dmi" / "id"
    dmi.mkdir(parents=True, exist_ok=True)
    for name, value in {
        "sys_vendor": "Fake Vendor",
        "product_name": "Fake Product",
        "board_name": "Fake Board",
        "bios_version": "1.0",
        "bios_date": "01/01/2026",
    }.items():
        (dmi / name).write_text(value + "\n", encoding="utf-8")
    return sys_root


def _fake_cpuinfo(tmp_path: Path) -> Path:
    path = tmp_path / "cpuinfo"
    path.write_text(
        """\
processor\t: 0
vendor_id\t: AuthenticAMD
cpu family\t: 25
model\t\t: 117
model name\t: Fake CPU
stepping\t: 2
microcode\t: 0xa705208
flags\t\t: fpu vme avx2 sha_ni
""",
        encoding="utf-8",
    )
    return path


def _fake_meminfo(tmp_path: Path) -> Path:
    path = tmp_path / "meminfo"
    path.write_text(
        """\
MemTotal:       16000000 kB
SwapTotal:       2000000 kB
HugePages_Total:       4
Hugepagesize:       2048 kB
""",
        encoding="utf-8",
    )
    return path


def test_detect_static_cpu_cache_memory(tmp_path: Path) -> None:
    machine = _machine()
    data = detect_static(
        machine,
        sys_root=_fake_static_system(tmp_path),
        cpuinfo_path=_fake_cpuinfo(tmp_path),
        meminfo_path=_fake_meminfo(tmp_path),
    )
    assert data["machine_id"] == "fake"
    assert data["fingerprint"] == machine.fingerprint
    assert data["cpu"]["vendor"] == "AuthenticAMD"
    assert data["cpu"]["family"] == 25
    assert data["cpu"]["model_id"] == 117
    assert data["cpu"]["stepping"] == 2
    assert data["cpu"]["microcode"] == "0xa705208"
    assert data["cpu"]["logical_cpus"] == 4
    assert data["cpu"]["physical_cores"] == 2
    assert data["cpu"]["sockets"] == 1
    assert data["cpu"]["threads_per_core"] == 2
    assert data["cpu"]["max_mhz"] == 4000
    assert data["cpu"]["min_mhz"] == 400
    assert data["cpu"]["flags"] == ["fpu", "vme", "avx2", "sha_ni"]
    assert data["cpu"]["cores"] == [
        {"package_id": 0, "core_id": 0, "cpus": [0, 1]},
        {"package_id": 0, "core_id": 1, "cpus": [2, 3]},
    ]
    assert data["caches"][0]["level"] == 1
    assert data["caches"][0]["type"] == "data"
    assert data["caches"][0]["size_kib"] == 32
    assert data["caches"][0]["shared_cpu_list"] == "0-1"
    assert data["caches"][0]["instances"] == 2
    assert next(
        cache["instances"] for cache in data["caches"] if cache["level"] == 3
    ) == 1
    assert data["memory"]["total_kib"] == 16_000_000
    assert data["memory"]["swap_total_kib"] == 2_000_000
    assert data["memory"]["hugepages_total"] == 4
    assert data["memory"]["hugepage_kib"] == 2048
    assert data["memory"]["numa"] == [
        {
            "node": 0,
            "total_kib": 16_000_000,
            "cpus": "0-3",
            "distance": [10],
        }
    ]
    assert data["platform"]["sys_vendor"] == "Fake Vendor"
    assert data["platform"]["product_name"] == "Fake Product"
    assert data["platform"]["board_name"] == "Fake Board"
    assert data["platform"]["bios_version"] == "1.0"


def test_detect_static_tolerates_missing_sysfs(tmp_path: Path) -> None:
    sys_root = _fake_static_system(tmp_path)
    for cache_dir in (sys_root / "devices/system/cpu").glob("cpu*/cache"):
        shutil.rmtree(cache_dir)
    shutil.rmtree(sys_root / "devices/system/node")

    data = detect_static(
        _machine(),
        sys_root=sys_root,
        cpuinfo_path=_fake_cpuinfo(tmp_path),
        meminfo_path=_fake_meminfo(tmp_path),
    )
    assert data["caches"] == []
    assert data["memory"]["numa"] == []


def test_detect_static_keeps_hybrid_cache_geometries(tmp_path: Path) -> None:
    sys_root = _fake_static_system(tmp_path)
    _add_cache(sys_root, cpu=2, level=2, size="2M", shared="2,3")
    data = detect_static(
        _machine(),
        sys_root=sys_root,
        cpuinfo_path=_fake_cpuinfo(tmp_path),
        meminfo_path=_fake_meminfo(tmp_path),
    )
    assert {
        cache["size_kib"] for cache in data["caches"] if cache["level"] == 2
    } == {1024, 2048}


def test_static_toml_round_trip_and_idempotence(tmp_path: Path) -> None:
    machine = _machine()
    path = write_static(
        machine,
        tmp_path,
        sys_root=_fake_static_system(tmp_path),
        cpuinfo_path=_fake_cpuinfo(tmp_path),
        meminfo_path=_fake_meminfo(tmp_path),
    )
    assert path == tmp_path / "data/raw/fake/static.toml"
    loaded = tomllib.loads(path.read_text(encoding="utf-8"))
    assert loaded["schema_version"] == 1
    assert loaded["fingerprint"] == machine.fingerprint
    assert loaded["cpu"]["logical_cpus"] == 4
    assert loaded["cpu"]["cores"][0]["cpus"] == [0, 1]
    assert loaded["caches"][0]["size_kib"] == 32
    assert loaded["memory"]["numa"][0]["node"] == 0
    assert "timestamp_mono_ns" not in path.read_text(encoding="utf-8")
    assert (
        ensure_static(
            machine,
            "fake",
            tmp_path,
            sys_root=_fake_static_system(tmp_path),
            cpuinfo_path=_fake_cpuinfo(tmp_path),
            meminfo_path=_fake_meminfo(tmp_path),
        )
        is None
    )
    changed = machine.model_copy(update={"fingerprint": "different"})
    assert (
        ensure_static(
            changed,
            "fake",
            tmp_path,
            sys_root=_fake_static_system(tmp_path),
            cpuinfo_path=_fake_cpuinfo(tmp_path),
            meminfo_path=_fake_meminfo(tmp_path),
        )
        == path
    )
    assert (
        tomllib.loads(path.read_text(encoding="utf-8"))["fingerprint"] == "different"
    )


DMI_SAMPLE = """\
Memory Device
\tSize: No Module Installed
\tForm Factor: Unknown
\tLocator: DIMMA1
\tBank Locator: P0 CHANNEL A
\tType: Unknown
\tType Detail: Unknown

Memory Device
\tSize: 16 GiB
\tForm Factor: DIMM
\tLocator: DIMMB1
\tBank Locator: P0 CHANNEL B
\tType: DDR5
\tType Detail: Synchronous Unbuffered (Unregistered)
\tSpeed: 4800 MT/s
\tConfigured Memory Speed: 6000 MT/s
\tManufacturer: Unknown
\tPart Number: CL40-48-48 D5-6000
\tRank: 1
\tData Width: 64 bits
\tTotal Width: 64 bits
\tMemory Technology: DRAM
"""

DMI_NO_CHANNEL = """\
Memory Device
\tSize: 16 GiB
\tForm Factor: DIMM
\tLocator: DIMM 0
\tBank Locator: Not Specified
\tType: DDR5
\tSpeed: 4800 MT/s
\tConfigured Memory Speed: 4800 MT/s
"""


def test_dmi_memory_and_bandwidth(monkeypatch) -> None:
    monkeypatch.setattr("perf_data.static._run_dmidecode", lambda: DMI_SAMPLE)
    data = detect_static(_machine(), dmi=True)
    assert data["dmi"]["available"] is True
    assert len(data["dmi"]["dimms"]) == 1
    dimm = data["dmi"]["dimms"][0]
    assert dimm["locator"] == "DIMMB1"
    assert dimm["type"] == "DDR5"
    assert dimm["size_kib"] == 16 * 1024 * 1024
    assert dimm["speed_mts"] == 4800
    assert dimm["configured_speed_mts"] == 6000
    assert data["memory"]["channels"] == 1
    assert data["memory"]["theoretical_bandwidth_mbps"] == 48_000


def test_dmi_memory_channels_override_without_locators(monkeypatch) -> None:
    monkeypatch.setattr("perf_data.static._run_dmidecode", lambda: DMI_NO_CHANNEL)
    data = detect_static(_machine(), dmi=True, memory_channels=2)
    assert data["memory"]["channels"] == 2
    assert data["memory"]["theoretical_bandwidth_mbps"] == 76_800


def test_dmi_unavailable_keeps_snapshot(monkeypatch) -> None:
    monkeypatch.setattr("perf_data.static._run_dmidecode", lambda: None)
    data = detect_static(_machine(), dmi=True)
    assert data["dmi"]["available"] is False
    assert "dimms" not in data["dmi"]
    assert "memory" in data


def test_run_dmidecode_retries_with_sudo(monkeypatch) -> None:
    calls: list[list[str]] = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        if argv[0] == "dmidecode":
            return SimpleNamespace(returncode=1, stdout="", stderr="permission denied")
        return SimpleNamespace(returncode=0, stdout=DMI_SAMPLE, stderr="")

    monkeypatch.setattr("perf_data.static.os.geteuid", lambda: 1000)
    monkeypatch.setattr("perf_data.static.subprocess.run", fake_run)

    assert _run_dmidecode() == DMI_SAMPLE
    assert calls == [
        ["dmidecode", "-t", "memory"],
        ["sudo", "dmidecode", "-t", "memory"],
    ]


def test_run_dmidecode_skips_sudo_when_root(monkeypatch) -> None:
    calls: list[list[str]] = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout=DMI_SAMPLE, stderr="")

    monkeypatch.setattr("perf_data.static.os.geteuid", lambda: 0)
    monkeypatch.setattr("perf_data.static.subprocess.run", fake_run)

    assert _run_dmidecode() == DMI_SAMPLE
    assert calls == [["dmidecode", "-t", "memory"]]


def _options(tmp_path: Path, *, dry_run: bool) -> CollectOptions:
    return CollectOptions(
        machine="fake",
        profile="profile",
        config="config",
        bench="bench",
        dry_run=dry_run,
        root=tmp_path,
    )


def _patch_collect_pipeline(monkeypatch, tmp_path: Path) -> None:
    import perf_data.collect as collect_module

    bundle = collect_module.load_bundle("fake", "profile", "config", tmp_path)
    monkeypatch.setattr(collect_module, "load_bundle", lambda *a, **k: bundle)
    monkeypatch.setattr(collect_module, "_select_groups", lambda *a, **k: [])
    monkeypatch.setattr(collect_module, "_check_affinity", lambda *a, **k: None)
    monkeypatch.setattr(collect_module, "find_run_dir", lambda *a, **k: tmp_path)
    monkeypatch.setattr(collect_module, "invoke", lambda *a, **k: [])
    monkeypatch.setattr(collect_module, "_check_commands", lambda *a, **k: [])
    monkeypatch.setattr(collect_module, "_plan", lambda *a, **k: [])
    monkeypatch.setattr(collect_module, "_print_plan", lambda *a, **k: None)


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


def test_collect_skips_static_on_dry_run(tmp_path: Path, monkeypatch) -> None:
    import perf_data.collect as collect_module

    _write_fake_bundle(tmp_path)
    calls = []
    monkeypatch.setattr(
        collect_module, "ensure_static", lambda *a, **k: calls.append(a)
    )
    _patch_collect_pipeline(monkeypatch, tmp_path)
    collect_module.collect(_options(tmp_path, dry_run=True))
    assert calls == []


def test_collect_writes_static_before_runs(tmp_path: Path, monkeypatch) -> None:
    import perf_data.collect as collect_module

    _write_fake_bundle(tmp_path)
    calls = []
    monkeypatch.setattr(
        collect_module, "ensure_static", lambda *a, **k: calls.append(a)
    )
    _patch_collect_pipeline(monkeypatch, tmp_path)

    class StopAfterStatic(RuntimeError):
        pass

    monkeypatch.setattr(
        collect_module,
        "_correctness_check",
        lambda *a, **k: (_ for _ in ()).throw(StopAfterStatic()),
    )
    with pytest.raises(StopAfterStatic):
        collect_module.collect(_options(tmp_path, dry_run=False))
    assert len(calls) == 1
