#!/usr/bin/env bash
# Submit one stock job and one 0005 job of the staggered-stall memory workload.
#
#   scripts/submit_memory_pair.sh LABEL REPEAT MEMORY [skip|latest]
#
# MEMORY is Slurm's per-node memory request, e.g. 32G for the unconstrained
# calibration and 2G for the out-of-memory comparison. It overrides the
# job script's --mem on every node, so check that the publisher and generator
# peaks in their memory.jsonl stay well below it. Run from the repository root
# after building as in docs/relay-out-of-memory.md (stock plus .local/ice-0006.json;
# set MEM_OURS_MANIFEST to compare another cumulative patch, e.g. .local/ice-0005.json).
#
# Workload knobs (environment, defaults in brackets): MEM_STALLED [64] viewers
# that each watch every track and then stop reading, MEM_HEALTHY [8] viewers on
# track 0 throughout, MEM_TRACKS [16], MEM_STAGGER [5] seconds between stalled
# viewers joining, MEM_RESUME [15] seconds each stalled viewer reads after resuming.
set -euo pipefail
label=${1:?label} repeat=${2:?repeat} memory=${3:?per-node memory, e.g. 2G} action=${4:-skip}
case "$repeat" in 1|2|3) ;; *) echo "repeat must be 1, 2 or 3" >&2; exit 1 ;; esac
case "$action" in skip|latest) ;; *) echo "action must be skip or latest" >&2; exit 1 ;; esac
stalled=${MEM_STALLED:-64} healthy=${MEM_HEALTHY:-8} tracks=${MEM_TRACKS:-16}
stagger=${MEM_STAGGER:-5} resume=${MEM_RESUME:-15}
# Every stalled viewer must still be paused when the last one stops reading.
stall_after=3
stall_for=$(python3 -c "import sys; print(float(sys.argv[1]) * (int(sys.argv[2]) - 1) + 15)" "$stagger" "$stalled")
duration=$(python3 -c "import sys; print(3 + float(sys.argv[1]) + int(sys.argv[2]))" "$stall_for" "$resume")
ours_manifest=${MEM_OURS_MANIFEST:-.local/ice-0006.json}
test -r "$ours_manifest" || { echo "build first: missing $ours_manifest" >&2; exit 1; }
pair_dir=$(mktemp -d "$PWD/results/mem-${label}-r${repeat}.XXXXXX")
echo "Pair directory: $pair_dir"
(
  for key in ${!MOQT_@}; do unset "$key"; done
  manifest_value() {
    python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$ours_manifest" "$1"
  }
  export MOQT_LOAD_BINARY; MOQT_LOAD_BINARY=$(manifest_value client_binary)
  export MOQT_FRAME_FILE="$PWD/fixtures/live-frames.bin"
  export MOQT_CLIENTS=$((stalled + healthy)) MOQT_TRACKS="$tracks" MOQT_EXTRA_TRACK_CLIENTS="$stalled"
  export MOQT_STALL_CLIENTS="$stalled" MOQT_STALL_STAGGER="$stagger"
  export MOQT_STALL_AFTER="$stall_after" MOQT_STALL_FOR="$stall_for" MOQT_DURATION="$duration"
  export MOQT_BITRATE=4000000 MOQT_FPS=30 MOQT_GROUP_FRAMES=30 MOQT_FRAME_SUBGROUPS=1
  export MOQT_DELIVERY_TIMEOUT_MS=150 MOQT_ALLOW_POLICY_TERMINATION=1
  export MOQT_RECEIVE_WINDOW=262144 MOQT_STREAM_RECEIVE_WINDOW=65536 MOQT_MAX_UNI_STREAMS=64
  stock_binary="$PWD/.local/ice-stock/release/moq-relay-ietf"
  ours_binary=$(manifest_value binary)
  manifest=$(manifest_value manifest_path)
  test -x "$MOQT_LOAD_BINARY" && test -x "$stock_binary" && test -x "$ours_binary"
  python3 - "$pair_dir/settings.json" "$memory" "$action" "$ours_manifest" <<'PY'
import json, os, sys
json.dump({"memory_per_node": sys.argv[2], "ours_action": sys.argv[3], "ours_manifest": sys.argv[4],
           **{k: v for k, v in os.environ.items() if k.startswith("MOQT_")}},
          open(sys.argv[1], "w"), indent=1)
PY
  order=(stock ours)
  if [[ "$repeat" == 2 ]]; then order=(ours stock); fi
  dependency=()
  for relay in "${order[@]}"; do
    job=$(
      if [[ "$relay" == stock ]]; then
        export MOQT_RELAY_BINARY="$stock_binary"
      else
        export MOQT_RELAY_BINARY="$ours_binary" MOQT_BUILD_MANIFEST="$manifest"
        # Offered media peaks near 16 Mbit/s healthy + a few 64 Mbit/s bundles;
        # keep the DRR rate well above it so bandwidth never binds.
        export MOQT_SCHEDULER=drr MOQT_APPLICATION_MBPS=2048
        export MOQT_SESSION_BUFFER_BYTES=16777216 MOQT_GLOBAL_BUFFER_BYTES=16777216
        export MOQT_GLOBAL_RESERVATION=object MOQT_MAX_GROUP_BYTES=32768
        export MOQT_MAX_SUBGROUP_AGE_MS=145 MOQT_SUBGROUP_TIMEOUT_ACTION="$action"
      fi
      sbatch --parsable --export=ALL --mem="$memory" --time=00:45:00 \
        --job-name="moqt-mem-$relay" ${dependency[@]+"${dependency[@]}"} scripts/ice.slurm
    )
    job=${job%%;*}
    echo "$job" > "$pair_dir/$relay.id"
    echo "$relay job: $job (mem $memory per node)"
    dependency=("--dependency=afterany:$job")
  done
)
