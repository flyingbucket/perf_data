#!/usr/bin/env bash
# Collect one run per unique SPEC CPU2017 program on any configured machine.
#
# Scope:
#   * single copy / single thread only
#   * one variant per source program: prefer *_r, plus speed-only 628.pop2_s
#   * one input size at a time: ref, test or train (--size / SIZE)
#   * specrand 996-999 excluded
#
# Usage:
#   scripts/collect_unique_spec.sh --list
#   scripts/collect_unique_spec.sh --dry-run
#   scripts/collect_unique_spec.sh --size test --skip-build --keep-going
#   scripts/collect_unique_spec.sh --machine magi_tp --size ref
#   scripts/collect_unique_spec.sh --rate-profile rate_single_test_generic
#   scripts/collect_unique_spec.sh --speed-profile speed_single_test_p
#   scripts/collect_unique_spec.sh --only 505.mcf_r,628.pop2_s
#   scripts/collect_unique_spec.sh --build-only --keep-going
#   scripts/collect_unique_spec.sh --force
#   scripts/collect_unique_spec.sh --machine magi_tp --size ref --jobs 4
#   scripts/collect_unique_spec.sh --cpus 0,2,4,6
#
# Parallel collection:
#   --jobs N / JOBS=N       run N event-group runs concurrently inside each
#                           perf-data collect; cores are derived from the
#                           profile's core group, one per physical core
#   --cpus LIST / CPUS=...  explicit CPU pool passed to perf-data --affinity
#   Without either, collection stays serial and uses the profile affinity.
#   Each run keeps its core until it finishes; queued runs wait.
#
# Profile selection:
#   RATE_PROFILE / SPEED_PROFILE environment variables, or
#   --rate-profile / --speed-profile flags.
#   Defaults are rate_single_<size>_generic and speed_single_<size>.
#   A trailing _p is tried automatically for machines such as magi_tp.
#
# Machine selection:
#   MACHINE environment variable or --machine flag. When neither is set,
#   the machine is detected by matching the host name in machines/*/machine.toml.
#
# Existing data:
#   A benchmark is skipped when data/raw already holds valid single-copy or
#   single-thread runs for the selected size, every planned event group and
#   repeat. Use --force to rebuild and recollect anyway.
#
# Environment:
#   MACHINE=... CONFIG=gcc16_native_base SIZE=ref TUNE=base
#   REPEATS=1                  # default 1 for breadth; set 3 for variance
#   REPEATS=                   # empty means use the profile repeats
#   EVENT_GROUPS=...           # empty means all groups from the profile
#   RATE_PROFILE=... SPEED_PROFILE=...
#   JOBS=... CPUS=...          # parallel collection, see above

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

detect_machine() {
    local dir host current
    current="$(hostname)"
    for dir in machines/*/; do
        [[ -f "$dir/machine.toml" ]] || continue
        host="$(sed -n 's/^hostname = "\(.*\)"/\1/p' "$dir/machine.toml" | head -1)"
        if [[ "$host" == "$current" ]]; then
            basename "$dir"
            return 0
        fi
    done
    return 1
}

MACHINE="${MACHINE:-}"
CONFIG="${CONFIG:-gcc16_native_base}"
SIZE="${SIZE:-ref}"
TUNE="${TUNE:-base}"
REPEATS="${REPEATS-1}"
EVENT_GROUPS="${EVENT_GROUPS-}"
RATE_PROFILE="${RATE_PROFILE:-}"
SPEED_PROFILE="${SPEED_PROFILE:-}"
JOBS="${JOBS:-}"
CPUS="${CPUS:-}"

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
    awk 'NR > 1 && /^set -euo/ { exit } NR > 1 { sub(/^# ?/, ""); print }' "$0"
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
        --machine) MACHINE="${2:-}"; shift ;;
        --machine=*) MACHINE="${1#*=}" ;;
        --config) CONFIG="${2:-}"; shift ;;
        --config=*) CONFIG="${1#*=}" ;;
        --size) SIZE="${2:-}"; shift ;;
        --size=*) SIZE="${1#*=}" ;;
        --tune) TUNE="${2:-}"; shift ;;
        --tune=*) TUNE="${1#*=}" ;;
        --rate-profile) RATE_PROFILE="${2:-}"; shift ;;
        --rate-profile=*) RATE_PROFILE="${1#*=}" ;;
        --speed-profile) SPEED_PROFILE="${2:-}"; shift ;;
        --speed-profile=*) SPEED_PROFILE="${1#*=}" ;;
        --repeat) REPEATS="${2:-}"; shift ;;
        --repeat=*) REPEATS="${1#*=}" ;;
        --group|--groups) EVENT_GROUPS="${2:-}"; shift ;;
        --group=*|--groups=*) EVENT_GROUPS="${1#*=}" ;;
        --only) ONLY="${2:-}"; shift ;;
        --only=*) ONLY="${1#*=}" ;;
        --jobs) JOBS="${2:-}"; shift ;;
        --jobs=*) JOBS="${1#*=}" ;;
        --cpus) CPUS="${2:-}"; shift ;;
        --cpus=*) CPUS="${1#*=}" ;;
        -h|--help) usage; exit 0 ;;
        *) echo "error: unknown option: $1" >&2; usage >&2; exit 2 ;;
    esac
    shift
done

if [[ -z "$MACHINE" ]]; then
    if ! MACHINE="$(detect_machine)"; then
        echo "error: cannot detect machine from hostname $(hostname)" >&2
        echo "available: $(find machines -mindepth 1 -maxdepth 1 -type d -printf '%f ')" >&2
        echo "pass --machine NAME or set MACHINE=NAME" >&2
        exit 2
    fi
fi

if [[ ! -f "machines/$MACHINE/machine.toml" ]]; then
    echo "error: machine config not found: machines/$MACHINE/machine.toml" >&2
    exit 2
fi

if [[ -z "$SIZE" ]]; then
    echo "error: size must not be empty" >&2
    exit 2
fi

resolve_profile() {
    local name="$1"
    if [[ -f "machines/$MACHINE/profiles/$name.toml" ]]; then
        printf '%s\n' "$name"
        return 0
    fi
    if [[ -f "machines/$MACHINE/profiles/${name}_p.toml" ]]; then
        printf '%s\n' "${name}_p"
        return 0
    fi
    return 1
}

if [[ -z "$RATE_PROFILE" ]]; then
    if ! RATE_PROFILE="$(resolve_profile "rate_single_${SIZE}_generic")"; then
        echo "error: no rate profile rate_single_${SIZE}_generic for $MACHINE" >&2
        echo "pass --rate-profile NAME or set RATE_PROFILE" >&2
        exit 2
    fi
fi
if [[ -z "$SPEED_PROFILE" ]]; then
    if ! SPEED_PROFILE="$(resolve_profile "speed_single_${SIZE}")"; then
        echo "error: no speed profile speed_single_${SIZE} for $MACHINE" >&2
        echo "pass --speed-profile NAME or set SPEED_PROFILE" >&2
        exit 2
    fi
fi

profile_field() {
    local section="$1" key="$2" profile="$3"
    awk -v want="[$section]" -v key="$key" '
        /^\[/ { section = $0; next }
        section == want && $1 == key {
            sub(/^[^=]*= *"/, "")
            sub(/".*$/, "")
            print
            exit
        }
    ' "machines/$MACHINE/profiles/$profile.toml"
}

for profile in "$RATE_PROFILE" "$SPEED_PROFILE"; do
    if [[ ! -f "machines/$MACHINE/profiles/$profile.toml" ]]; then
        echo "error: profile not found: machines/$MACHINE/profiles/$profile.toml" >&2
        exit 2
    fi
    profile_size="$(profile_field run size "$profile")"
    if [[ "$profile_size" != "$SIZE" ]]; then
        echo "error: profile $profile uses size=$profile_size, requested size=$SIZE" >&2
        exit 2
    fi
done

rate_kind="$(profile_field workload kind "$RATE_PROFILE")"
speed_kind="$(profile_field workload kind "$SPEED_PROFILE")"
if [[ "$rate_kind" != "rate" ]]; then
    echo "error: $RATE_PROFILE is not a rate profile" >&2
    exit 2
fi
if [[ "$speed_kind" != "speed" ]]; then
    echo "error: $SPEED_PROFILE is not a speed profile" >&2
    exit 2
fi

validate_profile_groups() {
    MACHINE="$MACHINE" RATE_PROFILE="$RATE_PROFILE" SPEED_PROFILE="$SPEED_PROFILE" \
        uv run python - <<'PY'
import os
import sys
import tomllib
from pathlib import Path

root = Path("machines") / os.environ["MACHINE"]
bad = False
for name in (os.environ["RATE_PROFILE"], os.environ["SPEED_PROFILE"]):
    path = root / "profiles" / f"{name}.toml"
    doc = tomllib.loads(path.read_text())
    for group in doc["perf"]["groups"]:
        if not (root / "events" / f"{group}.toml").is_file():
            print(
                f"error: profile {name} references missing event group {group}",
                file=sys.stderr,
            )
            bad = True
sys.exit(1 if bad else 0)
PY
}

if ! validate_profile_groups; then
    exit 2
fi

if [[ -n "$JOBS" && ! "$JOBS" =~ ^[1-9][0-9]*$ ]]; then
    echo "error: --jobs must be a positive integer, got: $JOBS" >&2
    exit 2
fi

RATE_POOL=""
SPEED_POOL=""
if [[ -n "$CPUS" || -n "$JOBS" ]]; then
    if ! pools="$(MACHINE="$MACHINE" RATE_PROFILE="$RATE_PROFILE" \
        SPEED_PROFILE="$SPEED_PROFILE" JOBS="$JOBS" CPUS="$CPUS" \
        uv run python - <<'PY'
import os
import sys
import tomllib
from pathlib import Path

machine = os.environ["MACHINE"]
jobs_env = os.environ.get("JOBS", "")
jobs = int(jobs_env) if jobs_env else 0
cpus_env = os.environ.get("CPUS", "")
root = Path("machines") / machine


def parse_cpus(text):
    cpus = []
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            start, end = part.split("-", 1)
            lo, hi = int(start), int(end)
            if lo > hi:
                raise ValueError(f"reversed CPU range: {part!r}")
            cpus.extend(range(lo, hi + 1))
        else:
            cpus.append(int(part))
    return cpus


if cpus_env:
    pool = parse_cpus(cpus_env)
    if not pool:
        print(f"error: --cpus parsed to an empty pool: {cpus_env!r}", file=sys.stderr)
        sys.exit(1)
    if jobs:
        pool = pool[:jobs]
    line = ",".join(str(cpu) for cpu in pool)
    print(line)
    print(line)
    sys.exit(0)

doc = tomllib.loads((root / "machine.toml").read_text())
core_groups = doc["core_groups"]


def derive(profile_name):
    profile = tomllib.loads(
        (root / "profiles" / f"{profile_name}.toml").read_text()
    )
    affinity = set(profile["run"]["affinity"])
    names = {g["name"] for g in core_groups if set(g["cpus"]) & affinity}
    candidates = sorted(
        {cpu for g in core_groups if g["name"] in names for cpu in g["cpus"]}
    )
    chosen = []
    seen_cores = set()
    for cpu in candidates:
        path = Path(
            f"/sys/devices/system/cpu/cpu{cpu}/topology/thread_siblings_list"
        )
        try:
            siblings = tuple(sorted(parse_cpus(path.read_text())))
        except OSError:
            siblings = (cpu,)
        if siblings in seen_cores:
            continue
        seen_cores.add(siblings)
        chosen.append(cpu)
    if jobs and len(chosen) < jobs:
        print(
            f"error: --jobs {jobs} but only {len(chosen)} eligible physical "
            f"cores for {profile_name}: {chosen}",
            file=sys.stderr,
        )
        sys.exit(1)
    if jobs:
        chosen = chosen[:jobs]
    return chosen


rate = derive(os.environ["RATE_PROFILE"])
speed = derive(os.environ["SPEED_PROFILE"])
print(",".join(str(cpu) for cpu in rate))
print(",".join(str(cpu) for cpu in speed))
PY
    )"; then
        exit 2
    fi
    RATE_POOL="$(printf '%s\n' "$pools" | sed -n 1p)"
    SPEED_POOL="$(printf '%s\n' "$pools" | sed -n 2p)"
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

mode_for() {
    local bench="$1"
    if [[ "$SIZE" != "ref" ]]; then
        printf '%s\n' "$SIZE"
        return 0
    fi
    case "$(kind_for "$bench")" in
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

has_data() {
    local bench="$1" mode
    mode="$(mode_for "$bench")"
    [[ -d "$SPEC_ROOT/benchspec/CPU/$bench/data/$mode" ]]
}

# Succeeds when raw storage already has valid runs of the selected size for
# every planned group and repeat. Profile name does not matter: workload shape
# and event coverage do.
data_complete() {
    local bench="$1" profile="$2"
    local raw="data/raw/$MACHINE/$CONFIG/$bench/$SIZE"
    [[ -d "$raw" ]] || return 1

    BENCH="$bench" PROFILE="$profile" RAW="$raw" ROOT="$ROOT" \
        MACHINE="$MACHINE" SIZE="$SIZE" REPEATS="$REPEATS" \
        EVENT_GROUPS="$EVENT_GROUPS" \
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
size = os.environ["SIZE"]

counts: dict[str, int] = {}
for meta_path in raw.glob("*/meta.json"):
    try:
        meta = json.loads(meta_path.read_text())
    except (OSError, json.JSONDecodeError):
        continue
    if meta.get("status") != "valid":
        continue
    if meta.get("spec", {}).get("size") != size:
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
    printf '%-24s %-6s %-6s %-6s %s\n' benchmark kind size have profile
    local bench have
    for bench in "${BENCHMARKS[@]}"; do
        if has_data "$bench"; then
            if data_complete "$bench" "$(profile_for "$bench")"; then
                have=yes
            else
                have=no
            fi
            printf '%-24s %-6s %-6s %-6s %s\n' \
                "$bench" "$(kind_for "$bench")" "$SIZE" "$have" "$(profile_for "$bench")"
        else
            printf '%-24s %-6s %-6s %-6s %s\n' \
                "$bench" "$(kind_for "$bench")" "$SIZE" no "$(profile_for "$bench")"
        fi
    done
}

if [[ $LIST_ONLY -eq 1 ]]; then
    print_list
    exit 0
fi

mkdir -p data/logs
LOG="data/logs/collect_unique_${MACHINE}_${SIZE}_$(date -u +%Y%m%dT%H%M%SZ).log"
exec > >(tee -a "$LOG") 2>&1

SELECTED=()
for bench in "${BENCHMARKS[@]}"; do
    selected "$bench" || continue
    if ! has_data "$bench"; then
        printf 'skip %s: no %s data under %s (mode %s)\n' \
            "$bench" "$SIZE" "$SPEC_ROOT" "$(mode_for "$bench")"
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
    if [[ $FORCE -eq 0 ]] && data_complete "$bench" "$(profile_for "$bench")"; then
        SKIPPED+=("$bench")
    else
        ACTIVE+=("$bench")
    fi
done

cat <<EOF
perf-data unique SPEC collection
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

if [[ -n "$RATE_POOL" || -n "$SPEED_POOL" ]]; then
    printf '  pool       rate=%s speed=%s\n' "$RATE_POOL" "$SPEED_POOL"
fi

if [[ ${#SKIPPED[@]} -gt 0 ]]; then
    printf '\nexisting %s data, skipping (use --force to redo):\n' "$SIZE"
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

        printf '\n==> build %s (%s, %s)\n' "$bench" "$kind" "$SIZE"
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

    printf '\n==> prepare %s (%s, %s)\n' "$bench" "$kind" "$SIZE"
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
    pool="$SPEED_POOL"
    [[ "$kind" == "rate" ]] && pool="$RATE_POOL"
    [[ -n "$pool" ]] && args+=(--affinity "$pool")

    printf '\n==> collect %s (%s, %s, profile=%s)\n' \
        "$bench" "$kind" "$SIZE" "$profile"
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
