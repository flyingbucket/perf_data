"""SPEC CPU integration: runcpu actions and specinvoke parsing."""

from __future__ import annotations

import re
import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .config import MachineConfig, benchmark_kind, spec_config_path, spec_label


class SpecError(RuntimeError):
    """Raised when a SPEC action fails or its plan cannot be parsed."""


@dataclass(frozen=True)
class CommandResult:
    argv: list[str]
    cwd: Path
    returncode: int
    stdout: str
    stderr: str

    @property
    def tail(self) -> str:
        """Return the last useful lines of combined output."""

        lines = [
            line for line in (self.stdout + self.stderr).splitlines() if line.strip()
        ]
        return "\n".join(lines[-12:])


@dataclass(frozen=True)
class SpecCommand:
    """One benchmark invocation parsed from specinvoke output."""

    argv: list[str]
    cwd: Path
    raw: str
    stdin: Path | None = None
    stdout: Path | None = None
    stderr: Path | None = None
    stderr_append: bool = False
    stdout_append: bool = False
    stderr_to_stdout: bool = False
    copy: int = 0

    def with_outputs(self, stdout: Path, stderr: Path) -> SpecCommand:
        return SpecCommand(
            argv=list(self.argv),
            cwd=self.cwd,
            raw=self.raw,
            stdin=self.stdin,
            stdout=stdout,
            stderr=stderr,
            stderr_append=False,
            stdout_append=False,
            stderr_to_stdout=False,
            copy=self.copy,
        )


_REDIRECT = re.compile(r"^(2?>>?|<)(.+)$")


def spec_root(machine: MachineConfig) -> Path:
    return Path(machine.spec_root).resolve()


def _tool(root: Path, name: str) -> Path:
    path = root / "bin" / name
    if not path.is_file():
        raise FileNotFoundError(f"SPEC tool not found: {path}")
    return path


def _runcpu_argv(
    machine_name: str,
    config: str,
    action: str,
    bench: str,
    size: str,
    tune: str,
    copies: int,
    threads: int,
    repository: Path | None = None,
) -> tuple[list[str], Path]:
    cfg = spec_config_path(machine_name, config, repository).resolve()
    root = spec_root_for(machine_name, repository)
    argv = [
        str(_tool(root, "runcpu")),
        f"--config={cfg}",
        f"--action={action}",
        f"--tune={tune}",
        f"--size={size}",
    ]
    kind = benchmark_kind(bench)
    if kind == "speed":
        argv.append(f"--threads={threads}")
    else:
        argv.append(f"--copies={copies}")
    argv.append(bench)
    return argv, root


def spec_root_for(machine_name: str, root: Path | None = None) -> Path:
    from .config import load_machine, repo_root

    machine = load_machine(machine_name, root or repo_root())
    return ((root or repo_root()) / machine.spec_root).resolve()


def _run(argv: list[str], cwd: Path) -> CommandResult:
    try:
        completed = subprocess.run(
            argv,
            cwd=cwd,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        raise SpecError(f"cannot start {argv[0]}: {exc}") from exc
    return CommandResult(
        argv=argv,
        cwd=cwd,
        returncode=completed.returncode,
        stdout=completed.stdout,
        stderr=completed.stderr,
    )


def run_action(
    machine_name: str,
    config: str,
    action: str,
    bench: str,
    size: str,
    tune: str = "base",
    copies: int = 1,
    threads: int = 1,
    repository: Path | None = None,
) -> CommandResult:
    """Run a runcpu action and raise on failure."""

    argv, cwd = _runcpu_argv(
        machine_name, config, action, bench, size, tune, copies, threads, repository
    )
    result = _run(argv, cwd)
    if result.returncode != 0:
        raise SpecError(
            f"runcpu --action={action} failed with rc={result.returncode}\n{result.tail}"
        )
    return result


def build(
    machine_name: str,
    config: str,
    bench: str,
    size: str,
    tune: str = "base",
    copies: int = 1,
    threads: int = 1,
) -> CommandResult:
    return run_action(machine_name, config, "build", bench, size, tune, copies, threads)


def prepare(
    machine_name: str,
    config: str,
    bench: str,
    size: str,
    tune: str = "base",
    copies: int = 1,
    threads: int = 1,
) -> CommandResult:
    return run_action(
        machine_name, config, "runsetup", bench, size, tune, copies, threads
    )


def label_for(machine_name: str, config: str, repository: Path | None = None) -> str:
    return spec_label(spec_config_path(machine_name, config, repository))


def run_size(size: str, bench: str) -> str:
    """Map the requested size to the run mode used by runcpu."""

    if size == "ref":
        kind = benchmark_kind(bench)
        if kind == "rate":
            return "refrate"
        if kind == "speed":
            return "refspeed"
    return size


def run_dir(
    machine_name: str,
    config: str,
    bench: str,
    size: str,
    tune: str = "base",
    copy_index: int = 0,
    repository: Path | None = None,
) -> Path:
    root = spec_root_for(machine_name, repository)
    label = label_for(machine_name, config, repository)
    mode = run_size(size, bench)
    return (
        root
        / "benchspec"
        / "CPU"
        / bench
        / "run"
        / f"run_{tune}_{mode}_{label}.{copy_index:04d}"
    )


def find_run_dir(
    machine_name: str,
    config: str,
    bench: str,
    size: str,
    tune: str = "base",
    repository: Path | None = None,
) -> Path:
    """Find the prepared run directory, preferring copy zero.

    ``runcpu --copies=N`` writes ``.0000`` through ``.000N-1``. The control
    file in copy zero lists every copy, so it is the stable entry point.
    """

    expected = run_dir(machine_name, config, bench, size, tune, repository=repository)
    if expected.is_dir():
        return expected
    root = spec_root_for(machine_name, repository)
    label = label_for(machine_name, config, repository)
    mode = run_size(size, bench)
    pattern = f"run_{tune}_{mode}_{label}.*"
    candidates = sorted((root / "benchspec" / "CPU" / bench / "run").glob(pattern))
    if not candidates:
        raise FileNotFoundError(
            f"no run directory for {bench} size={size} tune={tune} label={label} "
            f"under {root / 'benchspec' / 'CPU' / bench / 'run'}; run prepare first"
        )
    return candidates[0]


def invoke(
    run_dir_path: Path,
    machine_name: str,
    control: str | None = None,
    repository: Path | None = None,
) -> list[SpecCommand]:
    """Run specinvoke -n -n in a run directory and parse the plan."""

    root = spec_root_for(machine_name, repository)
    argv = [str(_tool(root, "specinvoke")), "-n", "-n"]
    if control is not None:
        argv.extend(["-f", control])
    result = _run(argv, run_dir_path)
    if result.returncode != 0:
        raise SpecError(
            f"specinvoke failed with rc={result.returncode} in {run_dir_path}\n{result.tail}"
        )
    commands = parse_specinvoke(result.stdout, run_dir_path)
    if not commands:
        raise SpecError(f"specinvoke produced no commands in {run_dir_path}")
    return commands


def parse_specinvoke(text: str, base_cwd: Path) -> list[SpecCommand]:
    """Parse specinvoke -n -n output into concrete commands.

    Only lines after a ``# Starting run for copy`` marker are considered, so the
    environment dump printed by ``-n -n`` cannot be mistaken for commands.
    """

    commands: list[SpecCommand] = []
    current_cwd = base_cwd
    current_copy = 0
    in_runs = False
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("#"):
            if "Starting run for copy" in line:
                in_runs = True
                match = re.search(r"copy\s*#(\d+)", line)
                if match:
                    current_copy = int(match.group(1))
            continue
        if not in_runs:
            continue
        if line.startswith("specinvoke exit:"):
            break
        if line.startswith("cd "):
            target = _strip_quotes(line[3:].strip())
            path = Path(target)
            current_cwd = path if path.is_absolute() else (base_cwd / path)
            current_cwd = current_cwd.resolve()
            continue
        commands.append(_parse_command(line, current_cwd, current_copy))
    return commands


def _strip_quotes(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        return value[1:-1]
    return value


def _parse_command(line: str, cwd: Path, copy: int = 0) -> SpecCommand:
    tokens = shlex.split(line)
    argv: list[str] = []
    stdin = stdout = stderr = None
    stdout_append = stderr_append = False
    stderr_to_stdout = False

    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token == "2>&1":
            stderr = None
            stderr_append = False
            stderr_to_stdout = True
            index += 1
            continue
        if token in (">", ">>", "2>", "2>>", "<"):
            if index + 1 >= len(tokens):
                raise SpecError(f"dangling redirection in specinvoke line: {line!r}")
            target = tokens[index + 1]
            if token == "<":
                stdin = _resolve(cwd, target)
            elif token.startswith("2"):
                stderr = _resolve(cwd, target)
                stderr_append = token == "2>>"
            else:
                stdout = _resolve(cwd, target)
                stdout_append = token == ">>"
            index += 2
            continue
        match = _REDIRECT.match(token)
        if match:
            operator, target = match.group(1), match.group(2)
            if not target:
                raise SpecError(f"dangling redirection in specinvoke line: {line!r}")
            if operator == "<":
                stdin = _resolve(cwd, target)
            elif operator.startswith("2"):
                stderr = _resolve(cwd, target)
                stderr_append = operator == "2>>"
            else:
                stdout = _resolve(cwd, target)
                stdout_append = operator == ">>"
            index += 1
            continue
        argv.append(token)
        index += 1

    if not argv:
        raise SpecError(f"no executable in specinvoke line: {line!r}")
    return SpecCommand(
        argv=argv,
        cwd=cwd,
        raw=line,
        stdin=stdin,
        stdout=stdout,
        stderr=stderr,
        stderr_append=stderr_append,
        stdout_append=stdout_append,
        stderr_to_stdout=stderr_to_stdout,
        copy=copy,
    )


def _resolve(cwd: Path, target: str) -> Path:
    path = Path(target)
    return path if path.is_absolute() else (cwd / path).resolve()
