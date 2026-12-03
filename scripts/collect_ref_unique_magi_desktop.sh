#!/usr/bin/env bash
# Collect one ref run per unique SPEC CPU2017 program on magi_desktop.
#
# Scope:
#   * single copy / single thread only
#   * one variant per source program: prefer *_r, plus speed-only 628.pop2_s
#   * ref inputs only; test/train are reduced-size variants, not different modes
#   * specrand 996-999 excluded
#
# Usage:
#   scripts/collect_ref_unique_magi_desktop.sh --list
#   scripts/collect_ref_unique_magi_desktop.sh --dry-run
#   scripts/collect_ref_unique_magi_desktop.sh
#   scripts/collect_ref_unique_magi_desktop.sh --only 505.mcf_r,628.pop2_s
#   scripts/collect_ref_unique_magi_desktop.sh --skip-build --keep-going
#   scripts/collect_ref_unique_magi_desktop.sh --build-only --keep-going
#   scripts/collect_ref_unique_magi_desktop.sh --force
#
# Existing ref data:
#   A benchmark is skipped when data/raw already holds valid single-copy or
#   single-thread ref runs for every planned event group and repeat. Use
#   --force to rebuild and recollect anyway.
#
# Environment:
#   MACHINE=magi_desktop CONFIG=gcc16_native_base SIZE=ref TUNE=base
#   REPEATS=1                  # default 1 for breadth; set 3 for variance
#   REPEATS=                   # empty means use the profile repeats
#   EVENT_GROUPS=...           # empty means all groups from the profile
#   RATE_PROFILE=rate_single_ref_generic
#   SPEED_PROFILE=speed_single_ref

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

MACHINE="${MACHINE:-magi_desktop}"
CONFIG="${CONFIG:-gcc16_native_base}"
SIZE="${SIZE:-ref}"
TUNE="${TUNE:-base}"
REPEATS="${REPEATS-1}"
EVENT_GROUPS="${EVENT_GROUPS-}"
RATE_PROFILE="${RATE_PROFILE:-rate_single_ref_generic}"
SPEED_PROFILE="${SPEED_PROFILE:-speed_single_ref}"

DRY_RUN=0
SKIP_BUILD=0
KEEP_GOING=0
SKIP_CORRECTNESS=1
BUILD_INDEX=1
BUILD_ONLY=0
LIST_ONLY=0
FORCE=0
ONLY=""

# One benchmark per unique SPEC CPU2017 source program.
# 505.mcf_r represents the mcf pair (505.mcf_r / 605.mcf_s).
# 628.pop2_s is speed-only and has no 5xx rate counterpart.
BENCHMARKS=(
    500.perlbench_r
    502.gcc_r
    503.bwaves_r
    505.mcf_r
    507.cactuBSSN_r
    508.namd_r
    510.parest_r
    511.povray_r
    519.lbm_r
    520.omnetpp_r
    521.wrf_r
    523.xalancbmk_r
    525.x264_r
    526.blender_r
    527.cam4_r
    531.deepsjeng_r
    538.imagick_r
    541.leela_r
    544.nab_r
    548.exchange2_r
    549.fotonik3d_r
    554.roms_r
    557.xz_r
    628.pop2_s
)

usage() {
    sed -n '2,36p' "$0" | sed 's/^# \{0,1\}//'
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --list) LIST_ONLY=1 ;;
        --dry-run) DRY_RUN=1 ;;
        --skip-build) SKIP_BUILD=1 ;;
        --keep-going) KEEP_GOING=1 ;;
        --with-correctness) SKIP_CORRECTNESS=0 ;;
        --build-only) BUILD_ONLY=1; BUILD_INDEX=0 ;;
        --no-index) BUILD_INDEX=0 ;;
        --force) FORCE=1 ;;
        --only) ONLY="${2:-}"; shift ;;
        --only=*) ONLY="${1#*=}" ;;
        -h|--help) usage; exit 0 ;;
        *) echo "error: unknown option: $1" >&2; usage >&2; exit 2 ;;
    esac
    shift
done

if [[ $DRY_RUN -eq 1 ]]; then
    BUILD_INDEX=0
fi

if [[ "$SIZE" != "ref" ]]; then
    echo "error: this script collects ref data only; got SIZE=$SIZE" >&2
    exit 2
fi

if [[ ! -f "machines/$MACHINE/machine.toml" ]]; then
    echo "error: machine config not found: machines/$MACHINE/machine.toml" >&2
    exit 2
fi

SPEC_ROOT="${SPEC_ROOT:-$(sed -n 's/^spec_root = "\(.*\)"/\1/p' \
    "machines/$MACHINE/machine.toml" | head -1)}"
SPEC_ROOT="${SPEC_ROOT:-benchmark/cpu2017}"

kind_for() {
    case "$1" in
        *_r) printf 'rate\n' ;;
        *_s) printf 'speed\n' ;;
        *) return 1 ;;
    esac
}

ref_mode_for() {
    case "$(kind_for "$1")" in
        rate) printf 'refrate\n' ;;
        speed) printf 'refspeed\n' ;;
    esac
}

profile_for() {
    case "$(kind_for "$1")" in
        rate) printf '%s\n' "$RATE_PROFILE" ;;
        speed) printf '%s\n' "$SPEED_PROFILE" ;;
    esac
}

has_ref_data() {
    local bench="$1" mode
    mode="$(ref_mode_for "$bench")"
    [[ -d "$SPEC_ROOT/benchspec/CPU/$bench/data/$mode" ]]
}

# Succeeds when raw storage already has valid ref runs for every planned
# group and repeat. Profile name does not matter: workload shape and event
# coverage do.
ref_complete() {
    local bench="$1" profile="$2"
    local raw="data/raw/$MACHINE/$CONFIG/$bench/ref"
    [[ -d "$raw" ]] || return 1

    BENCH="$bench" PROFILE="$profile" RAW="$raw" ROOT="$ROOT" \
        MACHINE="$MACHINE" REPEATS="$REPEATS" EVENT_GROUPS="$EVENT_GROUPS" \
        uv run python - <<'PY'
import json
import os
import sys
import tomllib
from pathlib import Path

root = Path(os.environ["ROOT"])
profile_path = root / "machines" / os.environ["MACHINE"] / "profiles" / (
    os.environ["PROFILE"] + ".toml"
)
profile = tomllib.loads(profile_path.read_text())
raw = Path(os.environ["RAW"])

groups = [g.strip() for g in os.environ.get("EVENT_GROUPS", "").split(",") if g.strip()]
if not groups:
    groups = profile["perf"]["groups"]

repeat_env = os.environ.get("REPEATS", "")
repeats = int(repeat_env) if repeat_env else int(profile["run"]["repeats"])
kind = profile["workload"]["kind"]

counts: dict[str, int] = {}
for meta_path in raw.glob("*/meta.json"):
    try:
        meta = json.loads(meta_path.read_text())
    except (OSError, json.JSONDecodeError):
        continue
    if meta.get("status") != "valid":
        continue
    if meta.get("spec", {}).get("size") != "ref":
        continue
    workload = meta.get("workload", {})
    if workload.get("kind") != kind or workload.get("parallel") != "single":
        continue
    group = meta.get("perf", {}).get("event_group")
    counts[group] = counts.get(group, 0) + 1

complete = bool(groups) and repeats > 0 and all(
    counts.get(group, 0) >= repeats for group in groups
)
sys.exit(0 if complete else 1)
PY
}

selected() {
    [[ -z "$ONLY" ]] && return 0
    [[ ",$ONLY," == *",$1,"* ]]
}

perf_data() {
    uv run perf-data "$@"
}

print_list() {
    printf '%-24s %-6s %-9s %-6s %s\n' benchmark kind ref have profile
    local bench have
    for bench in "${BENCHMARKS[@]}"; do
        if has_ref_data "$bench"; then
            if ref_complete "$bench" "$(profile_for "$bench")"; then
                have=yes
            else
                have=no
            fi
            printf '%-24s %-6s %-9s %-6s %s\n' \
                "$bench" "$(kind_for "$bench")" yes "$have" "$(profile_for "$bench")"
        else
            printf '%-24s %-6s %-9s %-6s %s\n' \
                "$bench" "$(kind_for "$bench")" no no "$(profile_for "$bench")"
        fi
    done
}

if [[ $LIST_ONLY -eq 1 ]]; then
    print_list
    exit 0
fi

mkdir -p data/logs
LOG="data/logs/collect_ref_unique_${MACHINE}_$(date -u +%Y%m%dT%H%M%SZ).log"
exec > >(tee -a "$LOG") 2>&1

SELECTED=()
for bench in "${BENCHMARKS[@]}"; do
    selected "$bench" || continue
    if ! has_ref_data "$bench"; then
        printf 'skip %s: no %s data under %s\n' \
            "$bench" "$(ref_mode_for "$bench")" "$SPEC_ROOT"
        continue
    fi
    SELECTED+=("$bench")
done

if [[ ${#SELECTED[@]} -eq 0 ]]; then
    echo "error: no benchmarks selected" >&2
    exit 2
fi

SKIPPED=()
ACTIVE=()
for bench in "${SELECTED[@]}"; do
    if [[ $FORCE -eq 0 ]] && ref_complete "$bench" "$(profile_for "$bench")"; then
        SKIPPED+=("$bench")
    else
        ACTIVE+=("$bench")
    fi
done

cat <<EOF
perf-data unique ref collection
  root       $ROOT
  machine    $MACHINE
  config     $CONFIG
  size/tune  $SIZE / $TUNE
  repeats    ${REPEATS:-profile default}
  groups     ${EVENT_GROUPS:-profile default}
  profiles   $RATE_PROFILE $SPEED_PROFILE
  benchmarks ${#ACTIVE[@]} active, ${#SKIPPED[@]} already complete
  dry run    $DRY_RUN
  log        $LOG
EOF

if [[ ${#SKIPPED[@]} -gt 0 ]]; then
    printf '\nexisting ref data, skipping (use --force to redo):\n'
    printf '  %s\n' "${SKIPPED[@]}" | sort
fi

if [[ ${#ACTIVE[@]} -eq 0 ]]; then
    printf '\nnothing to collect\n'
    exit 0
fi

declare -A FAILED=()

if [[ $SKIP_BUILD -eq 0 && $DRY_RUN -eq 0 ]]; then
    for bench in "${ACTIVE[@]}"; do
        kind="$(kind_for "$bench")"
        if [[ "$kind" == "rate" ]]; then
            shape=(--copies 1)
        else
            shape=(--threads 1)
        fi

        printf '\n==> build %s (%s)\n' "$bench" "$kind"
        if ! perf_data build \
            --machine "$MACHINE" \
            --config "$CONFIG" \
            --bench "$bench" \
            --size "$SIZE" \
            --tune "$TUNE" \
            "${shape[@]}"; then
            FAILED["$bench"]=1
            if [[ $KEEP_GOING -eq 0 ]]; then
                exit 1
            fi
        fi
    done
fi

if [[ $BUILD_ONLY -eq 1 ]]; then
    if [[ ${#FAILED[@]} -gt 0 ]]; then
        printf '\nfailed builds:\n'
        printf '  %s\n' "${!FAILED[@]}" | sort
        exit 1
    fi
    printf '\nall builds ok\n'
    exit 0
fi

for bench in "${ACTIVE[@]}"; do
    [[ -n "${FAILED[$bench]:-}" ]] && continue

    kind="$(kind_for "$bench")"
    profile="$(profile_for "$bench")"
    if [[ "$kind" == "rate" ]]; then
        shape=(--copies 1)
    else
        shape=(--threads 1)
    fi

    printf '\n==> prepare %s (%s)\n' "$bench" "$kind"
    if ! perf_data prepare \
        --machine "$MACHINE" \
        --config "$CONFIG" \
        --bench "$bench" \
        --size "$SIZE" \
        --tune "$TUNE" \
        "${shape[@]}"; then
        FAILED["$bench"]=1
        if [[ $KEEP_GOING -eq 0 ]]; then
            exit 1
        fi
        continue
    fi

    args=(
        collect
        --machine "$MACHINE"
        --profile "$profile"
        --config "$CONFIG"
        --bench "$bench"
    )
    [[ -n "$REPEATS" ]] && args+=(--repeat "$REPEATS")
    [[ -n "$EVENT_GROUPS" ]] && args+=(--group "$EVENT_GROUPS")
    [[ $DRY_RUN -eq 1 ]] && args+=(--dry-run)
    [[ $KEEP_GOING -eq 1 ]] && args+=(--keep-going)
    [[ $SKIP_CORRECTNESS -eq 1 ]] && args+=(--skip-correctness)

    printf '\n==> collect %s (%s, profile=%s)\n' "$bench" "$kind" "$profile"
    if ! perf_data "${args[@]}"; then
        FAILED["$bench"]=1
        if [[ $KEEP_GOING -eq 0 ]]; then
            exit 1
        fi
    fi
done

if [[ ${#FAILED[@]} -gt 0 ]]; then
    printf '\nfailed benchmarks:\n'
    printf '  %s\n' "${!FAILED[@]}" | sort
fi

if [[ $BUILD_INDEX -eq 1 ]]; then
    printf '\n==> rebuild index\n'
    perf_data index

    printf '\n==> rebuild summary\n'
    perf_data summary
fi

printf '\ndone\n'
