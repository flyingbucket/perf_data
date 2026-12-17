#!/usr/bin/env bash
# Watch the hybrid/probe stress collections (and the SPEC train collection) of
# a machine independently; each tree is rsynced to the desktop raw tree as soon
# as its driver exits.
#
# Usage: bash scripts/sync_when_done.sh [machine] [dest]
#   default machine magi_tp
#   default dest desktop_magi:/home/flyingbucket/CODE/perf_data/data/raw/magi_tp
#   TREES=hybrid,probe,train  which trees to watch (default: all three)
#   SYNC_DELETE=1             mirror the desktop copy to the source tree
#                             (default 1: on tp a run that was re-collected or
#                             removed must not survive in the desktop copy, or
#                             process_raw can pick the stale run)
#
# The two stress trees are authoritative on the collecting machine, so they are
# mirrored with --delete-after: the transfer must finish first, then extra files
# on the desktop side are removed. The matching collection_report_*.json is
# copied along with the tree so duration gates can be audited on the desktop.
#
# The train watcher copies only
# data/raw/<machine>/gcc16_native_base/<bench>/train/ so the ref/test runs
# already on the desktop are not transferred again. Launch the collector with
# "--size train": the watcher matches that flag, not SIZE=train in the env.
#
# Start order matters: delete the old trees on the collecting machine first,
# then start the collector, then this watcher. Otherwise an old non-empty tree
# makes the watcher think collection already finished.
set -uo pipefail
MACHINE="${1:-magi_tp}"
DEST="${2:-desktop_magi:/home/flyingbucket/CODE/perf_data/data/raw/magi_tp}"
TREES="${TREES:-hybrid,probe,train}"
SYNC_DELETE="${SYNC_DELETE:-1}"
cd "$(dirname "$0")/.."
mkdir -p /tmp/opencode

wanted() {
    [[ ",${TREES}," == *",$1,"* ]]
}

wait_and_sync() {
    local tree="$1" pattern="$2" kind="$3"
    # wait until the tree exists and has at least one run dir (the tree is
    # only created when the driver starts, so this also waits for start)
    while [ ! -d "data/raw/${MACHINE}/${tree}" ] || [ -z "$(ls -A "data/raw/${MACHINE}/${tree}" 2>/dev/null)" ]; do
        sleep 10
    done
    # wait for the corresponding driver to exit (anchored patterns: hybrid ends
    # with --hybrid, probe with --probe; they never cross-match)
    while pgrep -f "$pattern" >/dev/null 2>&1; do
        sleep 10
    done
    sleep 5
    echo "$(date +%H:%M:%S) ${tree} driver finished; rsyncing to ${DEST}/${tree}/"
    if [[ "$SYNC_DELETE" == "1" ]]; then
        rsync -a --delete-after "data/raw/${MACHINE}/${tree}/" "${DEST}/${tree}/"
    else
        rsync -a "data/raw/${MACHINE}/${tree}/" "${DEST}/${tree}/"
    fi
    local report="benchmark/micros_hybrid/collection_report_${kind}_${MACHINE}.json"
    local dest_root="${DEST%/data/raw/*}"
    if [[ -f "$report" && "$dest_root" != "$DEST" ]]; then
        rsync -a --mkpath "$report" "${dest_root}/benchmark/micros_hybrid/" \
            || echo "warning: could not copy $report"
    fi
    echo "$(date +%H:%M:%S) ${tree} synced"
}

wait_and_sync_train() {
    local tree="gcc16_native_base"
    local root="data/raw/${MACHINE}/${tree}"
    local pattern="collect_unique_spec[.]sh.*--size[ =]train"
    # train runs live under <bench>/train/, so the gate must look one level
    # deeper than the SPEC tree root (which already holds ref/test runs).
    while ! compgen -G "${root}/*/train/*" >/dev/null; do
        sleep 10
    done
    while pgrep -f "$pattern" >/dev/null 2>&1; do
        sleep 10
    done
    sleep 5
    echo "$(date +%H:%M:%S) ${tree} train driver finished; rsyncing train runs to ${DEST}/${tree}/"
    # Include directories only as needed to reach <bench>/train/, then include
    # everything below it; --prune-empty-dirs keeps ref/test dirs out.
    rsync -a --prune-empty-dirs \
        --include='*/' --include='*/train/***' --exclude='*' \
        "${root}/" "${DEST}/${tree}/"
    echo "$(date +%H:%M:%S) ${tree} train synced"
}

if wanted hybrid; then
    wait_and_sync hybrid_microbench \
        "scripts/collect_micros[.]py --machine ${MACHINE} --hybrid" hybrid &
fi
if wanted probe; then
    wait_and_sync stress_probe \
        "scripts/collect_micros[.]py --machine ${MACHINE} --probe" probe &
fi
if wanted train; then
    wait_and_sync_train &
fi
wait
echo "$(date +%H:%M:%S) synced trees: ${TREES}"
