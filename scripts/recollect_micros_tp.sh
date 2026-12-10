#!/usr/bin/env bash
# magi_tp micro data: verification plus an optional probe top-up.
#
# Checked 2026-12-10: tp needs NO re-collection for training.
#   * 240/240 hybrid benches have every one of the 19 event groups valid;
#   * 45/45 probe benches produce the 7 training channels;
#   * the only gap is probe_chase_llc_r, whose frontend_stalls/frontend_uops
#     runs hit the old 120 s limit.  Those groups carry no training channel,
#     so the probe npz, the probe library and probe_audit are unaffected.
#
# This script therefore deletes nothing.  With --yes it fills the two missing
# probe groups only (valid runs are kept), which makes the probe 19/19.  That
# is cosmetic; the micro_mem timeout is now 600 s so the fill can finish.
#
#   bash scripts/recollect_micros_tp.sh          # dry run
#   bash scripts/recollect_micros_tp.sh --yes    # top up probe_chase_llc
#   SYNC=1 bash scripts/recollect_micros_tp.sh --yes   # also rsync raw to desktop
#
# Environment:
#   STRESS_WORKERS  concurrent configs (default: affinity pool size, 4)
#   RSYNC_TARGET    default desktop_magi:/home/flyingbucket/CODE/perf_data/data/raw/magi_tp
set -euo pipefail

MACHINE="magi_tp"
APPLY=0
if [[ "${1:-}" == "--yes" ]]; then APPLY=1; fi
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
RSYNC_TARGET="${RSYNC_TARGET:-desktop_magi:/home/flyingbucket/CODE/perf_data/data/raw/magi_tp}"

NCORES="$(python3 - "$MACHINE" <<'PY'
import sys, tomllib
from pathlib import Path
doc = tomllib.loads(Path(f"machines/{sys.argv[1]}/profiles/micro_mem.toml").read_text())
print(len(doc["run"]["affinity"]))
PY
)"
WORKERS="${STRESS_WORKERS:-$NCORES}"

echo "machine: $MACHINE (workers ${WORKERS})"
echo "mandatory re-collection: none"
echo "optional top-up (keeps valid runs):"
echo "  uv run python scripts/collect_micros.py --machine $MACHINE --probe --only probe_chase_llc --workers $WORKERS"
echo "sync raw to desktop:"
echo "  rsync -a --delete-after data/raw/$MACHINE/stress_probe/ ${RSYNC_TARGET}/stress_probe/"

if [[ "$APPLY" != "1" ]]; then
    echo
    echo "dry run only; re-run with --yes for the optional probe top-up"
    exit 0
fi

echo ">>> verifying the training channels"
uv run python - "$MACHINE" <<'PY'
import json
import sys
from pathlib import Path

machine = sys.argv[1]
required = {"base", "tlb_load", "cache_l1"}
raw = Path("data/raw") / machine
bad = []
for tree, prefix, count in (
    ("hybrid_microbench", "hybrid", 240),
    ("stress_probe", "probe", 45),
):
    benches = sorted(p for p in (raw / tree).glob(f"{prefix}_*_r") if p.is_dir())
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
if bad:
    print("FAILED")
    for line in bad:
        print("  ", line)
    raise SystemExit(1)
print("OK: every tp hybrid and probe bench has base/tlb_load/cache_l1")
PY

echo ">>> filling the two missing probe_chase_llc groups"
uv run python scripts/collect_micros.py --machine "$MACHINE" --probe \
    --only probe_chase_llc --workers "$WORKERS"

echo ">>> probe_chase_llc group coverage"
uv run python - "$MACHINE" <<'PY'
import json
import sys
from pathlib import Path

root = Path("data/raw") / sys.argv[1] / "stress_probe/probe_chase_llc_r/micro"
groups = {}
for run in root.glob("*"):
    meta = json.loads((run / "meta.json").read_text())
    groups[meta["perf"]["event_group"]] = meta["status"]
missing = sorted(g for g, s in groups.items() if s != "valid")
print(f"valid {len(groups) - len(missing)}/{len(groups)} groups" + (f"; still missing {missing}" if missing else ""))
PY

if [[ "${SYNC:-0}" == "1" ]]; then
    echo ">>> rsyncing tp stress_probe raw tree to $RSYNC_TARGET"
    rsync -a --delete-after "data/raw/$MACHINE/stress_probe/" "${RSYNC_TARGET}/stress_probe/"
fi

cat <<EOF

done: $MACHINE

On the desktop afterwards (only if SYNC=1 copied new raw runs):
  cd ~/CODE/perf_data
  uv run python scripts/process_raw.py
  rsync -a data/processed/ ~/CODE/perf_pred/data/processed/
  # then rerun the perf_pred probe adapter for magi_tp, and rebuild the library
  # with the desktop adapter last.
EOF
