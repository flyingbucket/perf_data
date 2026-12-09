#!/usr/bin/env bash
# One-click fixed-work stress collection for magi_tp.
#   bash scripts/collect_stress_magi_tp.sh           # dry run
#   bash scripts/collect_stress_magi_tp.sh --yes     # delete old data + collect
set -euo pipefail
exec bash "$(dirname "${BASH_SOURCE[0]}")/collect_stress.sh" magi_tp "$@"
