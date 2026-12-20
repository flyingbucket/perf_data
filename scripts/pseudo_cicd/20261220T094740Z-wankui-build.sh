#!/usr/bin/env bash
# Build the 24 unique SPEC programs locally, then prepare all three input sizes.
set -euo pipefail
[[ "$(pwd -P)" == "$HOME/CODE/perf_data" && "$(hostname)" == mobisys-OMEN-by-HP-Desktop-PC-880-p1xx ]]
[[ "$(git rev-parse HEAD)" == "${1:?expected commit}" ]]
run=20261220T094740Z-wankui-build
logs="$PWD/artifact_cicd/$run"
setup="$PWD/data/wankui-setup"
machine="$setup/machines/wankui_desktop"
export SPEC="$PWD/benchmark/cpu2017" OMP_NUM_THREADS=1 OMP_THREAD_LIMIT=1
export PATH="$SPEC/bin:$PATH"
mkdir -p "$logs" "$machine/spec"
exec > >(tee -a "$logs/script.log") 2>&1
trap 'rc=$?; date -u +%FT%TZ > "$logs/finished"; echo "$rc" > "$logs/exit-code"' EXIT
date -u +%FT%TZ > "$logs/started"
git rev-parse HEAD > "$logs/commit"
cp "$0" "$logs/task.sh"
.venv/bin/perf-data --root "$setup" detect-machine --name wankui_desktop --spec-root "$SPEC" --write --static
cfg="$machine/spec/gcc15_native_base.cfg"
sed -e 's/^%define label mytest$/%define label wankui15/' -e 's/define  build_ncpus 8/define  build_ncpus 2/' machines/magi_desktop/spec/gcc16_native_base.cfg > "$cfg"
grep -q '^%define label wankui15$' "$cfg"
sed -n '/^BENCHMARKS=($/,/^)/{ /^[[:space:]]*[0-9]/s/^[[:space:]]*//p; }' scripts/collect_unique_spec.sh > "$setup/benchmarks.txt"
[[ "$(wc -l < "$setup/benchmarks.txt")" -eq 24 ]]
gfortran --version | head -1
"$SPEC/bin/runcpu" --version > "$logs/spec-version.log"
rc=0
while read -r bench; do
    shape=--copies=1
    [[ "$bench" != *_s ]] || shape=--threads=1
    if [[ ! -s "$logs/$bench.prepared" ]]; then
        echo "$(date -u +%FT%TZ) build $bench"
        if ! "$SPEC/bin/runcpu" --config="$cfg" --action=build --tune=base --size=test "$shape" "$bench" > "$logs/$bench-build.log" 2>&1; then
            tail -20 "$logs/$bench-build.log"; rc=1; continue
        fi
        ok=1
        for size in test train ref; do
            if ! "$SPEC/bin/runcpu" --config="$cfg" --action=runsetup --tune=base --size="$size" "$shape" "$bench" > "$logs/$bench-$size.log" 2>&1; then
                tail -20 "$logs/$bench-$size.log"; ok=0; rc=1
            fi
        done
        if [[ "$ok" == 1 ]]; then date -u +%FT%TZ > "$logs/$bench.prepared"; fi
    fi
done < "$setup/benchmarks.txt"
exit "$rc"
