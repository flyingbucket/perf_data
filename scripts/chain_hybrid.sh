#!/usr/bin/env bash
# Wait for a running hybrid collection to finish, then start the probe
# corpus automatically. Usage:
#   bash scripts/chain_hybrid.sh [machine]     (default magi_tp)
# Safe to start while the hybrid driver is running or after it finished.
# The probe driver uses the machine's full core pool and event set, same as
# the hybrid driver.
set -euo pipefail
MACHINE="${1:-magi_tp}"
cd "$(dirname "$0")/.."
mkdir -p /tmp/opencode

PATTERN="scripts/collect_micros[.]py --machine ${MACHINE} --hybrid"
while pgrep -f "$PATTERN" >/dev/null 2>&1; do
    sleep 5
done
echo "$(date +%H:%M:%S) hybrid driver for ${MACHINE} finished; starting probe"
nohup uv run python scripts/collect_micros.py --machine "$MACHINE" --probe \
    > "/tmp/opencode/probe_${MACHINE}.log" 2>&1 &
echo "probe launched for ${MACHINE}; log: /tmp/opencode/probe_${MACHINE}.log"
