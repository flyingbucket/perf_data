"""System background sampling from /proc, sysfs and hwmon."""

from __future__ import annotations

import csv
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from .util import monotonic_raw_ns

SCHEMA_VERSION = 1


@dataclass
class SystemSampler:
    """Sample CPU, memory, frequency, thermal and RAPL state in a thread."""

    interval_ms: int
    cpus: list[int]
    output: Path
    _rows: list[tuple[int, str, float | int | None, str]] = field(default_factory=list)
    _stop: threading.Event = field(default_factory=threading.Event)
    _thread: threading.Thread | None = None
    _last_cpu: dict[str, tuple[int, ...]] | None = None

    def start(self) -> None:
        self._thread = threading.Thread(
            target=self._loop, name="system-sampler", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
        self.write()

    def _loop(self) -> None:
        interval = self.interval_ms / 1000.0
        next_at = time.monotonic()
        while not self._stop.is_set():
            self.sample()
            next_at += interval
            delay = next_at - time.monotonic()
            if delay > 0:
                self._stop.wait(delay)
            else:
                next_at = time.monotonic()

    def sample(self) -> None:
        timestamp = monotonic_raw_ns()
        for metric, (value, unit) in self._read_all().items():
            self._rows.append((timestamp, metric, value, unit))

    def _read_all(self) -> dict[str, tuple[float | int | None, str]]:
        values: dict[str, tuple[float | int | None, str]] = {}
        values.update(self._read_cpu())
        values.update(self._read_meminfo())
        values.update(self._read_loadavg())
        values.update(self._read_freq())
        values.update(self._read_thermal())
        values.update(self._read_rapl())
        return values

    def _read_cpu(self) -> dict[str, tuple[float | None, str]]:
        fields = _read_text("/proc/stat").splitlines()[0].split()
        if not fields or fields[0] != "cpu":
            return {}
        current = tuple(int(value) for value in fields[1:8])
        result: dict[str, tuple[float | None, str]] = {}
        if self._last_cpu is not None:
            deltas = [
                now - before
                for now, before in zip(current, self._last_cpu["cpu"], strict=True)
            ]
            total = sum(deltas)
            if total > 0:
                names = ["user", "nice", "system", "idle", "iowait", "irq", "softirq"]
                for name, delta in zip(names, deltas, strict=True):
                    result[f"cpu.{name}"] = (round(delta * 100.0 / total, 3), "pct")
        self._last_cpu = {"cpu": current}
        return result

    def _read_meminfo(self) -> dict[str, tuple[int, str]]:
        wanted = {
            "MemTotal": "mem.total",
            "MemAvailable": "mem.available",
            "MemFree": "mem.free",
            "SwapTotal": "mem.swap_total",
            "SwapFree": "mem.swap_free",
        }
        result: dict[str, tuple[int, str]] = {}
        for line in _read_text("/proc/meminfo").splitlines():
            parts = line.split()
            if len(parts) < 2:
                continue
            name = parts[0].rstrip(":")
            if name in wanted:
                result[wanted[name]] = (int(parts[1]), "KiB")
        total = result.get("mem.total", (0, "KiB"))[0]
        available = result.get("mem.available", (0, "KiB"))[0]
        if total:
            result["mem.used"] = (total - available, "KiB")
            result["mem.used_pct"] = (
                round((total - available) * 100.0 / total, 3),
                "pct",
            )
        return result

    def _read_loadavg(self) -> dict[str, tuple[float, str]]:
        parts = _read_text("/proc/loadavg").split()
        if len(parts) < 3:
            return {}
        return {
            "loadavg.1": (float(parts[0]), "load"),
            "loadavg.5": (float(parts[1]), "load"),
            "loadavg.15": (float(parts[2]), "load"),
        }

    def _read_freq(self) -> dict[str, tuple[int, str]]:
        result: dict[str, tuple[int, str]] = {}
        for cpu in self.cpus:
            path = Path(f"/sys/devices/system/cpu/cpu{cpu}/cpufreq/scaling_cur_freq")
            text = _read_text(path, default="").strip()
            if text.isdigit():
                result[f"freq.cpu{cpu}_mhz"] = (int(text) // 1000, "MHz")
        return result

    def _read_thermal(self) -> dict[str, tuple[float, str]]:
        result: dict[str, tuple[float, str]] = {}
        for zone in sorted(Path("/sys/class/thermal").glob("thermal_zone*")):
            name = _read_text(zone / "type", default="").strip() or zone.name
            raw = _read_text(zone / "temp", default="").strip()
            if raw.lstrip("-").isdigit():
                result[f"thermal.{name}_c"] = (int(raw) / 1000.0, "C")
        return result

    def _read_rapl(self) -> dict[str, tuple[int, str]]:
        result: dict[str, tuple[int, str]] = {}
        for domain in sorted(Path("/sys/class/powercap").glob("intel-rapl:*")):
            if not (domain / "name").is_file():
                continue
            name = (
                _read_text(domain / "name", default="").strip() or domain.name
            ).replace(" ", "_")
            raw = _read_text(domain / "energy_uj", default="").strip()
            if raw.isdigit():
                result[f"rapl.{name}_uj"] = (int(raw), "uJ")
        return result

    def write(self) -> None:
        self.output.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.output.with_suffix(self.output.suffix + ".tmp")
        with temporary.open("w", encoding="utf-8", newline="") as handle:
            handle.write("schema_version,timestamp_mono_ns,metric,value,unit\n")
            writer = csv.writer(handle)
            for timestamp, metric, value, unit in self._rows:
                writer.writerow(
                    [
                        SCHEMA_VERSION,
                        timestamp,
                        metric,
                        "" if value is None else value,
                        unit,
                    ]
                )
        temporary.replace(self.output)


def _read_text(path: Path | str, default: str = "") -> str:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return default
