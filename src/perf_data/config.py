"""Configuration models for machines, SPEC builds, event groups and profiles."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .util import find_repo_root


class CoreGroup(BaseModel):
    """A set of CPUs with the same microarchitecture and PMU."""

    model_config = ConfigDict(extra="forbid")

    name: str
    role: Literal["performance", "efficiency", "standard"] = "standard"
    cpus: list[int] = Field(min_length=1)
    pmu: str = ""
    smt: bool | None = None
    max_mhz: int | None = None

    @field_validator("cpus")
    @classmethod
    def _cpus_unique(cls, value: list[int]) -> list[int]:
        if len(set(value)) != len(value):
            raise ValueError("core group contains duplicate CPUs")
        return sorted(value)


class MachineConfig(BaseModel):
    """Hardware description and machine defaults."""

    model_config = ConfigDict(extra="forbid")

    schema_version: int = 2
    machine_id: str = Field(min_length=1, pattern=r"^[A-Za-z0-9._-]+$")
    hostname: str
    cpu_model: str
    numa_nodes: int = 1
    l3_kib: int | None = None
    governor: str | None = None
    spec_root: str
    fingerprint: str = ""
    core_groups: list[CoreGroup] = Field(min_length=1)

    @model_validator(mode="after")
    def _groups_disjoint(self) -> MachineConfig:
        names = [group.name for group in self.core_groups]
        if len(set(names)) != len(names):
            raise ValueError(f"duplicate core group names: {names}")

        seen: dict[int, str] = {}
        for group in self.core_groups:
            for cpu in group.cpus:
                if cpu in seen:
                    raise ValueError(
                        f"CPU {cpu} appears in both {seen[cpu]!r} and {group.name!r}"
                    )
                seen[cpu] = group.name
        return self

    def all_cpus(self) -> list[int]:
        return sorted(cpu for group in self.core_groups for cpu in group.cpus)

    def group_for_cpu(self, cpu: int) -> CoreGroup | None:
        for group in self.core_groups:
            if cpu in group.cpus:
                return group
        return None

    def groups_for_affinity(self, affinity: list[int]) -> list[CoreGroup]:
        found: dict[str, CoreGroup] = {}
        for cpu in affinity:
            group = self.group_for_cpu(cpu)
            if group is not None:
                found[group.name] = group
        return list(found.values())

    def pmu_for_cpu(self, cpu: int) -> str | None:
        group = self.group_for_cpu(cpu)
        return group.pmu if group and group.pmu else None


class EventGroup(BaseModel):
    """A set of perf events collected in one execution."""

    model_config = ConfigDict(extra="forbid")

    schema_version: int = 1
    name: str
    pmu: str
    events: list[str] = Field(min_length=1)

    @field_validator("events")
    @classmethod
    def _events_unique(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("event list contains duplicates")
        return value

    @model_validator(mode="after")
    def _events_match_pmu(self) -> EventGroup:
        if self.pmu not in ("", "software", "all"):
            prefix = f"{self.pmu}/"
            for event in self.events:
                if not event.startswith(prefix):
                    raise ValueError(
                        f"event {event!r} in group {self.name!r} does not belong to PMU {self.pmu!r}"
                    )
        return self


class OutputMapping(BaseModel):
    """Map a SPEC reference output to a file produced by a run."""

    model_config = ConfigDict(extra="forbid")

    expected: str
    actual: str = "bench.stdout"


class ValidationSection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    valid_pct: float = 99.0
    warn_pct: float = 90.0
    outputs: list[OutputMapping] = Field(default_factory=list)

    @model_validator(mode="after")
    def _thresholds_ordered(self) -> ValidationSection:
        if self.warn_pct > self.valid_pct:
            raise ValueError("warn_pct must not exceed valid_pct")
        return self


WorkloadKind = Literal["rate", "speed"]
Parallelism = Literal["single", "multi"]


class WorkloadSection(BaseModel):
    """The SPEC workload shape: rate/speed crossed with single/multi.

    ``rate`` workloads run independent processes, so concurrency is the number
    of copies. ``speed`` workloads run one process with OpenMP threads, so
    concurrency is the number of threads.
    """

    model_config = ConfigDict(extra="forbid")

    kind: WorkloadKind
    parallel: Parallelism
    copies: int = 1
    threads: int = 1

    @field_validator("copies", "threads")
    @classmethod
    def _positive(cls, value: int) -> int:
        if value < 1:
            raise ValueError("value must be >= 1")
        return value

    @model_validator(mode="after")
    def _axes_match(self) -> WorkloadSection:
        if self.kind == "rate":
            if self.threads != 1:
                raise ValueError("rate workload uses copies; threads must be 1")
            expected = "single" if self.copies == 1 else "multi"
        else:
            if self.copies != 1:
                raise ValueError("speed workload uses threads; copies must be 1")
            expected = "single" if self.threads == 1 else "multi"
        if self.parallel != expected:
            raise ValueError(
                f"{self.kind} workload with copies={self.copies} "
                f"threads={self.threads} must use parallel={expected!r}"
            )
        return self

    @property
    def class_name(self) -> str:
        return f"{self.kind}_{self.parallel}"


class RunSection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    size: str
    tune: str = "base"
    affinity: list[int]
    repeats: int = 3
    timeout_s: int = 300
    governor: str | None = None

    @field_validator("repeats")
    @classmethod
    def _positive(cls, value: int) -> int:
        if value < 1:
            raise ValueError("value must be >= 1")
        return value


class PerfSection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    groups: list[str] = Field(min_length=1)
    interval_ms: int = 100

    @field_validator("interval_ms")
    @classmethod
    def _interval_positive(cls, value: int) -> int:
        if value < 1:
            raise ValueError("interval_ms must be >= 1")
        return value


class Profile(BaseModel):
    """One reproducible collection profile."""

    model_config = ConfigDict(extra="forbid")

    schema_version: int = 2
    name: str
    workload: WorkloadSection
    run: RunSection
    perf: PerfSection
    validation: ValidationSection = Field(default_factory=ValidationSection)

    @model_validator(mode="after")
    def _affinity_fits_workload(self) -> Profile:
        units = (
            self.workload.copies
            if self.workload.kind == "rate"
            else self.workload.threads
        )
        if units > len(self.run.affinity):
            raise ValueError(
                f"{self.workload.kind} workload needs {units} CPUs, "
                f"got affinity={len(self.run.affinity)}"
            )
        return self


class ConfigBundle(BaseModel):
    """Fully resolved configuration for a collection."""

    model_config = ConfigDict(extra="forbid")

    machine: MachineConfig
    profile: Profile
    events: dict[str, EventGroup]
    spec_config: str


def repo_root() -> Path:
    return find_repo_root()


def machine_dir(name: str, root: Path | None = None) -> Path:
    return (root or repo_root()) / "machines" / name


def load_machine(name: str, root: Path | None = None) -> MachineConfig:
    path = machine_dir(name, root) / "machine.toml"
    if not path.is_file():
        raise FileNotFoundError(f"machine config not found: {path}")
    return MachineConfig.model_validate(_load_toml(path))


def load_event_group(machine: str, group: str, root: Path | None = None) -> EventGroup:
    path = machine_dir(machine, root) / "events" / f"{group}.toml"
    if not path.is_file():
        raise FileNotFoundError(f"event group not found: {path}")
    return EventGroup.model_validate(_load_toml(path))


def load_profile(machine: str, profile: str, root: Path | None = None) -> Profile:
    path = machine_dir(machine, root) / "profiles" / f"{profile}.toml"
    if not path.is_file():
        raise FileNotFoundError(f"profile not found: {path}")
    return Profile.model_validate(_load_toml(path))


def spec_config_path(machine: str, config: str, root: Path | None = None) -> Path:
    path = machine_dir(machine, root) / "spec" / f"{config}.cfg"
    if not path.is_file():
        raise FileNotFoundError(f"SPEC config not found: {path}")
    return path


def load_bundle(
    machine: str,
    profile: str,
    spec_config: str,
    root: Path | None = None,
) -> ConfigBundle:
    machine_cfg = load_machine(machine, root)
    profile_cfg = load_profile(machine, profile, root)
    events = {
        name: load_event_group(machine, name, root) for name in profile_cfg.perf.groups
    }
    spec_config_path(machine, spec_config, root)
    return ConfigBundle(
        machine=machine_cfg,
        profile=profile_cfg,
        events=events,
        spec_config=spec_config,
    )


def benchmark_kind(bench: str) -> WorkloadKind | None:
    """Return the SPEC workload kind encoded in a benchmark name."""

    if bench.endswith("_r"):
        return "rate"
    if bench.endswith("_s"):
        return "speed"
    return None


def workload_class(kind: str | None, parallel: str | None) -> str | None:
    if kind and parallel:
        return f"{kind}_{parallel}"
    return None


def spec_label(cfg_path: Path) -> str:
    """Derive the SPEC label suffix from the compile config.

    SPEC builds the label as ``<label>-m<bits>``. Both values come from the
    config file, so no per-machine label field is needed.
    """

    text = cfg_path.read_text(encoding="utf-8", errors="replace")
    label = re.search(r"^%\s*define\s+label\s+(\S+)", text, re.MULTILINE)
    if not label:
        raise ValueError(f"no %define label in {cfg_path}")
    bits = re.search(r"^%\s*define\s+bits\s+(\d+)", text, re.MULTILINE)
    if not bits:
        raise ValueError(f"no %define bits in {cfg_path}")
    return f"{label.group(1)}-m{bits.group(1)}"


def _load_toml(path: Path) -> dict:
    import tomllib

    with path.open("rb") as handle:
        return tomllib.load(handle)
