"""Command line entry point for perf-data."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import spec
from .collect import CollectError, CollectOptions, collect, validate_existing
from .config import repo_root, spec_config_path
from .index import build_index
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
        if args.command == "collect":
            return _collect(args)
        if args.command == "validate":
            return _validate(args)
        if args.command == "index":
            return _index(args)
    except (CollectError, spec.SpecError, FileNotFoundError, ValueError) as exc:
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

    for name, help_text in (("build", "compile a benchmark"), ("prepare", "prepare a SPEC run directory")):
        action = sub.add_parser(name, help=help_text)
        _spec_arguments(action)

    collect_parser = sub.add_parser("collect", help="collect perf stat time series")
    collect_parser.add_argument("--machine", required=True)
    collect_parser.add_argument("--profile", required=True)
    collect_parser.add_argument("--config", required=True)
    collect_parser.add_argument("--bench", required=True)
    collect_parser.add_argument("--repeat", type=int, default=None, help="override profile repeats")
    collect_parser.add_argument(
        "--group",
        action="append",
        default=None,
        help="event group to collect; repeatable or comma-separated",
    )
    collect_parser.add_argument("--dry-run", action="store_true", help="print the plan only")
    collect_parser.add_argument("--keep-going", action="store_true", help="continue after invalid runs")
    collect_parser.add_argument(
        "--skip-correctness",
        action="store_true",
        help="skip the no-perf correctness run",
    )

    validate_parser = sub.add_parser("validate", help="re-validate an existing run")
    validate_parser.add_argument("--run-id", required=True)

    sub.add_parser("index", help="rebuild data/index.parquet")
    return parser


def _spec_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--machine", required=True)
    parser.add_argument("--config", required=True)
    parser.add_argument("--bench", required=True)
    parser.add_argument("--size", default="test")
    parser.add_argument("--tune", default="base")
    parser.add_argument("--copies", type=int, default=1)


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
    )
    log_dir = (
        root
        / "data"
        / "prepared"
        / args.machine
        / args.config
        / args.bench
        / args.size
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
    print(f"{action} ok: {args.bench} size={args.size} tune={args.tune}")
    print(f"log: {log_path}")
    if action == "runsetup":
        run_dir = spec.find_run_dir(
            args.machine, args.config, args.bench, args.size, args.copies
        )
        print(f"run dir: {run_dir}")
        for command in spec.invoke(run_dir, args.machine):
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
        root=root,
    )
    summaries = collect(options)
    if args.dry_run:
        return 0
    for summary in summaries:
        flags = f" flags={','.join(summary.flags)}" if summary.flags else ""
        print(
            f"{summary.status:7s} {summary.run_id} "
            f"{summary.duration_s:.2f}s{flags}"
        )
    return 0 if all(summary.status != "invalid" for summary in summaries) else 1


def _validate(args: argparse.Namespace) -> int:
    summary = validate_existing(args.run_id, args.root or repo_root())
    flags = f" flags={','.join(summary.flags)}" if summary.flags else ""
    print(f"{summary.status:7s} {summary.run_id}{flags}")
    return 0 if summary.status != "invalid" else 1


def _index(args: argparse.Namespace) -> int:
    output, count = build_index(args.root or repo_root())
    print(f"wrote {output} ({count} runs)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
