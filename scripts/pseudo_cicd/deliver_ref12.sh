#!/usr/bin/env bash
# Transfer an immutable ref bundle and verify it in a staging directory on embed97.
set -euo pipefail
run=${1:?run id}
[[ "$run" =~ ^[0-9]{8}T[0-9]{6}Z-[a-z0-9-]+$ ]]
bundle="$PWD/data/delivery/$run"
[[ -f "$bundle/manifest.json" ]]
(cd "$bundle" && find . -type f ! -name SHA256SUMS -print0 | LC_ALL=C sort -z | xargs -0 sha256sum > SHA256SUMS)
target=CODE/perf_pred/data/instruction_ref
stage="$target/.$run.incoming"
ssh -o BatchMode=yes embed97 "mkdir -p '$stage'"
rsync -a --partial --stats -e 'ssh -o BatchMode=yes' "$bundle/" "embed97:$stage/"
ssh -o BatchMode=yes embed97 "set -e; cd '$stage'; sha256sum --quiet -c SHA256SUMS; cd ..; test ! -e '$run'; mv -T '.$run.incoming' '$run'"
echo "$(date -u +%FT%TZ) verified and published on embed97: ~/$target/$run"
