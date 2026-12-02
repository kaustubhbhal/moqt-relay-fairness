#!/usr/bin/env bash
# Submit one stock-vs-ours pair for a PACE matrix case. Run from the repo root
# on the login node after scripts/pace_build.sh:
#
#   scripts/pace_submit.sh CASE REPEAT [JOB_SCRIPT]
#   scripts/pace_submit.sh B12-1 1
#
# CASE     viewers tracks all-track paused  link             stock relay
# M1-0        8      1       0       0      open             unmodified
# M1-4        8      1       0       4      open             unmodified
# M4-0        8      4       4       0      open             unmodified
# M4-4        8      4       4       4      open             unmodified
# B32-0       4      4       0       0      32 Mbps egress   0001 (stock + same cap)
# B32-1       4      4       1       0      32 Mbps egress   0001
# B12-0       4      4       0       0      12 Mbps egress   0001
# B12-1       4      4       1       0      12 Mbps egress   0001
#
# Ours is always the 0005 relay with DRR, 16 MiB session/global budgets, object
# admission and `skip` (not `latest`, which halves delivery on a real network).
# In B cases both relays get the same --egress-mbps UDP cap. Ours also needs a
# DRR application rate; it is set to APP_FRACTION (default 0.95) of the cap so
# DRR, not the egress shaper, decides who sends. Check moq_relay_egress_throttled_total
# with scripts/pace_check.sh to confirm.
#
# Repeat 2 runs ours first. Each pair gets results/CASE-rREPEAT.XXXXXX with the
# two job IDs and the exact settings. Set FORCE=1 to submit a case/repeat again.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"

usage() { sed -n '2,8p' "$0" >&2; exit 2; }
[[ $# -ge 2 ]] || usage
case_id=$1 repeat=$2 job_script=${3:-scripts/ice-8g.slurm}
case "$repeat" in 1|2|3) ;; *) echo "REPEAT must be 1, 2 or 3" >&2; exit 2 ;; esac
test -r "$job_script" || { echo "Missing job script: $job_script" >&2; exit 1; }

cap=""
case "$case_id" in
  M1-0)  viewers=8 tracks=1 multi=0 paused=0 ;;
  M1-4)  viewers=8 tracks=1 multi=0 paused=4 ;;
  M4-0)  viewers=8 tracks=4 multi=4 paused=0 ;;
  M4-4)  viewers=8 tracks=4 multi=4 paused=4 ;;
  B32-0) viewers=4 tracks=4 multi=0 paused=0 cap=32 ;;
  B32-1) viewers=4 tracks=4 multi=1 paused=0 cap=32 ;;
  B12-0) viewers=4 tracks=4 multi=0 paused=0 cap=12 ;;
  B12-1) viewers=4 tracks=4 multi=1 paused=0 cap=12 ;;
  *) echo "Unknown case: $case_id" >&2; usage ;;
esac

if compgen -G "results/${case_id}-r${repeat}.*" > /dev/null && [[ "${FORCE:-0}" != 1 ]]; then
  echo "A pair for $case_id repeat $repeat already exists:" >&2
  ls -d results/"${case_id}-r${repeat}".* >&2
  echo "Rename it, or set FORCE=1 to submit another." >&2
  exit 1
fi

manifest_value() {
  python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$1" "$2"
}
test -r .local/ice-0005.json || { echo "Run scripts/pace_build.sh first" >&2; exit 1; }
if [[ "$(manifest_value .local/ice-0005.json patch_sha256)" == 10e32ac178f388cb* ]]; then
  echo "ice-0005.json is the pre-fix 0005 build. git pull, then rerun scripts/pace_build.sh." >&2
  exit 1
fi
load_binary=$(manifest_value .local/ice-0005.json client_binary)
ours_binary=$(manifest_value .local/ice-0005.json binary)
ours_manifest=$(manifest_value .local/ice-0005.json manifest_path)
if [[ -n "$cap" ]]; then
  test -r .local/ice-0001.json || { echo "Run scripts/pace_build.sh (0001 missing)" >&2; exit 1; }
  stock_binary=$(manifest_value .local/ice-0001.json binary)
  ours_rate=$(python3 -c 'import sys; print(round(float(sys.argv[1]) * float(sys.argv[2]), 3))' \
    "$cap" "${APP_FRACTION:-0.95}")
else
  stock_binary="$PWD/.local/ice-stock/release/moq-relay-ietf"
  ours_rate=128
fi
for f in "$load_binary" "$ours_binary" "$stock_binary"; do
  test -x "$f" || { echo "Missing executable: $f" >&2; exit 1; }
done
test -r fixtures/live-frames.bin

pair_dir=$(mktemp -d "$PWD/results/${case_id}-r${repeat}.XXXXXX")

# Settings shared by both relays.
for key in ${!MOQT_@}; do unset "$key"; done
export MOQT_LOAD_BINARY="$load_binary" MOQT_FRAME_FILE="$PWD/fixtures/live-frames.bin"
export MOQT_CLIENTS=$viewers MOQT_TRACKS=$tracks MOQT_EXTRA_TRACK_CLIENTS=$multi
export MOQT_DURATION=60 MOQT_STALL_CLIENTS=$paused MOQT_STALL_AFTER=20 MOQT_STALL_FOR=10
export MOQT_BITRATE=4000000 MOQT_FPS=30 MOQT_GROUP_FRAMES=30 MOQT_FRAME_SUBGROUPS=1
export MOQT_DELIVERY_TIMEOUT_MS=150 MOQT_ALLOW_POLICY_TERMINATION=1
export MOQT_RECEIVE_WINDOW=262144 MOQT_STREAM_RECEIVE_WINDOW=65536 MOQT_MAX_UNI_STREAMS=64
[[ -n "$cap" ]] && export MOQT_EGRESS_MBPS=$cap

order=(stock ours)
[[ "$repeat" == 2 ]] && order=(ours stock)
dependency=()
{
  echo "case=$case_id repeat=$repeat job_script=$job_script submitted=$(date -u +%FT%TZ)"
  echo "commit=$(git rev-parse HEAD)"
  echo "shared: $(env | grep '^MOQT_' | sort | tr '\n' ' ')"
} > "$pair_dir/settings.txt"

for relay in "${order[@]}"; do
  job=$(
    if [[ "$relay" == stock ]]; then
      export MOQT_RELAY_BINARY="$stock_binary"
    else
      export MOQT_RELAY_BINARY="$ours_binary" MOQT_BUILD_MANIFEST="$ours_manifest"
      export MOQT_SCHEDULER=drr MOQT_APPLICATION_MBPS="$ours_rate"
      export MOQT_SESSION_BUFFER_BYTES=16777216 MOQT_GLOBAL_BUFFER_BYTES=16777216
      export MOQT_GLOBAL_RESERVATION=object MOQT_MAX_GROUP_BYTES=32768
      export MOQT_MAX_SUBGROUP_AGE_MS=145 MOQT_SUBGROUP_TIMEOUT_ACTION=skip
    fi
    echo "$relay: $(env | grep -E '^MOQT_(RELAY_BINARY|SCHEDULER|APPLICATION_MBPS|EGRESS_MBPS|SUBGROUP_TIMEOUT_ACTION)=' | sort | tr '\n' ' ')" \
      >> "$pair_dir/settings.txt"
    sbatch --parsable --export=ALL --job-name="moqt-$relay-$case_id" \
      ${dependency[@]+"${dependency[@]}"} "$job_script"
  )
  job=${job%%;*}
  echo "$job" > "$pair_dir/$relay.id"
  echo "$relay job: $job"
  dependency=("--dependency=afterany:$job")
done
echo "Pair directory: $pair_dir"
