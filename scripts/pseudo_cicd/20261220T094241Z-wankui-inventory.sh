#!/usr/bin/env bash
# Record this host's hardware and test the intended counter groups on both candidate cores.
set -euo pipefail
[[ "$(pwd -P)" == "$HOME/CODE/perf_data" && "$(git rev-parse HEAD)" == "${1:?expected commit}" ]]
[[ "$(hostname)" == mobisys-OMEN-by-HP-Desktop-PC-880-p1xx ]]
run=20261220T094241Z-wankui-inventory
logs="$PWD/artifact_cicd/$run"
mkdir -p "$logs"
exec > >(tee "$logs/script.log") 2>&1
trap 'rc=$?; date -u +%FT%TZ > "$logs/finished"; echo "$rc" > "$logs/exit-code"' EXIT
date -u +%FT%TZ > "$logs/started"
git rev-parse HEAD > "$logs/commit"
cp "$0" "$logs/task.sh"
.venv/bin/perf-data detect-machine --name wankui_desktop --spec-root benchmark/cpu2017 > "$logs/machine.toml"
.venv/bin/perf-data detect-machine --name wankui_desktop --spec-root benchmark/cpu2017 --static
cp data/raw/wankui_desktop/static.toml "$logs/"
LC_ALL=C lscpu -J > "$logs/lscpu.json"
{ uname -srmo; free -h; df -h .; lscpu -e=CPU,CORE,NODE,ONLINE; gcc --version; cat /proc/sys/kernel/perf_event_paranoid; } > "$logs/environment.txt"
cc -O2 -std=c11 src/perf_data/instruction_sampler.c -o "$logs/sampler"
for cpu in 2 4; do
    taskset -c "$cpu" "$logs/sampler" "$logs/pmu-$cpu.csv" "$cpu" 0 10000000 instructions branches -- .venv/bin/python -c 'sum(range(500000))' || echo "PMU preflight failed on CPU $cpu"
done
