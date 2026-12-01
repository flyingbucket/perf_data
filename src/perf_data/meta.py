"""Run metadata assembly: software, SPEC and hash context."""

from __future__ import annotations

import os
import platform
import re
import subprocess
from pathlib import Path

from .config import EventGroup, MachineConfig, Profile, spec_config_path, spec_label
from .util import sha256_file, sha256_json

SCHEMA_VERSION = 1


def software_state() -> dict[str, object]:
    governor = _read_text(
        "/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor"
    ).strip()
    no_turbo = _read_text("/sys/devices/system/cpu/intel_pstate/no_turbo").strip()
    boost = _read_text("/sys/devices/system/cpu/cpufreq/boost").strip()
    smt = _read_text("/sys/devices/system/cpu/smt/active").strip()
    return {
        "kernel_version": platform.release(),
        "perf_version": _command_version(["perf", "--version"]),
        "perf_event_paranoid": _read_text(
            "/proc/sys/kernel/perf_event_paranoid"
        ).strip(),
        "governor": governor or None,
        "turbo": _turbo_state(no_turbo, boost),
        "smt": {"1": "on", "0": "off"}.get(smt, smt or None),
        "python_version": platform.python_version(),
    }


def spec_context(
    machine_name: str,
    config: str,
    bench: str,
    size: str,
    tune: str,
    machine: MachineConfig,
) -> dict[str, object]:
    cfg_path = spec_config_path(machine_name, config)
    text = cfg_path.read_text(encoding="utf-8", errors="replace")
    version = _read_text(Path(machine.spec_root) / "version.txt").strip() or None
    return {
        "suite": "SPEC CPU2017",
        "version": version,
        "config_name": config,
        "config_path": str(cfg_path),
        "label": spec_label(cfg_path),
        "compiler": "gcc",
        "compiler_version": _command_version(["gcc", "--version"]),
        "flags": _spec_flags(text),
        "benchmark": bench,
        "size": size,
        "tune": tune,
    }


def run_hashes(
    command_argv: list[str],
    command_cwd: Path,
    machine_name: str,
    config: str,
    profile: Profile,
    group: EventGroup,
    profile_path: Path,
    machine: MachineConfig,
) -> dict[str, str | None]:
    binary = _resolve_executable(command_argv[0], command_cwd)
    inputs = [
        _resolve_existing(token, command_cwd)
        for token in command_argv[1:]
        if not token.startswith("-")
    ]
    input_hash = None
    for candidate in inputs:
        if candidate is not None and candidate.is_file():
            input_hash = sha256_file(candidate)
            break
    return {
        "binary_sha256": sha256_file(binary) if binary and binary.is_file() else None,
        "input_sha256": input_hash,
        "spec_config_sha256": sha256_file(spec_config_path(machine_name, config)),
        "event_group_sha256": sha256_json(group.model_dump()),
        "profile_sha256": sha256_file(profile_path),
        "machine_sha256": sha256_json(machine.model_dump()),
    }


def machine_context(machine: MachineConfig) -> dict[str, object]:
    return machine.model_dump()


def experiment_key(
    machine: str,
    config: str,
    bench: str,
    size: str,
    profile: str,
    batch_id: str,
    repeat: int,
) -> str:
    return f"{machine}/{config}/{bench}/{size}/{profile}/{batch_id}/r{repeat:02d}"


def _turbo_state(no_turbo: str, boost: str) -> str | None:
    if no_turbo in ("0", "1"):
        return "on" if no_turbo == "0" else "off"
    if boost in ("0", "1"):
        return "on" if boost == "1" else "off"
    return None


def _command_version(argv: list[str]) -> str | None:
    try:
        completed = subprocess.run(
            argv, capture_output=True, text=True, check=False, timeout=10
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    first = (completed.stdout or completed.stderr).splitlines()
    return first[0].strip() if first else None


def _read_text(path: Path | str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _spec_flags(text: str) -> list[str]:
    flags: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("%define") and not stripped.startswith("%   define"):
            continue
        match = re.search(r"define\s+(\S+)\s+(.*)$", stripped)
        if not match:
            continue
        name, value = match.group(1), match.group(2).strip()
        if name.upper() in {
            "COPTIMIZE",
            "CFLAGS",
            "CXXOPTIMIZE",
            "FOPTIMIZE",
            "FFLAGS",
            "LDFLAGS",
        }:
            flags.append(f"{name}={value}")
    return flags


def _resolve_executable(value: str, cwd: Path) -> Path | None:
    path = Path(value)
    if not path.is_absolute():
        path = cwd / path
    return path.resolve()


def _resolve_existing(value: str, cwd: Path) -> Path | None:
    path = Path(value)
    if not path.is_absolute():
        path = cwd / path
    return path.resolve() if path.exists() else None


def env_subset() -> dict[str, str]:
    keys = [
        "PATH",
        "LANG",
        "LC_ALL",
        "OMP_NUM_THREADS",
        "GOMP_CPU_AFFINITY",
        "KMP_AFFINITY",
        "SPEC",
    ]
    return {key: os.environ[key] for key in keys if key in os.environ}
