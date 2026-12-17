#!/usr/bin/env bash
# Re-collect the magi_tp micro benches whose runs shared a physical core.
#
# scripts/recollect_micros_tp.txt (frozen 2026-12-10) lists 95 hybrid and 19
# probe benches.  The old collector pinned configs with
# ``config_index % core_count``; ThreadPoolExecutor does not keep the in-flight
# indices contiguous, so two kernels often shared one of the four P-cores.
# probe_chase_llc_r is also listed: its two frontend groups timed out at 120 s.
#
# The machine has no other gaps: every listed bench is re-collected in full and
# every unlisted bench keeps its valid runs.
#
#   bash scripts/recollect_micros_tp.sh          # dry run
#   bash scripts/recollect_micros_tp.sh --yes    # delete + collect + sync
#   SYNC=0 bash scripts/recollect_micros_tp.sh --yes   # do not rsync raw
#
# Environment:
#   STRESS_WORKERS  concurrent configs (default: affinity pool size, 4)
#   RSYNC_TARGET    desktop raw root for magi_tp
set -euo pipefail

MACHINE="magi_tp"
APPLY=0
if [[ "${1:-}" == "--yes" ]]; then APPLY=1; fi
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
LIST="$ROOT/scripts/recollect_micros_tp.txt"
RSYNC_TARGET="${RSYNC_TARGET:-desktop_magi:/home/flyingbucket/CODE/perf_data/data/raw/magi_tp}"
SYNC="${SYNC:-1}"
REQUIRED_GROUPS="base tlb_load cache_l1"

[[ -f "$LIST" ]] || { echo "missing $LIST" >&2; exit 2; }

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
NHYBRID="$(grep -c '^hybrid_microbench ' "$LIST" || true)"
NPROBE="$(grep -c '^stress_probe ' "$LIST" || true)"
SESSION_START="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

echo "machine: $MACHINE (timeout ${TIMEOUT}s, workers ${WORKERS})"
echo "re-collect: ${NHYBRID} hybrid benches + ${NPROBE} probe benches"
echo "delete (destructive):"
grep -E '^(hybrid_microbench|stress_probe) ' "$LIST" |
    awk '{print "  rm -rf data/raw/'"$MACHINE"'/" $1 "/" $2}'
echo "collect:"
echo "  uv run python scripts/collect_micros.py --machine $MACHINE --hybrid --workers $WORKERS"
echo "  uv run python scripts/collect_micros.py --machine $MACHINE --probe --workers $WORKERS"
echo "sync:"
echo "  rsync -a --delete-after data/raw/$MACHINE/hybrid_microbench/ ${RSYNC_TARGET}/hybrid_microbench/"
echo "  rsync -a --delete-after data/raw/$MACHINE/stress_probe/      ${RSYNC_TARGET}/stress_probe/"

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
echo ">>> deleting ${NHYBRID} hybrid + ${NPROBE} probe bench directories"
grep -E '^(hybrid_microbench|stress_probe) ' "$LIST" |
    while read -r tree bench; do
        rm -rf "data/raw/$MACHINE/$tree/$bench"
    done

echo ">>> hybrid corpus (listed benches are fresh; other missing groups are filled)"
uv run python scripts/collect_micros.py --machine "$MACHINE" --hybrid \
    --workers "$WORKERS"

echo ">>> probe corpus (listed benches are fresh; other missing groups are filled)"
uv run python scripts/collect_micros.py --machine "$MACHINE" --probe \
    --workers "$WORKERS"

echo ">>> verifying coverage and core exclusivity"
uv run python scripts/verify_micro_collect.py --machine "$MACHINE" \
    --required "$REQUIRED_GROUPS" --session-start "$SESSION_START"

if [[ "$SYNC" == "1" ]]; then
    echo ">>> rsyncing raw trees and collection reports to the desktop"
    rsync -a --delete-after "data/raw/$MACHINE/hybrid_microbench/" \
        "${RSYNC_TARGET}/hybrid_microbench/"
    rsync -a --delete-after "data/raw/$MACHINE/stress_probe/" \
        "${RSYNC_TARGET}/stress_probe/"
    DEST_ROOT="${RSYNC_TARGET%/data/raw/*}"
    if [[ "$DEST_ROOT" != "$RSYNC_TARGET" ]]; then
        for report in benchmark/micros_hybrid/collection_report_*_"$MACHINE".json; do
            [[ -f "$report" ]] && rsync -a --mkpath "$report" "${DEST_ROOT}/benchmark/micros_hybrid/"
        done
    fi
fi

cat <<EOF

done: $MACHINE

On the desktop afterwards:
  cd ~/CODE/perf_data
  uv run python scripts/process_raw.py
  rsync -a data/processed/ ~/CODE/perf_pred/data/processed/

Then rebuild the perf_pred probe/hybrid npz and the probe library, with the
magi_tp probe adapter first and magi_desktop last.
EOF
