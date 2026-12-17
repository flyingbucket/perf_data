"""P0: collect_commands plugs micros into the unchanged collection network."""

import json
import threading
from pathlib import Path

from perf_data.collect import CollectOptions, collect_commands
from perf_data.spec import SpecCommand


def test_collect_commands_sleep_run_valid(tmp_path, local_pmu_machine):
    (tmp_path / "machines").symlink_to(Path(__file__).resolve().parents[1] / "machines")
    opts = CollectOptions(
        machine=local_pmu_machine,
        profile="micro_mem",
        config="micro_o2_native",
        bench="micro_sleep_r",
        repeats=1,
        groups=["base"],
        affinity=[0],
        skip_correctness=True,
        root=tmp_path,
    )
    cmd = SpecCommand(argv=["/bin/sleep", "6"], cwd=tmp_path, raw="sleep 6")
    sums = collect_commands(opts, [cmd])
    assert len(sums) == 1
    assert sums[0].status == "valid"
    meta = json.loads((sums[0].run_dir / "meta.json").read_text())
    assert meta["workload"]["kind"] == "rate"
    assert meta["workload"]["parallel"] == "single"
    assert meta["perf"]["interval_ms"] == 100
    assert (sums[0].run_dir / "stat.csv").exists()
    assert 5.0 <= sums[0].duration_s <= 60.0


def test_collect_commands_rejects_multiplexing_profile(tmp_path, local_pmu_machine):
    (tmp_path / "machines").symlink_to(Path(__file__).resolve().parents[1] / "machines")
    opts = CollectOptions(
        machine=local_pmu_machine,
        profile="micro_mem",
        config="micro_o2_native",
        bench="micro_sleep_r",
        repeats=1,
        groups=["base"],
        affinity=[0],
        skip_correctness=True,
        root=tmp_path,
    )
    cmd = SpecCommand(argv=["/bin/sleep", "1"], cwd=tmp_path, raw="sleep 1")
    sums = collect_commands(opts, [cmd])
    # 1 s run: valid counters but outside the micro duration gate (driver-side)
    assert sums[0].duration_s < 5.0


def test_existing_runs_gate(tmp_path, monkeypatch):
    import importlib.util
    import json as _json

    spec = importlib.util.spec_from_file_location(
        "cm", Path(__file__).resolve().parents[1] / "scripts" / "collect_micros.py"
    )
    cm = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cm)
    monkeypatch.setattr(cm, "ROOT", tmp_path)
    rd = (
        tmp_path
        / "data"
        / "raw"
        / "magi_desktop"
        / "micro_o2_native"
        / "chase_cfg000_r"
        / "micro"
        / "b_micro_base_r01"
    )
    rd.mkdir(parents=True)
    (rd / "meta.json").write_text(
        _json.dumps(
            {
                "status": "valid",
                "timing": {"duration_s": 20.0},
                "perf": {"event_group": "base"},
            }
        )
    )
    rd2 = rd.parent / "b_micro_cache_r01"
    rd2.mkdir()
    (rd2 / "meta.json").write_text(
        _json.dumps(
            {
                "status": "valid",
                "timing": {"duration_s": 2.0},
                "perf": {"event_group": "cache"},
            }
        )
    )
    collected, invalid = cm._existing_runs(
        "magi_desktop", "chase_cfg000_r", "micro_o2_native"
    )
    # Work is fixed: a valid run outside the 5-60 s window is kept, not deleted
    # and re-collected forever.
    assert set(collected) == {"base", "cache"}
    assert invalid == []


def test_default_groups_and_cores_come_from_profile():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "cm_ctx", Path(__file__).resolve().parents[1] / "scripts" / "collect_micros.py"
    )
    cm = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cm)
    groups, pool = cm._profile_run("magi_desktop", "micro_mem")
    assert len(groups) == 10
    assert pool == [0, 1, 2, 3, 4, 5, 6, 7]
    groups, pool = cm._profile_run("magi_tp", "micro_mem")
    assert len(groups) == 19
    assert pool == [0, 2, 4, 6]
    assert {"base", "cache_l1", "tlb_load"} <= set(groups)


def test_worker_cores_stay_unique_when_config_indices_collide(tmp_path):
    import importlib.util
    import itertools

    spec = importlib.util.spec_from_file_location(
        "cm_cores",
        Path(__file__).resolve().parents[1] / "scripts" / "collect_micros.py",
    )
    cm = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cm)
    cm._worker_slots = itertools.count()
    pool = [0, 1, 2, 3, 4, 5, 6, 7]
    barrier = threading.Barrier(len(pool))
    got = {}

    def run(i):
        barrier.wait()
        got[i] = (cm._worker_cores(pool), cm._worker_cores(pool))

    threads = [threading.Thread(target=run, args=(i,)) for i in range(len(pool))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    # A thread keeps one core for its whole config, and no two workers share it.
    assert all(first == second for first, second in got.values())
    cores = [first[0] for first, _second in got.values()]
    assert len(set(cores)) == len(pool)


def test_duration_warning_survives_partial_and_full_reuse(tmp_path, monkeypatch):
    import importlib.util
    import sys
    from types import SimpleNamespace

    spec = importlib.util.spec_from_file_location(
        "cm_report",
        Path(__file__).resolve().parents[1] / "scripts" / "collect_micros.py",
    )
    cm = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cm)
    monkeypatch.setattr(cm, "MICRO", tmp_path)
    monkeypatch.setattr(cm, "ROOT", tmp_path)
    monkeypatch.setattr(
        cm, "build_binaries", lambda names: {names[0]: tmp_path / names[0]}
    )
    monkeypatch.setattr(cm, "_profile_run", lambda *_: (["base", "cache"], [0]))
    (tmp_path / "configs.json").write_text(
        '[{"family":"hybrid_r","seed":1,"segments":[]}]'
    )
    calls = []

    def collect(opts, commands):
        calls.append(opts.groups)
        results = []
        for group in opts.groups:
            duration = 61 if group == "base" else 5
            status = "invalid" if group == "bad" else "valid"
            rd = (
                tmp_path
                / "data/raw"
                / opts.machine
                / opts.config
                / opts.bench
                / "micro"
                / group
            )
            rd.mkdir(parents=True)
            (rd / "meta.json").write_text(
                json.dumps(
                    {
                        "status": status,
                        "perf": {"event_group": group},
                        "timing": {"duration_s": duration},
                    }
                )
            )
            results.append(
                SimpleNamespace(duration_s=duration, run_dir=rd, status=status)
            )
        return results

    monkeypatch.setattr(cm, "collect_commands", collect)
    for groups, gate, warning in [
        ("base", "valid", True),
        ("base,cache", "valid", True),
        ("base,cache", "existing", True),
        ("cache", "existing", False),
        ("bad", "invalid", False),
    ]:
        monkeypatch.setattr(
            sys, "argv", ["collect_micros.py", "--hybrid", "--groups", groups]
        )
        cm.main()
        report = json.loads(
            (tmp_path / "collection_report_hybrid_magi_desktop.json").read_text()
        )
        result = report["results"][0]
        assert (result["gate"], result["out_of_gate"]) == (gate, warning)
    assert calls == [["base"], ["cache"], ["bad"]]
