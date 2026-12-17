#!/usr/bin/env bash
# Supplement the five multi-invocation Magi ref benchmarks (18 invocations).
set -euo pipefail
exec bash "$(dirname "$0")/collect_unique_spec.sh" --machine magi_desktop --size ref \
    --only 500.perlbench_r,502.gcc_r,503.bwaves_r,525.x264_r,557.xz_r "$@"
