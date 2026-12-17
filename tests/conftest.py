"""Machine-specific PMU selection for real hardware integration tests."""

import socket

import pytest

from perf_data.config import load_machine, repo_root


@pytest.fixture
def local_pmu_machine():
    for config in sorted((repo_root() / "machines").glob("*/machine.toml")):
        machine = load_machine(config.parent.name)
        if machine.hostname.casefold() == socket.gethostname().casefold():
            return machine.machine_id
    pytest.skip("real PMU collection needs a configured local machine")
