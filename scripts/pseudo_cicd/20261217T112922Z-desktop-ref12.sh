#!/usr/bin/env bash
# Reuse the delivered desktop model pass, measure two supplemental groups, and publish.
set -euo pipefail
run=20261217T112922Z-desktop-ref12
[[ "$(pwd -P)" == "$HOME/CODE/perf_data" && "$(hostname)" == MAGI-desktop ]]
[[ "$(git rev-parse HEAD)" == "${1:?expected commit}" ]]
logs="$PWD/artifact_cicd/$run"
mkdir -p "$logs"
exec > >(tee -a "$logs/script.log") 2>&1
trap 'rc=$?; date -u +%FT%TZ > "$logs/finished"; echo "$rc" > "$logs/exit-code"' EXIT
date -u +%FT%TZ > "$logs/started"
git rev-parse HEAD > "$logs/commit"
cp "$0" "$logs/task.sh"
.venv/bin/python -u scripts/pseudo_cicd/desktop_ref_supplement.py "$run" 20261217T105153Z-desktop-ref
bash scripts/pseudo_cicd/deliver_ref12.sh "$run"
