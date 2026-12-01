from __future__ import annotations

from perf_data.spec import label_for, run_dir


def test_label_comes_from_config() -> None:
    assert label_for("magi_tp", "gcc16_native_base") == "mytest-m64"


def test_run_dir_uses_zero_based_copy_index() -> None:
    path = run_dir("magi_tp", "gcc16_native_base", "505.mcf_r", "test")
    assert path.name == "run_base_test_mytest-m64.0000"
