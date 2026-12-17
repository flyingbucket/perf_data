import csv
import json
from pathlib import Path

import pytest

from perf_data.instruction_export import export_dataset
from perf_data.instruction_trace import CHANNELS, PERIOD, export_curve, intervals


def raw(path, channels, rows):
    with path.open("w") as stream:
        writer = csv.writer(stream)
        writer.writerow(
            ["record", "tid", "enabled", "running", "instructions", *channels]
        )
        writer.writerows(rows)
    return path


def test_per_task_intervals_include_child_and_final_tail_once(tmp_path):
    path = raw(
        tmp_path / "raw",
        ["branches"],
        [
            ("sample", 11, 1, 1, 100, 40),
            ("sample", 12, 1, 1, 100, 30),
            ("task_exit", 12, 2, 2, 110, 30),
            ("sample", 11, 2, 2, 200, 75),
            ("exit", 0, 5, 5, 316, 107),
        ],
    )
    assert [
        (r["instructions"], r["branches"]) for r in intervals(path, ["branches"])
    ] == [(100, 40), (100, 30), (10, 0), (100, 35), (6, 2)]


@pytest.mark.parametrize(
    ("rows", "error"),
    [
        ([("sample", 1, 1, 1, 100, 2)], "missing final"),
        ([("exit", 0, 2, 1, 100, 2)], "multiplexed"),
        ([("sample", 1, 1, 1, 100, 2), ("exit", 0, 2, 2, 150, 1)], "nonmonotonic"),
    ],
)
def test_invalid_group_is_never_reinterpreted_as_zero(tmp_path, rows, error):
    with pytest.raises(ValueError, match=error):
        list(intervals(raw(tmp_path / "raw", ["branches"], rows), ["branches"]))


def test_alignment_preserves_missing_and_real_zero(tmp_path):
    a = raw(
        tmp_path / "a",
        ["branches"],
        [("sample", 1, 1, 1, PERIOD, 10), ("exit", 0, 2, 2, PERIOD + 10, 12)],
    )
    b = raw(
        tmp_path / "b", list(CHANNELS[1:]), [("exit", 0, 1, 1, PERIOD, 0, 20, 10, 0)]
    )
    dest = tmp_path / "out"
    info = export_curve([(a, ["branches"]), (b, list(CHANNELS[1:]))], dest)
    assert not info["decodable"] and "unpaired" in info["reason"]
    with dest.open() as f:
        first, tail = csv.DictReader(f)
    assert first["branch_misses"] == "0" and tail["branch_misses"] == ""
    assert tail["instructions"] == "10" and tail["branches"] == "2"


def test_export_identity_and_repeat_collisions(tmp_path):
    inputs = []
    for host in ("a", "b"):
        base = tmp_path / host / "repeat-1"
        base.mkdir(parents=True)
        commands = [
            {"cwd": "/run", "argv": [f"{host}-perl", name], "stdin": None}
            for name in ("checkspam.pl", "diffmail.pl", "splitmail.pl")
        ]
        plan = {
            "machine": host,
            "size": "ref",
            "benchmark": "500.perlbench_r",
            "scope": "invocation",
            "core_group": "p",
            "frequency_ghz": "4.2",
            "commands": commands,
        }
        (base.parent / "plan.json").write_text(json.dumps(plan))
        for name in ["static.toml", "machine.toml"]:
            (base.parent / name).touch()
        items = []
        for i in range(3):
            src = (
                Path("scan")
                / host
                / "spec_2017/spec_2017_4.2ghz"
                / f"aligned_spec_500.perlbench_r_4.2GHz_phase{i}.csv"
            )
            (base / src).parent.mkdir(parents=True, exist_ok=True)
            (base / src).touch()
            items.append({"csv": str(src), "invocation": i, "decodable": True})
        coverage = base / "coverage.json"
        coverage.write_text(
            json.dumps(
                {
                    "plan": "../plan.json",
                    "repeat": 1,
                    "planned": 3,
                    "collected": 3,
                    "decodable": 3,
                    "groups": [],
                    "invocations": items,
                    "scan_root": "scan",
                }
            )
        )
        inputs.append(coverage)
    export_dataset(inputs, tmp_path / "out")
    doc = json.loads((tmp_path / "out/manifest.json").read_text())
    assert [row["pairs"] for row in doc["pair_counts"]] == [3, 3]
    with pytest.raises(ValueError, match="duplicate curve"):
        export_dataset([*inputs, inputs[0]], tmp_path / "duplicate")
    assert not (tmp_path / "duplicate").exists()


def test_collect_groups_incrementally_in_spec_order(tmp_path, local_pmu_machine):
    import shutil
    import sys

    from perf_data.cli import main
    from perf_data.config import load_machine, repo_root

    machine = load_machine(local_pmu_machine)
    core = machine.group_for_cpu(0)
    machines = tmp_path / "machines" / machine.machine_id
    shutil.copytree(repo_root() / "machines" / machine.machine_id, machines)
    (machines / "instruction.toml").write_text(
        f'[{core.name}]\nfrequency_ghz="1.0"\n[{core.name}.groups]\n'
        'branch=["branches","branch_misses"]\n'
        'cache=["l1_dcache_loads","l1_dcache_load_misses","dtlb_load_misses"]\n'
    )
    bench = "500.perlbench_r"
    install = tmp_path / "benchmark/cpu2017"
    prepared = install / "benchspec/CPU" / bench / "run/run_base_test_mytest-m64.0000"
    prepared.mkdir(parents=True)
    tool = install / "bin/specinvoke"
    tool.parent.mkdir()
    tool.write_text(
        "#!/bin/sh\ncat <<'PLAN'\n# Starting run for copy #0\n"
        f"{sys.executable} -c 'print(17)' > input2.txt\n"
        f"{sys.executable} -c 'import sys; assert int(sys.stdin.read()) == 17' < input2.txt\n"
        "specinvoke exit: rc=0\nPLAN\n"
    )
    tool.chmod(0o755)
    profile = "rate_single_test_generic" + (
        "_p" if machine.machine_id == "magi_tp" else ""
    )
    args = [
        "--root",
        str(tmp_path),
        "collect",
        "--machine",
        machine.machine_id,
        "--profile",
        profile,
        "--config",
        "gcc16_native_base",
        "--bench",
        bench,
        "--skip-correctness",
        "--repeat",
        "1",
    ]
    assert main([*args, "--group", "branch"]) == 0
    (coverage,) = (tmp_path / "data/instruction").rglob("coverage.json")
    original = json.loads(coverage.read_text())
    assert original["planned"] == 2 and original["collected"] == 0
    assert main([*args, "--check-complete"]) == 1
    assert main([*args, "--group", "cache"]) == 0
    final = json.loads(coverage.read_text())
    assert original["groups"][0] == final["groups"][0]
    assert final["collected"] == 2 and final["decodable"] == 0
    assert not (prepared / "input2.txt").exists()
    assert main([*args, "--check-complete"]) == 0
    assert main(args) == 0
    assert json.loads(coverage.read_text()) == final
