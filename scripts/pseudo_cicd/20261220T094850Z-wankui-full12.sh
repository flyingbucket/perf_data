#!/usr/bin/env bash
# Measure all fixed-work probes and SPEC input sizes, verify and deliver from Wankui.
set -euo pipefail
[[ "$(pwd -P)" == "$HOME/CODE/perf_data" && "$(hostname)" == mobisys-OMEN-by-HP-Desktop-PC-880-p1xx ]]
[[ "$(git rev-parse HEAD)" == "${1:?expected commit}" ]]
run=20261220T094850Z-wankui-full12
logs="$PWD/artifact_cicd/$run"
inventory="$PWD/artifact_cicd/20261220T094241Z-wankui-inventory"
build="$PWD/artifact_cicd/20261220T094740Z-wankui-build"
out="$PWD/data/delivery/$run"
meta="$out/machines/wankui_desktop"
py="$PWD/.venv/bin/python"
runner=scripts/pseudo_cicd/wankui_full.py
export OMP_NUM_THREADS=1 OMP_THREAD_LIMIT=1 OPENBLAS_NUM_THREADS=1
mkdir -p "$logs" "$meta"
exec 9>"$logs/task.lock"
flock -n 9
exec >>"$logs/script.log" 2>&1
if [[ -f "$logs/exit-code" ]]; then
    previous=$(mktemp -d "$logs/previous-XXXXXX")
    for name in exit-code finished started commit task.sh; do
        [[ ! -f "$logs/$name" ]] || mv "$logs/$name" "$previous/"
    done
fi
trap 'rc=$?; date -u +%FT%TZ > "$logs/finished"; echo "$rc" > "$logs/exit-code"' EXIT
date -u +%FT%TZ > "$logs/started"
git rev-parse HEAD > "$logs/commit"
cp "$0" "$logs/task.sh"
[[ "$(cat "$inventory/exit-code")" == 0 ]]
cp "$inventory"/{machine.toml,static.toml,lscpu.json,environment.txt} "$meta/"
cp benchmark/micros_hybrid/probe_configs.json "$meta/"
cc -O2 -std=c11 src/perf_data/instruction_sampler.c -o "$logs/instruction-sampler"
gcc -O2 -march=native benchmark/micros_hybrid/src/probe_library.c -lm -o "$logs/probe_library"
gcc --version > "$meta/compiler.txt"
sha256sum src/perf_data/instruction_sampler.c benchmark/micros_hybrid/src/{probe_library.c,stress_workload.h} "$logs/instruction-sampler" "$logs/probe_library" > "$meta/collector-sha256.txt"
"$py" -u "$runner" probe >> "$logs/probe.log" 2>&1
echo "$(date -u +%FT%TZ) awaiting SPEC installation"
until [[ -s data/wankui-setup/spec-provisioned ]]; do sleep 20; done
bash scripts/pseudo_cicd/20261220T094740Z-wankui-build.sh "$1"
[[ "$(cat "$build/exit-code")" == 0 ]]
cp data/wankui-setup/machines/wankui_desktop/spec/gcc15_native_base.cfg "$meta/"
cp artifact_cicd/20261220T124300Z-wankui-507/provenance.txt "$meta/507-srcalt.txt"
"$py" -u "$runner" spec >> "$logs/spec.log" 2>&1
"$py" -u "$runner" finish >> "$logs/verify.log" 2>&1
(
    cd "$out"
    find . -type f ! -name SHA256SUMS -print0 | LC_ALL=C sort -z | xargs -0 -r sha256sum > SHA256SUMS
)
remote=/home/lml/CODE/perf_data/data/wankui_desktop
incoming="$remote/.$run.incoming"
final="$remote/$run"
ssh -o BatchMode=yes embed97 "test \"\$(id -un)\" = lml && mkdir -p '$remote'"
if ! ssh -o BatchMode=yes embed97 "test -d '$final'"; then
    rsync -a --partial --stats -e 'ssh -o BatchMode=yes' "$out/" "embed97:$incoming/" >> "$logs/upload.log" 2>&1
    ssh -o BatchMode=yes embed97 "cd '$incoming' && sha256sum --quiet -c SHA256SUMS && mv -T '$incoming' '$final'" >> "$logs/upload.log" 2>&1
fi
digest=$(sha256sum "$out/SHA256SUMS" | cut -d' ' -f1)
ssh -o BatchMode=yes embed97 "cd '$final' && echo '$digest  SHA256SUMS' | sha256sum -c - && sha256sum --quiet -c SHA256SUMS" >> "$logs/upload.log" 2>&1
ssh -o BatchMode=yes embed97 "cd /home/lml/CODE/perf_pred && .venv/bin/python - '$final'" < scripts/pseudo_cicd/wankui_verify_receiver.py >> "$logs/verify.log" 2>&1
echo "embed97:$final" > "$logs/delivered"
