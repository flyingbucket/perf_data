#!/usr/bin/env bash
# Re-collect the magi_desktop micro benches whose measurements are unusable.
#
# scripts/recollect_micros_desktop.txt (frozen 2026-12-10) lists:
#   * hybrid benches that shared a physical core with another config while the
#     old collector pinned by ``config_index % core_count``;
#   * the 13 hybrid benches with a truncated 0-byte composition.json;
#   * hybrid_cfg101_r, which is missing the cache and tlb groups;
#   * probe benches with the same core-sharing problem, plus probe_chase_llc_r,
#     which lost base at the old 120 s timeout.
#
# The profile timeout is 600 s (machines/magi_desktop/profiles/micro_mem.toml);
# fixed work (units/iters) is unchanged.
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
LIST="$ROOT/scripts/recollect_micros_desktop.txt"
PERF_PRED="${PERF_PRED:-$HOME/CODE/perf_pred}"
REQUIRED_GROUPS="base tlb cache"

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
