#!/usr/bin/env bash
# Fixed-work stress collection for one machine.
#
#   bash scripts/collect_stress.sh <machine>            # dry run (default)
#   bash scripts/collect_stress.sh <machine> --yes      # delete old data + collect
#
# The delete step is destructive and is printed verbatim before it runs.
# Collection is serial by default: concurrent 1.2 GB stress binaries distort
# the measured wall time, and this corpus is meant to keep work fixed, not
# wall time.  Override with STRESS_WORKERS=N.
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
WORKERS="${STRESS_WORKERS:-1}"

HYBRID_GROUPS="base,cache,tlb"
PROBE_GROUPS="$HYBRID_GROUPS"
if [[ "$MACHINE" == "magi_tp" ]]; then
    HYBRID_GROUPS="base,cache_l1,tlb_load"
    PROBE_GROUPS="$HYBRID_GROUPS"
fi

echo "machine: $MACHINE"
echo "delete (destructive):"
echo "  rm -rf data/raw/$MACHINE/micro_o2_native"
echo "  rm -rf data/raw/$MACHINE/hybrid_microbench"
echo "  rm -rf data/raw/$MACHINE/stress_probe"
echo "  rm -f data/processed/$MACHINE/*_cfg*_micro.parquet"
echo "  rm -f data/processed/$MACHINE/probe_*_r_micro.parquet"
echo "  rm -f benchmark/micros/collection_report_*.json"
echo "  rm -f benchmark/micros_hybrid/collection_report_*.json"
echo "collect:"
echo "  uv run python scripts/collect_micros.py --machine $MACHINE --hybrid --workers $WORKERS --groups $HYBRID_GROUPS"
echo "  uv run python scripts/collect_micros.py --machine $MACHINE --probe  --workers $WORKERS --groups $PROBE_GROUPS"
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
rm -f benchmark/micros/collection_report_*.json
rm -f benchmark/micros_hybrid/collection_report_*.json

echo ">>> hybrid corpus ($(python3 -c 'import json;print(len(json.load(open("benchmark/micros_hybrid/configs.json"))))') configs)"
uv run python scripts/collect_micros.py --machine "$MACHINE" --hybrid \
    --workers "$WORKERS" --groups "$HYBRID_GROUPS"

echo ">>> probe library ($(python3 -c 'import json;print(len(json.load(open("benchmark/micros_hybrid/probe_configs.json"))))') probes)"
uv run python scripts/collect_micros.py --machine "$MACHINE" --probe \
    --workers "$WORKERS" --groups "$PROBE_GROUPS"

echo ">>> processing raw -> parquet"
uv run python scripts/process_raw.py
echo "done: $MACHINE"
