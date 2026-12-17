"""Command line entry point for perf-data."""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

from . import spec
from .collect import (
    CollectError,
    CollectOptions,
    collect,
    parse_affinity,
    validate_existing,
)
from .config import repo_root, spec_config_path
from .index import build_index
from .summary import build_summary
from .util import utc_now


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 2
    try:
        if args.command == "build":
            return _run_action(args, "build")
        if args.command == "prepare":
            return _run_action(args, "runsetup")
        if args.command in {"collect", "collect-stat"}:
            return _collect(args)
        if args.command == "export-instructions":
            from .instruction_export import export_dataset

            export_dataset(args.coverage, args.output)
            return 0
        if args.command == "validate":
            return _validate(args)
        if args.command == "index":
            return _index(args)
        if args.command == "summary":
            return _summary(args)
        if args.command == "list":
            return _list(args)
        if args.command == "detect-machine":
            return _detect_machine(args)
    except (
        CollectError,
        spec.SpecError,
        OSError,
        subprocess.SubprocessError,
        ValueError,
    ) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    parser.error(f"unknown command: {args.command}")
    return 2


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="perf-data",
        description="Collect reproducible HPC performance counter datasets.",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=None,
        help="repository root (default: auto-detect)",
    )
    sub = parser.add_subparsers(dest="command")

    for name, help_text in (
        ("build", "compile a benchmark"),
        ("prepare", "prepare a SPEC run directory"),
    ):
        action = sub.add_parser(name, help=help_text)
        _spec_arguments(action)

    collect_parser = sub.add_parser(
        "collect", help="collect SPEC retired-instruction blocks"
    )
    collect_parser.add_argument(
        "--frequency-ghz", help="experiment frequency label, e.g. 4.2"
    )
    collect_parser.add_argument(
        "--force", action="store_true", help="record a fresh attempt"
    )
    collect_parser.add_argument(
        "--check-complete",
        action="store_true",
        help="check reusable instruction traces",
    )
    legacy = sub.add_parser(
        "collect-stat", help="legacy wall-clock perf stat collector"
    )
    legacy.add_argument(
        "--with-system",
        action="store_true",
        help="sample system background state into system.csv",
    )
    collect_parser.set_defaults(with_system=False)
    for collector in (collect_parser, legacy):
        _collect_arguments(collector)

    export = sub.add_parser(
        "export-instructions", help="publish selected instruction runs for perf_pred"
    )
    export.add_argument(
        "--output", type=Path, required=True, help="new dataset directory"
    )
    export.add_argument(
        "coverage", nargs="+", type=Path, help="coverage.json files for one SPEC size"
    )

    validate_parser = sub.add_parser("validate", help="re-validate an existing run")
    validate_parser.add_argument("--run-id", required=True)

    sub.add_parser("index", help="rebuild data/index.parquet")
    sub.add_parser("summary", help="rebuild data/summary.parquet from repeats")

    detect_parser = sub.add_parser(
        "detect-machine", help="detect local hardware and print machine.toml"
    )
    detect_parser.add_argument(
        "--name", default=None, help="machine directory name (default: from hostname)"
    )
    detect_parser.add_argument(
        "--spec-root",
        default=None,
        help="SPEC install path (default: $SPEC or benchmark/cpu2017)",
    )
    detect_parser.add_argument(
        "--write", action="store_true", help="write machine.toml"
    )
    detect_parser.add_argument(
        "--force", action="store_true", help="overwrite a different machine config"
    )
    detect_parser.add_argument(
        "--static", action="store_true", help="write data/raw/<machine>/static.toml"
    )
    detect_parser.add_argument(
        "--dmi",
        action="store_true",
        help="read DIMM details with dmidecode (may require root)",
    )
    detect_parser.add_argument(
        "--memory-channels",
        type=int,
        default=None,
        help="populate memory channel count for the bandwidth estimate",
    )

    list_parser = sub.add_parser("list", help="query the run index")
    list_parser.add_argument("--benchmark")
    list_parser.add_argument("--profile")
    list_parser.add_argument("--group")
    list_parser.add_argument("--status")
    list_parser.add_argument("--batch")
    return parser


def _collect_arguments(collect_parser: argparse.ArgumentParser) -> None:
    collect_parser.add_argument("--machine", required=True)
    collect_parser.add_argument("--profile", required=True)
    collect_parser.add_argument("--config", required=True)
    collect_parser.add_argument("--bench", required=True)
    collect_parser.add_argument(
        "--repeat", type=int, default=None, help="override profile repeats"
    )
    collect_parser.add_argument(
        "--group",
        action="append",
        default=None,
        help="event group to collect; repeatable or comma-separated",
    )
    collect_parser.add_argument(
        "--dry-run", action="store_true", help="print the plan only"
    )
    collect_parser.add_argument(
        "--keep-going", action="store_true", help="continue after invalid runs"
    )
    collect_parser.add_argument(
        "--skip-correctness",
        action="store_true",
        help="skip SPEC output checks",
    )
    collect_parser.add_argument(
        "--affinity",
        default=None,
        help="usable CPU pool for this benchmark's runs, e.g. 0,2,4-6",
    )


def _spec_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--machine", required=True)
    parser.add_argument("--config", required=True)
    parser.add_argument("--bench", required=True)
    parser.add_argument("--size", default="test")
    parser.add_argument("--tune", default="base")
    parser.add_argument("--copies", type=int, default=1)
    parser.add_argument("--threads", type=int, default=1)


def _run_action(args: argparse.Namespace, action: str) -> int:
    root = args.root or repo_root()
    spec_config_path(args.machine, args.config, root)
    result = spec.run_action(
        args.machine,
        args.config,
        action,
        args.bench,
        args.size,
        args.tune,
        args.copies,
        args.threads,
        repository=root,
    )
    log_dir = (
        root / "data" / "prepared" / args.machine / args.config / args.bench / args.size
    )
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"{action}.log"
    log_path.write_text(
        "\n".join(
            [
                f"timestamp: {utc_now()}",
                f"argv: {result.argv}",
                f"cwd: {result.cwd}",
                f"returncode: {result.returncode}",
                "",
                "== stdout ==",
                result.stdout,
                "== stderr ==",
                result.stderr,
            ]
        ),
        encoding="utf-8",
    )
    print(
        f"{action} ok: {args.bench} size={args.size} tune={args.tune} "
        f"copies={args.copies} threads={args.threads}"
    )
    print(f"log: {log_path}")
    if action == "runsetup":
        run_dir = spec.find_run_dir(
            args.machine, args.config, args.bench, args.size, args.tune, repository=root
        )
        print(f"run dir: {run_dir}")
        for command in spec.invoke(run_dir, args.machine, repository=root):
            print(f"argv: {command.argv}")
            print(f"cwd:  {command.cwd}")
    return 0


def _collect(args: argparse.Namespace) -> int:
    root = args.root or repo_root()
    groups = None
    if args.group:
        groups = [name for item in args.group for name in item.split(",") if name]
    options = CollectOptions(
        machine=args.machine,
        profile=args.profile,
        config=args.config,
        bench=args.bench,
        repeats=args.repeat,
        groups=groups,
        dry_run=args.dry_run,
        keep_going=args.keep_going,
        skip_correctness=args.skip_correctness,
        with_system=args.with_system,
        affinity=parse_affinity(args.affinity) if args.affinity is not None else None,
        root=root,
    )
    if args.command == "collect":
        from .instruction import collect_instructions

        return collect_instructions(
            options,
            frequency=args.frequency_ghz,
            force=args.force,
            check_only=args.check_complete,
        )
    summaries = collect(options)
    if args.dry_run:
        return 0
    for summary in summaries:
        flags = f" flags={','.join(summary.flags)}" if summary.flags else ""
        print(f"{summary.status:7s} {summary.run_id} {summary.duration_s:.2f}s{flags}")
    return 0 if all(summary.status != "invalid" for summary in summaries) else 1


def _validate(args: argparse.Namespace) -> int:
    summary = validate_existing(args.run_id, args.root or repo_root())
    flags = f" flags={','.join(summary.flags)}" if summary.flags else ""
    print(f"{summary.status:7s} {summary.run_id}{flags}")
    return 0 if summary.status != "invalid" else 1


def _detect_machine(args: argparse.Namespace) -> int:
    from .detect import detect, render_toml, unique_machine_id, write_machine
    from .static import write_static

    root = args.root or repo_root()
    machine = detect(root, name=args.name, spec_root=args.spec_root)
    if not args.write and not args.static:
        sys.stdout.write(render_toml(machine))
        return 0

    if args.name is None and not args.force:
        machine_id, changed = unique_machine_id(
            root, machine.machine_id, machine.fingerprint
        )
        if changed:
            machine = machine.model_copy(update={"machine_id": machine_id})
            print(
                f"hostname collision: writing to machine id {machine_id}",
                file=sys.stderr,
            )

    if args.write:
        path = write_machine(machine, root, force=args.force)
        print(f"wrote {path}")

    if args.static:
        static_file = write_static(
            machine,
            root,
            dmi=args.dmi,
            memory_channels=args.memory_channels,
        )
        print(f"wrote {static_file}")
    return 0


def _index(args: argparse.Namespace) -> int:
    output, count = build_index(args.root or repo_root())
    print(f"wrote {output} ({count} runs)")
    return 0


def _summary(args: argparse.Namespace) -> int:
    import polars as pl

    output, count = build_summary(args.root or repo_root())
    print(f"wrote {output} ({count} groups)")
    if count:
        frame = pl.read_parquet(output)
        columns = [
            "benchmark",
            "workload_class",
            "copies",
            "threads",
            "profile",
            "event_group",
            "batch_id",
            "runs",
            "valid_runs",
            "mean_ipc",
            "mean_branch_miss_rate",
            "mean_l1_miss_rate",
            "mean_duration_s",
        ]
        print(frame.select(columns))
    return 0


def _list(args: argparse.Namespace) -> int:
    import polars as pl

    path = (args.root or repo_root()) / "data" / "index.parquet"
    if not path.is_file():
        print(
            f"error: index not found: {path}; run perf-data index first",
            file=sys.stderr,
        )
        return 2
    frame = pl.read_parquet(path)
    filters = {
        "benchmark": args.benchmark,
        "profile": args.profile,
        "event_group": args.group,
        "status": args.status,
        "batch_id": args.batch,
    }
    for column, value in filters.items():
        if value is not None:
            frame = frame.filter(pl.col(column) == value)
    columns = [
        "run_id",
        "benchmark",
        "workload_class",
        "copies",
        "threads",
        "profile",
        "event_group",
        "batch_id",
        "repeat",
        "status",
        "ipc",
        "branch_miss_rate",
        "l1_miss_rate",
        "duration_s",
        "enabled_min_pct",
    ]
    print(frame.select(columns))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
