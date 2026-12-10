#!/usr/bin/env bash
# Re-collect the magi_desktop fixed-work micro runs that hit the old 120 s wall.
#
# What is broken (checked 2026-12-10):
#   * 13 hybrid benches have a 0-byte composition.json: the timed-out run was
#     the last event group, so the kernel never flushed the artifact.
#   * hybrid_cfg101_r has only 6/10 valid groups and is missing cache + tlb,
#     so the 7-channel series cannot be built.
#   * probe_chase_llc_r produced only cache + tlb at 120 s.
# The profile timeout is now 600 s (machines/magi_desktop/profiles/micro_mem.toml);
# fixed work (units/iters) is unchanged.
#
# The probe pass fills every missing group, so the other probe benches that lost
# a single non-essential group are topped up too; their valid runs stay in place.
#
#   bash scripts/recollect_micros_desktop.sh          # dry run
#   bash scripts/recollect_micros_desktop.sh --yes    # delete + collect + process
#   SYNC=1 bash scripts/recollect_micros_desktop.sh --yes   # also rsync processed
#
# Environment:
#   STRESS_WORKERS  concurrent configs (default: affinity pool size, 8)
#   PERF_PRED       destination tree (default ~/CODE/perf_pred)
set -euo pipefail

MACHINE="magi_desktop"
APPLY=0
if [[ "${1:-}" == "--yes" ]]; then APPLY=1; fi
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
PERF_PRED="${PERF_PRED:-$HOME/CODE/perf_pred}"

HYBRID_IDS=(008 019 027 032 038 054 069 085 101 135 149 180 198 210)
REQUIRED_GROUPS="base tlb cache"

NCORES="$(python3 - "$MACHINE" <<'PY'
import sys, tomllib
from pathlib import Path
doc = tomllib.loads(Path(f"machines/{sys.argv[1]}/profiles/micro_mem.toml").read_text())
print(len(doc["run"]["affinity"]))
PY
)"
WORKERS="${STRESS_WORKERS:-$NCORES}"
TIMEOUT="$(python3 - "$MACHINE" <<'PY'
import sys, tomllib
from pathlib import Path
doc = tomllib.loads(Path(f"machines/{sys.argv[1]}/profiles/micro_mem.toml").read_text())
print(doc["run"]["timeout_s"])
PY
)"

echo "machine: $MACHINE (timeout ${TIMEOUT}s, workers ${WORKERS})"
echo "delete (destructive):"
for id in "${HYBRID_IDS[@]}"; do
    echo "  rm -rf data/raw/$MACHINE/hybrid_microbench/hybrid_cfg${id}_r"
done
echo "collect:"
echo "  uv run python scripts/collect_micros.py --machine $MACHINE --hybrid --workers $WORKERS"
echo "  uv run python scripts/collect_micros.py --machine $MACHINE --probe --workers $WORKERS"
echo "  uv run python scripts/process_raw.py"
echo "sync:"
echo "  rsync -a data/processed/ $PERF_PRED/data/processed/"

if [[ "$APPLY" != "1" ]]; then
    echo
    echo "dry run only; re-run with --yes to delete and collect"
    exit 0
fi

if [[ "$TIMEOUT" -lt 300 ]]; then
    echo "error: $MACHINE timeout_s is ${TIMEOUT}s; raise it in machines/$MACHINE/profiles/micro_mem.toml" >&2
    exit 1
fi

echo
echo ">>> deleting the 14 truncated hybrid benches"
for id in "${HYBRID_IDS[@]}"; do
    rm -rf "data/raw/$MACHINE/hybrid_microbench/hybrid_cfg${id}_r"
done

echo ">>> hybrid corpus (missing groups are collected, complete benches are skipped)"
uv run python scripts/collect_micros.py --machine "$MACHINE" --hybrid \
    --workers "$WORKERS"

echo ">>> probe corpus (fills missing groups, keeps every valid run)"
uv run python scripts/collect_micros.py --machine "$MACHINE" --probe \
    --workers "$WORKERS"

echo ">>> verifying required event groups (${REQUIRED_GROUPS})"
uv run python - "$MACHINE" <<'PY'
import json
import sys
from pathlib import Path

machine = sys.argv[1]
required = {"base", "tlb", "cache"}
raw = Path("data/raw") / machine
bad = []

for tree, prefix, count in (
    ("hybrid_microbench", "hybrid", 240),
    ("stress_probe", "probe", 45),
):
    root = raw / tree
    benches = sorted(p for p in root.glob(f"{prefix}_*_r") if p.is_dir())
    if len(benches) != count:
        bad.append(f"{tree}: {len(benches)} benches, expected {count}")
    for bench in benches:
        valid = set()
        for run in (bench / "micro").glob("*"):
            meta_p = run / "meta.json"
            if not meta_p.exists():
                continue
            meta = json.loads(meta_p.read_text())
            if meta.get("status") == "valid":
                valid.add(meta["perf"]["event_group"])
        missing = sorted(required - valid)
        if missing:
            bad.append(f"{bench.name}: missing {','.join(missing)}")

for bid in ("008","019","027","032","038","054","069","085","101",
            "135","149","180","198","210"):
    bench = raw / "hybrid_microbench" / f"hybrid_cfg{bid}_r"
    comps = [p for p in (bench / "micro").glob("*/composition.json") if p.stat().st_size]
    if not comps:
        bad.append(f"hybrid_cfg{bid}_r: empty composition.json")

if bad:
    print("FAILED")
    for line in bad:
        print("  ", line)
    raise SystemExit(1)
print(f"OK: {machine} hybrid and probe benches have base/tlb/cache and 14 compositions")
PY

echo ">>> processing raw -> parquet"
uv run python scripts/process_raw.py

if [[ "${SYNC:-0}" == "1" ]]; then
    echo ">>> rsyncing processed parquet to $PERF_PRED"
    rsync -a data/processed/ "$PERF_PRED/data/processed/"
fi

cat <<EOF

done: $MACHINE

Next, on the perf_pred side:
  cd $PERF_PRED
  BINS=32,64,128,1024
  # probe: tp first, desktop last (desktop writes probe_library.json)
  for m in magi_tp magi_desktop; do
    uv run python -m perf_pred.data.micro_adapter probe --machine "\$m" \\
      --out data/demo/micro_npz --library data/demo/probe_library.json \\
      --bins "\$BINS" --raw-root "\$HOME/CODE/perf_data/data/raw"
  done
  for m in magi_desktop magi_tp; do
    uv run python -m perf_pred.data.micro_adapter compositions --machine "\$m"
    uv run python -m perf_pred.data.micro_adapter hybrid --machine "\$m" \\
      --out data/demo/micro_npz --bins "\$BINS"
  done
  uv run python -m perf_pred.audit.probe_audit
EOF
