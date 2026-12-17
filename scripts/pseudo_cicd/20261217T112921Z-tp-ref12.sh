#!/usr/bin/env bash
# Collect and export the 18 prepared Magi TP ref invocations on two physical P cores.
set -euo pipefail
run=20261217T112921Z-tp-ref12
[[ "$(hostname)" == MAGI-tp && -x .venv/bin/perf-data ]]
logs="$PWD/artifact_cicd/$run"
mkdir -p "$logs"
exec > >(tee -a "$logs/script.log") 2>&1
trap 'rc=$?; date -u +%FT%TZ > "$logs/finished"; echo "$rc" > "$logs/exit-code"' EXIT
date -u +%FT%TZ > "$logs/started"
git rev-parse HEAD > "$logs/commit"
cp "$0" "$logs/task.sh"
lane() {
    local cpu=$1 bench
    shift
    for bench in "$@"; do
        echo "$(date -u +%FT%TZ) starting $bench on cpu$cpu"
        .venv/bin/perf-data collect --machine magi_tp --profile rate_single_ref_generic_p \
            --config gcc16_native_base --bench "$bench" --repeat 1 --affinity "$cpu" \
            --group model > "$logs/$bench.log" 2>&1 || return 1
        cat "$logs/$bench.log"
    done
}
lane 0 503.bwaves_r 502.gcc_r &
first=$!
lane 2 557.xz_r 500.perlbench_r 525.x264_r &
second=$!
rc=0
wait "$first" || rc=1
wait "$second" || rc=1
((rc == 0))
reports=()
for bench in 500.perlbench_r 502.gcc_r 503.bwaves_r 525.x264_r 557.xz_r; do
    report=$(sed -n 's/^\(\/.*\/coverage\.json\): .*/\1/p' "$logs/$bench.log")
    [[ -f "$report" ]]
    reports+=("$report")
done
baseline="${run}-model"
out="data/delivery/$baseline"
if [[ ! -d "$out" ]]; then
    .venv/bin/perf-data export-instructions --output "$out" "${reports[@]}"
fi
.venv/bin/python - "$out" <<'PY'
import sys
from pathlib import Path
from perf_data.util import read_json
runs = read_json(Path(sys.argv[1]) / "manifest.json")["runs"]
assert [r["planned"] for r in runs] == [3, 5, 4, 3, 3]
assert all(r["planned"] == r["collected"] == r["decodable"] for r in runs)
assert all(g["complete"] and g["output_check"] == "passed" for r in runs for g in r["groups"])
print("18 ref invocations validated")
PY

PERF_TASK_MACHINE=magi_tp .venv/bin/python -u scripts/pseudo_cicd/desktop_ref_supplement.py "$run" "$baseline"
bash scripts/pseudo_cicd/deliver_ref12.sh "$run"
