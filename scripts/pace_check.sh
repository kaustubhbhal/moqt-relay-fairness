#!/usr/bin/env bash
# Summarize finished PACE pairs. Run from the repo root on the login node:
#   scripts/pace_check.sh results/B12-1-r1.*        # one or more pair directories
#   scripts/pace_check.sh                           # newest pair of every case
#
# For each relay it prints the job state, the relay settings that matter, peak
# relay RSS, Jain fairness across viewers and one line per viewer. In capped (B)
# runs it also prints the egress counters: `throttled` should be near 0 for ours
# (DRR decides who sends), while stock is limited only by the egress shaper.
set -uo pipefail
cd "$(git rev-parse --show-toplevel)"

pairs=("$@")
if [[ ${#pairs[@]} -eq 0 ]]; then
  for c in M1-0 M1-4 M4-0 M4-4 B32-0 B32-1 B12-0 B12-1; do
    newest=$(ls -td results/"$c"-r[123].* 2>/dev/null | head -1)
    [[ -n "$newest" ]] && pairs+=("$newest")
  done
fi

for d in "${pairs[@]}"; do
  echo "=== $d"
  for relay in stock ours; do
    [[ -r "$d/$relay.id" ]] || { echo "$relay: no job id"; continue; }
    id=$(cat "$d/$relay.id")
    state=$(sacct -n -X -j "$id" --format=State,ExitCode 2>/dev/null | xargs)
    if ! python3 scripts/analyze_ice_isolation.py "results/ice-$id" --warmup 5 > /dev/null 2> "results/ice-$id.check.err"; then
      echo "$relay $id [$state]: not analyzable ($(tail -1 "results/ice-$id.check.err" 2>/dev/null))"
      echo "    see logs/ice-$id.out and results/ice-$id/*.failed.json"
      continue
    fi
    rm -f "results/ice-$id.check.err"
    python3 - "$relay" "$id" "$state" <<'PY'
import json, sys
relay, job, state = sys.argv[1:]
s = json.load(open(f"results/ice-{job}/isolation-summary.json"))
c = s["configuration"]
m = s.get("metric_maxima", {})
def metric(prefix):
    return sum(v for k, v in m.items() if k.split("{")[0] == prefix)
rss = s.get("peak_relay_rss_bytes")
parts = [f"{relay} {job} [{state}]",
         f"sched={c.get('scheduler', '-')}",
         f"app={c.get('application_mbps', '-')}",
         f"egress={c.get('egress_mbps', '-')}",
         f"action={c.get('subgroup_timeout_action') if relay == 'ours' else '-'}",
         f"RSS={rss / 2**20:.1f}MiB" if rss else "RSS=?",
         f"Jain={s.get('jain_session_throughput', float('nan')):.3f}"]
print(" ".join(parts))
if c.get("egress_mbps"):
    udp = metric("moq_relay_egress_udp_bytes_total")
    print(f"    egress: {udp * 8 / 1e6 / c['duration']:.2f} Mbps UDP over {c['duration']:.0f}s,"
          f" throttled={metric('moq_relay_egress_throttled_total'):.0f}")
paused = c.get("stall_clients", 0)
multi = c.get("extra_track_clients", 0)
for v in s["clients"]:
    tags = []
    if v["client"] < multi: tags.append("all-tracks")
    if v["client"] < paused: tags.append("paused")
    print(f"    viewer {v['client']}: {v['objects']:5} objects {v['throughput_mbps']:6.2f} Mbps"
          f"  term={v['terminated_subscriptions']}  {' '.join(tags)}")
PY
  done
done
