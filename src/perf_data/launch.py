"""Run several benchmark commands in parallel under one perf stat.

This module is a thin launcher. It exists so ``perf stat`` can sample the
aggregate of all SPECrate copies without adding a benchmark-specific shell
script. Each copy keeps its own stdout and stderr file.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    argv = argv or sys.argv
    if len(argv) < 3:
        print(
            "usage: python -m perf_data.launch JOBS.json RESULT.json", file=sys.stderr
        )
        return 2
    jobs_path = Path(argv[1])
    result_path = Path(argv[2])
    jobs = json.loads(jobs_path.read_text(encoding="utf-8"))
    processes: list[tuple[int, subprocess.Popen, list]] = []
    results: list[dict[str, int]] = []
    try:
        for index, job in enumerate(jobs):
            handles = _open_handles(job)
            process = subprocess.Popen(
                job["argv"],
                cwd=job["cwd"],
                stdin=handles[0],
                stdout=handles[1],
                stderr=handles[2],
            )
            processes.append((index, process, handles))
        for index, process, handles in processes:
            returncode = process.wait()
            _close_handles(handles)
            results.append({"index": index, "returncode": returncode})
    finally:
        for _, process, handles in processes:
            if process.poll() is None:
                process.terminate()
            _close_handles(handles)
        result_path.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    return max((item["returncode"] for item in results), default=0)


def _open_handles(job: dict) -> list:
    stdin = (
        Path(job["stdin"]).open("rb")  # noqa: SIM115 - closed by _close_handles
        if job.get("stdin")
        else subprocess.DEVNULL
    )
    stdout = _open(job.get("stdout"), job.get("stdout_append", False))
    if job.get("stderr_to_stdout"):
        stderr = subprocess.STDOUT
    else:
        stderr = _open(job.get("stderr"), job.get("stderr_append", False))
    return [stdin, stdout, stderr]


def _open(path: str | None, append: bool):
    if not path:
        return subprocess.DEVNULL
    return open(path, "ab" if append else "wb")


def _close_handles(handles: list) -> None:
    for handle in handles:
        if hasattr(handle, "close"):
            handle.close()


if __name__ == "__main__":
    raise SystemExit(main())
