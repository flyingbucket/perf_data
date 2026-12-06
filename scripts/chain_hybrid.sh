#!/usr/bin/env bash
# Wait for the pure-core micro collection of a machine to finish, then start
# the hybrid collection automatically. Usage:
#   bash scripts/chain_hybrid.sh [machine]     (default magi_tp)
# Safe to start while the core driver is running or after it finished.
set -euo pipefail
MACHINE="${1:-magi_tp}"
cd "$(dirname "$0")/.."
mkdir -p /tmp/opencode

# Anchored pattern matches only the core driver cmdline (ends with the
# machine name); the hybrid cmdline ends with --hybrid and is not matched.
PATTERN="scripts/collect_micros[.]py --machine ${MACHINE}\$"
while pgrep -f "$PATTERN" >/dev/null 2>&1; do
    sleep 5
done
echo "$(date +%H:%M:%S) core driver for ${MACHINE} finished; starting hybrid"
nohup uv run python scripts/collect_micros.py --machine "$MACHINE" --hybrid \
    > "/tmp/opencode/hybrid_${MACHINE}.log" 2>&1 &
echo "hybrid launched for ${MACHINE}; log: /tmp/opencode/hybrid_${MACHINE}.log"
