#!/usr/bin/env bash
# Watch the core and hybrid collections of a machine independently; whichever
# finishes first gets rsynced to the desktop raw tree immediately.
# Usage: bash scripts/sync_when_done.sh [machine] [dest]
#   default machine magi_tp
#   default dest desktop_magi:/home/flyingbucket/CODE/perf_data/data/raw/magi_tp
set -uo pipefail
MACHINE="${1:-magi_tp}"
DEST="${2:-desktop_magi:/home/flyingbucket/CODE/perf_data/data/raw/magi_tp}"
cd "$(dirname "$0")/.."
mkdir -p /tmp/opencode

wait_and_sync() {
    local tree="$1" pattern="$2"
    # wait until the tree exists and has at least one run dir (hybrid tree is
    # only created when the hybrid driver starts, so this also waits for start)
    while [ ! -d "data/raw/${MACHINE}/${tree}" ] || [ -z "$(ls -A "data/raw/${MACHINE}/${tree}" 2>/dev/null)" ]; do
        sleep 10
    done
    # wait for the corresponding driver to exit (anchored patterns: core ends
    # with the machine name, hybrid ends with --hybrid; they never cross-match)
    while pgrep -f "$pattern" >/dev/null 2>&1; do
        sleep 10
    done
    sleep 5
    echo "$(date +%H:%M:%S) ${tree} driver finished; rsyncing to ${DEST}/${tree}/"
    rsync -a "data/raw/${MACHINE}/${tree}/" "${DEST}/${tree}/"
    echo "$(date +%H:%M:%S) ${tree} synced"
}

wait_and_sync micro_o2_native "scripts/collect_micros[.]py --machine ${MACHINE}\$" &
wait_and_sync hybrid_microbench "scripts/collect_micros[.]py --machine ${MACHINE} --hybrid\$" &
wait
echo "$(date +%H:%M:%S) both trees synced"
