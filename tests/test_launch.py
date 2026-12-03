from __future__ import annotations

import json

from perf_data.launch import main


def test_commands_in_one_copy_run_sequentially(tmp_path) -> None:
    order = tmp_path / "order.txt"
    jobs = [
        {
            "cwd": str(tmp_path),
            "stdout": str(tmp_path / "stdout.txt"),
            "stderr": str(tmp_path / "stderr.txt"),
            "commands": [
                {
                    "argv": [
                        "/bin/sh",
                        "-c",
                        'printf "one\\n" >> "$1"',
                        "sh",
                        str(order),
                    ],
                    "cwd": str(tmp_path),
                },
                {
                    "argv": [
                        "/bin/sh",
                        "-c",
                        'printf "two\\n" >> "$1"',
                        "sh",
                        str(order),
                    ],
                    "cwd": str(tmp_path),
                },
            ],
        }
    ]
    jobs_path = tmp_path / "jobs.json"
    result_path = tmp_path / "result.json"
    jobs_path.write_text(json.dumps(jobs), encoding="utf-8")

    assert main(["launch", str(jobs_path), str(result_path)]) == 0
    assert order.read_text(encoding="utf-8").splitlines() == ["one", "two"]
    assert json.loads(result_path.read_text(encoding="utf-8")) == [
        {"index": 0, "returncode": 0}
    ]


def test_failed_command_stops_copy(tmp_path) -> None:
    marker = tmp_path / "marker.txt"
    jobs = [
        {
            "cwd": str(tmp_path),
            "stdout": str(tmp_path / "stdout.txt"),
            "stderr": str(tmp_path / "stderr.txt"),
            "commands": [
                {"argv": ["/bin/false"], "cwd": str(tmp_path)},
                {
                    "argv": [
                        "/bin/sh",
                        "-c",
                        'printf "ran\\n" > "$1"',
                        "sh",
                        str(marker),
                    ],
                    "cwd": str(tmp_path),
                },
            ],
        }
    ]
    jobs_path = tmp_path / "jobs.json"
    result_path = tmp_path / "result.json"
    jobs_path.write_text(json.dumps(jobs), encoding="utf-8")

    assert main(["launch", str(jobs_path), str(result_path)]) == 1
    assert not marker.exists()
    assert json.loads(result_path.read_text(encoding="utf-8")) == [
        {"index": 0, "returncode": 1}
    ]
