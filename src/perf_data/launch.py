"""Run SPEC copies under one perf stat.

Each SPEC copy may contain several commands that must run sequentially (for
example perlbench runs three scripts). Copies run in parallel. This module is a
thin launcher so ``perf stat`` can sample the aggregate without adding a
benchmark-specific shell script.
"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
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
    results: list[dict[str, int] | None] = [None] * len(jobs)

    def worker(index: int, job: dict) -> None:
        try:
            returncode = _run_copy(job)
        except Exception as exc:  # noqa: BLE001 - report and continue other copies
            print(f"launcher: copy {index} failed: {exc}", file=sys.stderr)
            returncode = 1
        results[index] = {"index": index, "returncode": returncode}

    threads = [
        threading.Thread(target=worker, args=(index, job), daemon=False)
        for index, job in enumerate(jobs)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    completed = [item for item in results if item is not None]
    result_path.write_text(json.dumps(completed, indent=2) + "\n", encoding="utf-8")
    return max((item["returncode"] for item in completed), default=0)


def _run_copy(job: dict) -> int:
    commands = job.get("commands") or [job]
    handles = _open_handles(job)
    returncode = 0
    try:
        for command in commands:
            stdin = _open_stdin(command)
            try:
                process = subprocess.Popen(
                    command["argv"],
                    cwd=command["cwd"],
                    stdin=stdin,
                    stdout=handles[1],
                    stderr=(
                        subprocess.STDOUT
                        if command.get("stderr_to_stdout")
                        else handles[2]
                    ),
                )
                returncode = process.wait()
            finally:
                _close(stdin)
            if returncode != 0:
                break
    finally:
        for handle in handles:
            _close(handle)
    return returncode


def _open_handles(job: dict) -> list:
    stdin = _open_stdin(job)
    stdout = _open(job.get("stdout"), job.get("stdout_append", False))
    if job.get("stderr_to_stdout"):
        stderr = subprocess.STDOUT
    else:
        stderr = _open(job.get("stderr"), job.get("stderr_append", False))
    return [stdin, stdout, stderr]


def _open_stdin(job: dict):
    path = job.get("stdin")
    if not path:
        return subprocess.DEVNULL
    return open(path, "rb")


def _open(path: str | None, append: bool):
    if not path:
        return subprocess.DEVNULL
    return open(path, "ab" if append else "wb")


def _close(handle) -> None:
    if hasattr(handle, "close"):
        handle.close()


if __name__ == "__main__":
    raise SystemExit(main())
