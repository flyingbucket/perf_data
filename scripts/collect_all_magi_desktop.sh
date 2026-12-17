#!/usr/bin/env bash
# Run the full four-workload SPEC collection serially.
#
# Usage:
#   scripts/collect_all_magi_desktop.sh                 # build, prepare and collect for real
#   scripts/collect_all_magi_desktop.sh --dry-run       # prepare + print plans, no benchmark
#   scripts/collect_all_magi_desktop.sh --skip-build    # collect without recompiling
#   scripts/collect_all_magi_desktop.sh --only rate_single,speed_multi
#   scripts/collect_all_magi_desktop.sh --detect        # refresh machine.toml first
#
# Environment overrides:
#   MACHINE=... CONFIG=... SIZE=... TUNE=...
#   EVENT_GROUPS=base,tlb,cache,branch,stall,l2,memory,frontend,fp,system
#   RATE_SINGLE_REPEATS=3 RATE_MULTI_REPEATS=1
#   SPEED_SINGLE_REPEATS=3 SPEED_MULTI_REPEATS=1
#   RATE_MULTI_COPIES=8 SPEED_MULTI_THREADS=8

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

MACHINE_EXPLICIT=0
if [[ -n "${MACHINE:-}" ]]; then
    MACHINE_EXPLICIT=1
fi
MACHINE="${MACHINE:-magi_desktop}"
CONFIG="${CONFIG:-gcc16_native_base}"
SIZE="${SIZE:-test}"
TUNE="${TUNE:-base}"
EVENT_GROUPS="${EVENT_GROUPS:-base,tlb,cache,branch,stall,l2,memory,frontend,fp,system}"

RATE_SINGLE_BENCH="${RATE_SINGLE_BENCH:-505.mcf_r}"
RATE_MULTI_BENCH="${RATE_MULTI_BENCH:-505.mcf_r}"
SPEED_SINGLE_BENCH="${SPEED_SINGLE_BENCH:-605.mcf_s}"
SPEED_MULTI_BENCH="${SPEED_MULTI_BENCH:-605.mcf_s}"

RATE_SINGLE_PROFILE="${RATE_SINGLE_PROFILE:-}"
RATE_MULTI_PROFILE="${RATE_MULTI_PROFILE:-}"
SPEED_SINGLE_PROFILE="${SPEED_SINGLE_PROFILE:-}"
SPEED_MULTI_PROFILE="${SPEED_MULTI_PROFILE:-}"

RATE_SINGLE_REPEATS="${RATE_SINGLE_REPEATS:-3}"
RATE_MULTI_REPEATS="${RATE_MULTI_REPEATS:-1}"
SPEED_SINGLE_REPEATS="${SPEED_SINGLE_REPEATS:-3}"
SPEED_MULTI_REPEATS="${SPEED_MULTI_REPEATS:-1}"

RATE_MULTI_COPIES="${RATE_MULTI_COPIES:-8}"
SPEED_MULTI_THREADS="${SPEED_MULTI_THREADS:-8}"

DRY_RUN=0
SKIP_BUILD=0
DETECT=0
KEEP_GOING=0
SKIP_CORRECTNESS=0
BUILD_INDEX=1
ONLY=""

usage() {
    sed -n '2,20p' "$0" | sed 's/^# \{0,1\}//'
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --dry-run) DRY_RUN=1 ;;
        --skip-build) SKIP_BUILD=1 ;;
        --detect) DETECT=1 ;;
        --keep-going) KEEP_GOING=1 ;;
        --skip-correctness) SKIP_CORRECTNESS=1 ;;
        --no-index) BUILD_INDEX=0 ;;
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

selected() {
    [[ -z "$ONLY" ]] && return 0
    [[ ",$ONLY," == *",$1,"* ]]
}

step() {
    printf '\n==> %s\n' "$*"
}

perf_data() {
    uv run perf-data "$@"
}

collect_one() {
    local class="$1"
    local profile="$2"
    local bench="$3"
    local repeats="$4"
    shift 4

    selected "$class" || return 0

    step "prepare $class: $bench ($*)"
    perf_data prepare \
        --machine "$MACHINE" \
        --config "$CONFIG" \
        --bench "$bench" \
        --size "$SIZE" \
        --tune "$TUNE" \
        "$@"

    local args=(
        collect-stat
        --machine "$MACHINE"
        --profile "$profile"
        --config "$CONFIG"
        --bench "$bench"
        --repeat "$repeats"
        --group "$EVENT_GROUPS"
    )
    [[ $DRY_RUN -eq 1 ]] && args+=(--dry-run)
    [[ $KEEP_GOING -eq 1 ]] && args+=(--keep-going)
    [[ $SKIP_CORRECTNESS -eq 1 ]] && args+=(--skip-correctness)

    step "collect $class: $profile ($repeats repeat(s), groups=$EVENT_GROUPS)"
    local rc=0
    perf_data "${args[@]}" || rc=$?
    if [[ $rc -ne 0 ]]; then
        if [[ $rc -eq 1 && $KEEP_GOING -eq 1 ]]; then
            printf 'warning: %s finished with invalid runs; continuing\n' "$class"
        else
            return "$rc"
        fi
    fi
}

mkdir -p data/logs
LOG="data/logs/collect_all_magi_desktop_$(date -u +%Y%m%dT%H%M%SZ).log"
exec > >(tee -a "$LOG") 2>&1

if [[ $MACHINE_EXPLICIT -eq 0 ]]; then
    step "detect machine id"
    if detected="$(perf_data detect-machine 2>/dev/null)"; then
        detected_id="$(printf '%s\n' "$detected" \
            | sed -n 's/^machine_id = "\(.*\)"/\1/p')"
        if [[ -n "$detected_id" ]]; then
            MACHINE="$detected_id"
            printf 'using detected machine id: %s\n' "$MACHINE"
        fi
    else
        printf 'warning: detection failed; using %s\n' "$MACHINE"
    fi
fi

if [[ $DETECT -eq 1 ]]; then
    step "write machine config for $MACHINE"
    perf_data detect-machine --name "$MACHINE" --write
fi

if [[ "$MACHINE" == "magi_tp" ]]; then
    PROFILE_SUFFIX="_p"
else
    PROFILE_SUFFIX=""
fi
RATE_SINGLE_PROFILE="${RATE_SINGLE_PROFILE:-rate_single${PROFILE_SUFFIX}}"
RATE_MULTI_PROFILE="${RATE_MULTI_PROFILE:-rate_multi${PROFILE_SUFFIX}}"
SPEED_SINGLE_PROFILE="${SPEED_SINGLE_PROFILE:-speed_single${PROFILE_SUFFIX}}"
SPEED_MULTI_PROFILE="${SPEED_MULTI_PROFILE:-speed_multi${PROFILE_SUFFIX}}"

cat <<EOF
perf-data serial collection
  root       $ROOT
  machine    $MACHINE
  config     $CONFIG
  size/tune  $SIZE / $TUNE
  groups     $EVENT_GROUPS
  profiles   $RATE_SINGLE_PROFILE $RATE_MULTI_PROFILE $SPEED_SINGLE_PROFILE $SPEED_MULTI_PROFILE
  dry run    $DRY_RUN
  log        $LOG
EOF

if [[ $SKIP_BUILD -eq 0 && $DRY_RUN -eq 0 ]]; then
    step "build $RATE_SINGLE_BENCH (rate)"
    perf_data build \
        --machine "$MACHINE" \
        --config "$CONFIG" \
        --bench "$RATE_SINGLE_BENCH" \
        --size "$SIZE" \
        --tune "$TUNE" \
        --copies 1

    step "build $SPEED_MULTI_BENCH (speed, threads=$SPEED_MULTI_THREADS)"
    perf_data build \
        --machine "$MACHINE" \
        --config "$CONFIG" \
        --bench "$SPEED_MULTI_BENCH" \
        --size "$SIZE" \
        --tune "$TUNE" \
        --threads "$SPEED_MULTI_THREADS"
fi

# Order matters: each prepare writes the .0000 run entry used by the next
# collect, and SPEC run directories do not encode copies/threads.
collect_one rate_single "$RATE_SINGLE_PROFILE" "$RATE_SINGLE_BENCH" \
    "$RATE_SINGLE_REPEATS" --copies 1

collect_one rate_multi "$RATE_MULTI_PROFILE" "$RATE_MULTI_BENCH" \
    "$RATE_MULTI_REPEATS" --copies "$RATE_MULTI_COPIES"

collect_one speed_single "$SPEED_SINGLE_PROFILE" "$SPEED_SINGLE_BENCH" \
    "$SPEED_SINGLE_REPEATS" --threads 1

collect_one speed_multi "$SPEED_MULTI_PROFILE" "$SPEED_MULTI_BENCH" \
    "$SPEED_MULTI_REPEATS" --threads "$SPEED_MULTI_THREADS"

if [[ $BUILD_INDEX -eq 1 ]]; then
    step "rebuild index"
    perf_data index

    step "rebuild summary"
    perf_data summary
fi

step "done"
