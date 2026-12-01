"""Configuration models for machines, SPEC builds, event groups and profiles."""

from __future__ import annotations

import re
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .util import find_repo_root


class MachineConfig(BaseModel):
    """Hardware description and machine defaults."""

    model_config = ConfigDict(extra="forbid")

    schema_version: int = 1
    hostname: str
    cpu_model: str
    p_cores: list[int]
    e_cores: list[int]
    numa_nodes: int = 1
    l3_kib: int
    pmu_p: str
    pmu_e: str
    default_governor: str = "performance"
    spec_root: str

    @field_validator("p_cores", "e_cores")
    @classmethod
    def _cores_unique(cls, value: list[int]) -> list[int]:
        if len(set(value)) != len(value):
            raise ValueError("core list contains duplicates")
        return value

    @model_validator(mode="after")
    def _cores_disjoint(self) -> "MachineConfig":
        overlap = set(self.p_cores) & set(self.e_cores)
        if overlap:
            raise ValueError(f"P and E core sets overlap: {sorted(overlap)}")
        return self

    def cores_for_affinity(self, affinity: list[int]) -> tuple[list[int], list[int]]:
        """Return (p_cores, e_cores) touched by an affinity list."""

        return (
            [cpu for cpu in affinity if cpu in self.p_cores],
            [cpu for cpu in affinity if cpu in self.e_cores],
        )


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
    def _events_match_pmu(self) -> "EventGroup":
        if self.pmu not in ("software", "all"):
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
    def _thresholds_ordered(self) -> "ValidationSection":
        if self.warn_pct > self.valid_pct:
            raise ValueError("warn_pct must not exceed valid_pct")
        return self


class RunSection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    size: str
    tune: str = "base"
    copies: int = 1
    affinity: list[int]
    repeats: int = 3
    timeout_s: int = 300
    governor: str | None = None

    @field_validator("copies", "repeats")
    @classmethod
    def _positive(cls, value: int) -> int:
        if value < 1:
            raise ValueError("value must be >= 1")
        return value

    @model_validator(mode="after")
    def _copies_affinity_match(self) -> "RunSection":
        if self.copies > len(self.affinity):
            raise ValueError(
                f"copies={self.copies} needs at least {self.copies} affinity CPUs, "
                f"got {len(self.affinity)}"
            )
        return self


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

    schema_version: int = 1
    name: str
    run: RunSection
    perf: PerfSection
    validation: ValidationSection = Field(default_factory=ValidationSection)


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
