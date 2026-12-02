#!/usr/bin/env bash
# Run one stock and one 0006 trial of the staggered-stall workload in Docker,
# with only the relay limited to MEMORY (e.g. 2G, or max for calibration).
#
#   docker build -f docker/Dockerfile -t moqt-memory .     # once, from the repo root
#   scripts/docker_memory_pair.sh LABEL REPEAT MEMORY [extra docker_memory_run.py args]
#
# Repeat 2 runs ours first. Results land in results/docker/LABEL-rREPEAT-{stock,ours}-*.
# The repository is mounted at /work so scripts and fixtures come from this
# checkout; the relay and client binaries come from the image.
set -euo pipefail
label=${1:?label} repeat=${2:?repeat} memory=${3:?relay memory limit, e.g. 2G or max}
shift 3
image=${MEM_IMAGE:-moqt-memory}
case "$repeat" in 1|2|3) ;; *) echo "repeat must be 1, 2 or 3" >&2; exit 1 ;; esac
order=(stock ours)
if [[ "$repeat" == 2 ]]; then order=(ours stock); fi
mkdir -p results/docker
for relay in "${order[@]}"; do
  echo "== $label r$repeat: $relay relay, memory.max $memory"
  docker run --rm --init --privileged --cgroupns=private \
    -v "$PWD:/work" -w /work "$image" \
    python3 scripts/docker_memory_run.py --relay "$relay" --relay-memory "$memory" \
      --label "$label-r$repeat" --out /work/results/docker "$@"
done
