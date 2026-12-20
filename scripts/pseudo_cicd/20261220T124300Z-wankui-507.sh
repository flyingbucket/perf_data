#!/usr/bin/env bash
# Register the vendor's 507 logging fix against our 1.0.5 kit and verify the exact source bytes.
set -euo pipefail
[[ "$(pwd -P)" == "$HOME/CODE/perf_data" && "$(hostname)" == mobisys-OMEN-by-HP-Desktop-PC-880-p1xx ]]
[[ "$(git rev-parse HEAD)" == "${1:?expected commit}" ]]
export SPEC="$PWD/benchmark/cpu2017" PATH="$PWD/benchmark/cpu2017/bin:$PATH"
log="$PWD/artifact_cicd/20261220T124300Z-wankui-507"
mkdir -p "$log"
exec >>"$log/script.log" 2>&1
trap 'rc=$?; date -u +%FT%TZ > "$log/finished"; echo "$rc" > "$log/exit-code"' EXIT
date -u +%FT%TZ > "$log/started"
git rev-parse HEAD > "$log/commit"
cp "$0" "$log/task.sh"
archive="$log/snprintf.tar.xz"
url=https://www.spec.org/cpu2017/src.alt/507.cactuBSSN_r.snprintf.cpu2017.v1.1.0.tar.xz
if [[ ! -f "$archive" ]]; then
    curl --fail --silent --show-error --location --retry 3 "$url" -o "$archive.part"
    mv "$archive.part" "$archive"
fi
digest=dc497d00437ce01015cc38bcd21bbefb04b83ebdad5fa4ee9b2b90151ac685e0
echo "$digest  $archive" | sha256sum -c -
bench=507.cactuBSSN_r
src="$SPEC/benchspec/CPU/$bench/src"
alt="$src/src.alt/wankui_snprintf"
rel=PUGH/PughUtils.c
post=b9517d998195f99324d20bd45b099f15f82e95ff73d462d3eba0d70b5857f821f5b16221482e25b3c408aee2e180a5fb166a5618d766708e3e8f72f89f39d409
mkdir -p "$alt/PUGH"
dumpsrcalt --no-summary --skip-new "$archive" > "$log/official.diff"
cp "$src/$rel" "$alt/$rel"
patch --batch --fuzz=0 -p1 -d "$alt" < "$log/official.diff"
echo "$post  $alt/$rel" | sha512sum -c -
printf 'Research backport to CPU2017 1.0.5 of %s\nArchive SHA256 %s\nPatched %s SHA512 %s\n' "$url" "$digest" "$rel" "$post" > "$alt/README"
(cd "$SPEC" && makesrcalt --notarball "$bench" wankui_snprintf)
cp "$alt/README" "$log/provenance.txt"
