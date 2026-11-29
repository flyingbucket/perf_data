from __future__ import annotations

import time
from pathlib import Path

from perf_data.system import SystemSampler


def test_sampler_writes_long_csv(tmp_path: Path) -> None:
    output = tmp_path / "system.csv"
    sampler = SystemSampler(interval_ms=100, cpus=[0], output=output)
    sampler.sample()
    time.sleep(0.06)
    sampler.sample()
    sampler.write()

    lines = output.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "schema_version,timestamp_mono_ns,metric,value,unit"
    assert len(lines) > 1
    metrics = {line.split(",")[2] for line in lines[1:]}
    assert "mem.total" in metrics
    assert "loadavg.1" in metrics
    assert any(metric.startswith("cpu.") for metric in metrics)
