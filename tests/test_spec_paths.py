from __future__ import annotations

from perf_data.collect import _reference_path
from perf_data.config import load_bundle
from perf_data.spec import label_for, run_dir


def test_label_comes_from_config() -> None:
    assert label_for("magi_tp", "gcc16_native_base") == "mytest-m64"


def test_run_dir_uses_zero_based_copy_index() -> None:
    path = run_dir("magi_tp", "gcc16_native_base", "505.mcf_r", "test")
    assert path.name == "run_base_test_mytest-m64.0000"


def test_run_dir_maps_ref_to_refrate_for_rate() -> None:
    path = run_dir("magi_tp", "gcc16_native_base", "505.mcf_r", "ref")
    assert path.name == "run_base_refrate_mytest-m64.0000"


def test_run_dir_maps_ref_to_refspeed_for_speed() -> None:
    path = run_dir("magi_tp", "gcc16_native_base", "605.mcf_s", "ref")
    assert path.name == "run_base_refspeed_mytest-m64.0000"


def test_reference_path_maps_ref_to_refrate() -> None:
    bundle = load_bundle("magi_desktop", "rate_single_ref", "gcc16_native_base")
    path = _reference_path(bundle, "505.mcf_r", bundle.profile, "mcf.out")
    assert path.parts[-4:-1] == ("data", "refrate", "output")


def test_reference_path_maps_ref_to_refspeed() -> None:
    bundle = load_bundle("magi_desktop", "speed_multi_ref", "gcc16_native_base")
    path = _reference_path(bundle, "605.mcf_s", bundle.profile, "mcf.out")
    assert path.parts[-4:-1] == ("data", "refspeed", "output")
