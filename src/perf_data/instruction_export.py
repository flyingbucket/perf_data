"""Publish selected instruction runs as a perf_pred input tree for one SPEC size."""

from __future__ import annotations

from collections import defaultdict
from itertools import permutations
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory

from .util import read_json, sha256_file, write_json


def _identity(plan, index):
    command = plan["commands"][index]
    cwd = Path(command["cwd"])

    def portable(arg):
        path = Path(arg)
        return str(path.relative_to(cwd)) if path.is_relative_to(cwd) else arg

    return (
        plan["benchmark"],
        plan["size"],
        plan["scope"],
        index,
        tuple(portable(arg) for arg in command["argv"][1:]),
        portable(command["stdin"]) if command["stdin"] else None,
    )


def export_dataset(inputs: list[Path], destination: Path):
    """Take explicit repeats/plans so a later retry cannot silently replace a curve."""
    destination = destination.resolve()
    if destination.exists():
        raise ValueError(f"export destination exists: {destination}")
    if not inputs:
        raise ValueError("select at least one coverage.json")
    destination.parent.mkdir(parents=True, exist_ok=True)
    conditions = defaultdict(set)
    records = []
    keys = set()
    sizes = set()
    with TemporaryDirectory(dir=destination.parent) as tmp:
        staging = Path(tmp) / "dataset"
        staging.mkdir()
        for coverage in inputs:
            base = coverage.resolve().parent
            report = read_json(coverage)
            plan_file = (base / report["plan"]).resolve()
            plan = read_json(plan_file)
            sizes.add(plan["size"])
            if len(sizes) != 1:
                raise ValueError("export each SPEC size to a separate dataset")
            machine = plan["machine"]
            for filename in ("static.toml", "machine.toml"):
                source = plan_file.parent / filename
                target = staging / "machines" / machine / filename
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists() and sha256_file(target) != sha256_file(source):
                    raise ValueError(f"inconsistent {machine} {filename}")
                copyfile(source, target)
            record = {
                "plan": plan,
                "repeat": report["repeat"],
                "coverage_source": str(coverage.resolve()),
                "planned": report["planned"],
                "collected": report["collected"],
                "decodable": report["decodable"],
                "groups": report["groups"],
                "invocations": [],
            }
            records.append(record)
            condition = (machine, plan["core_group"], plan["frequency_ghz"])
            identities = conditions[condition]
            for item in report["invocations"]:
                index = item["invocation"]
                key = (*condition, plan["benchmark"], index)
                if key in keys:
                    raise ValueError(
                        f"duplicate curve {key}; select one plan and repeat"
                    )
                keys.add(key)
                row = dict(item)
                record["invocations"].append(row)
                row.pop("csv", None)
                if not item["decodable"]:
                    continue
                src = base / item["csv"]
                rel = src.relative_to(base / report["scan_root"])
                path = staging / "curves" / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                copyfile(src, path)
                row["csv"] = str(path.relative_to(staging))
                identities.add(_identity(plan, index))
        pairs = [
            {
                "source": src,
                "target": dst,
                "pairs": len(conditions[src] & conditions[dst]),
            }
            for src, dst in permutations(sorted(conditions), 2)
            if src[0] != dst[0]
        ]
        write_json(
            staging / "manifest.json",
            {
                "schema_version": 1,
                "size": sizes.pop(),
                "scope": "invocation",
                "runs": records,
                "pair_counts": pairs,
            },
        )
        staging.rename(destination)
    print(
        f"exported {sum(r['decodable'] for r in records)} decodable invocation(s) to {destination}"
    )
