#!/usr/bin/env bash
# Fixed-work stress collection for one machine.
#
#   bash scripts/collect_stress.sh <machine>            # dry run (default)
#   bash scripts/collect_stress.sh <machine> --yes      # delete old data + collect
#
# The delete step is destructive and is printed verbatim before it runs.
#
# Collection uses the machine's normal run mode: the full event-group set of
# its micro_mem profile (10 groups on desktop, 19 on tp) and the full physical
# core pool (0-7 on desktop, P-cores 0,2,4,6 on tp), one config per core.
# Override the concurrency with STRESS_WORKERS=N.
set -euo pipefail

MACHINE="${1:-}"
if [[ -z "$MACHINE" ]]; then
    echo "usage: $0 <magi_desktop|magi_tp> [--yes]" >&2
    exit 2
fi
APPLY=0
if [[ "${2:-}" == "--yes" ]]; then APPLY=1; fi
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

read -r NGROUPS NCORES <<<"$(python3 - "$MACHINE" <<'PY'
import sys, tomllib
from pathlib import Path
doc = tomllib.loads(
    Path(f"machines/{sys.argv[1]}/profiles/micro_mem.toml").read_text()
)
print(len(doc["perf"]["groups"]), len(doc["run"]["affinity"]))
PY
)"
WORKERS="${STRESS_WORKERS:-$NCORES}"

echo "machine: $MACHINE"
echo "events: $NGROUPS groups, $NCORES cores, workers $WORKERS"
echo "delete (destructive):"
echo "  rm -rf data/raw/$MACHINE/micro_o2_native"
echo "  rm -rf data/raw/$MACHINE/hybrid_microbench"
echo "  rm -rf data/raw/$MACHINE/stress_probe"
echo "  rm -f data/processed/$MACHINE/*_cfg*_micro.parquet"
echo "  rm -f data/processed/$MACHINE/probe_*_r_micro.parquet"
echo "  rm -f benchmark/micros/collection_report_${MACHINE}.json benchmark/micros/collection_report_*_${MACHINE}.json"
echo "  rm -f benchmark/micros_hybrid/collection_report_${MACHINE}.json benchmark/micros_hybrid/collection_report_*_${MACHINE}.json"
echo "collect:"
echo "  uv run python scripts/collect_micros.py --machine $MACHINE --hybrid --workers $WORKERS"
echo "  uv run python scripts/collect_micros.py --machine $MACHINE --probe  --workers $WORKERS"
echo "  uv run python scripts/process_raw.py"

if [[ "$APPLY" != "1" ]]; then
    echo
    echo "dry run only; re-run with --yes to delete and collect"
    exit 0
fi

echo
echo ">>> deleting old micro / hybrid / probe data for $MACHINE"
rm -rf "data/raw/$MACHINE/micro_o2_native"
rm -rf "data/raw/$MACHINE/hybrid_microbench"
rm -rf "data/raw/$MACHINE/stress_probe"
rm -f "data/processed/$MACHINE"/*_cfg*_micro.parquet
rm -f "data/processed/$MACHINE"/probe_*_r_micro.parquet
rm -f benchmark/micros/collection_report_"$MACHINE".json benchmark/micros/collection_report_*_"$MACHINE".json
rm -f benchmark/micros_hybrid/collection_report_"$MACHINE".json benchmark/micros_hybrid/collection_report_*_"$MACHINE".json

echo ">>> hybrid corpus ($(python3 -c 'import json;print(len(json.load(open("benchmark/micros_hybrid/configs.json"))))') configs x $NGROUPS groups)"
uv run python scripts/collect_micros.py --machine "$MACHINE" --hybrid \
    --workers "$WORKERS"

echo ">>> probe library ($(python3 -c 'import json;print(len(json.load(open("benchmark/micros_hybrid/probe_configs.json"))))') probes x $NGROUPS groups)"
uv run python scripts/collect_micros.py --machine "$MACHINE" --probe \
    --workers "$WORKERS"

echo ">>> processing raw -> parquet"
uv run python scripts/process_raw.py
echo "done: $MACHINE"
