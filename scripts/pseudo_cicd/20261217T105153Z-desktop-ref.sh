#!/usr/bin/env bash
# Collect the five prepared Magi desktop CPU2017 ref workloads, validate the
# 18 invocations, and deliver the exported curves and their raw provenance.
set -euo pipefail
run=20261217T105153Z-desktop-ref
[[ "$(pwd -P)" == "$HOME/CODE/perf_data" && "$(hostname)" == MAGI-desktop ]]
[[ "$(git rev-parse HEAD)" == "${1:?expected commit}" ]]
logs="$PWD/artifact_cicd/$run"
mkdir -p "$logs"
exec > >(tee -a "$logs/script.log") 2>&1
trap 'rc=$?; date -u +%FT%TZ > "$logs/finished"; echo "$rc" > "$logs/exit-code"; exit "$rc"' EXIT
date -u +%FT%TZ > "$logs/started"
git rev-parse HEAD > "$logs/commit"
cp "$0" "$logs/task.sh"
cli="$PWD/.venv/bin/perf-data"
py="$PWD/.venv/bin/python"
reports=()
benches=(500.perlbench_r 502.gcc_r 503.bwaves_r 525.x264_r 557.xz_r)
for bench in "${benches[@]}"; do
    echo "$(date -u +%FT%TZ) collecting $bench"
    args=(collect --machine magi_desktop --profile rate_single_ref_generic --config gcc16_native_base --bench "$bench" --repeat 1)
    printf '%q ' "$cli" "${args[@]}"; printf '\n'
    PYTHONUNBUFFERED=1 "$cli" "${args[@]}" | tee "$logs/$bench.log"
    report=$(sed -n 's/^\(\/.*\/coverage\.json\): .*/\1/p' "$logs/$bench.log")
    [[ -f "$report" ]]
    reports+=("$report")
done
bundle="$PWD/data/delivery/$run"
if [[ ! -e "$bundle" ]]; then
    "$cli" export-instructions --output "$bundle" "${reports[@]}"
fi
"$py" - "$bundle" "${reports[@]}" <<'PY'
import json, shutil, sys
from pathlib import Path
out = Path(sys.argv[1])
manifest = json.loads((out / "manifest.json").read_text())
expected = dict(zip(("500.perlbench_r","502.gcc_r","503.bwaves_r","525.x264_r","557.xz_r"), (3,5,4,3,3), strict=True))
for run, arg in zip(manifest["runs"], sys.argv[2:], strict=True):
    report = Path(arg)
    doc = json.loads(report.read_text())
    bench = run["plan"]["benchmark"]
    assert run["coverage_source"] == arg and run["groups"] == doc["groups"]
    assert doc["collected"] == doc["planned"] == expected.pop(bench), (bench,doc["invocations"])
    assert all(g["complete"] and g["output_check"] == "passed" for g in doc["groups"])
    paths = {report, *(report.parent.parent / f for f in ("plan.json","static.toml","machine.toml"))}
    for group in doc["groups"]:
        paths.add(report.parent / group["group"] / "current.json")
        for item in group["invocations"]:
            raw = report.parent / item["raw"]
            paths.update([raw, raw.parent / "receipt.json"])
    paths.update(report.parent / i["csv"] for i in doc["invocations"])
    for src in paths:
        dst = out / "source" / src.relative_to(Path.cwd())
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
    print(bench, doc["collected"], "collected,", doc["decodable"], "decodable")
assert not expected
PY
(
    cd "$bundle"
    find curves machines source manifest.json -type f -print0 | LC_ALL=C sort -z | xargs -0 sha256sum > SHA256SUMS
)
target="CODE/perf_pred/data/instruction_ref"
stage="$target/.$run.incoming"
ssh -o BatchMode=yes embed97 "mkdir -p '$stage'"
rsync -a --partial --stats -e 'ssh -o BatchMode=yes' "$bundle/" "embed97:$stage/"
ssh -o BatchMode=yes embed97 "set -e; cd '$stage'; sha256sum --quiet -c SHA256SUMS; cd ..; test ! -e '$run'; mv -T '.$run.incoming' '$run'"
echo "$(date -u +%FT%TZ) verified and published on embed97: ~/$target/$run"
