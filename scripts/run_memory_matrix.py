#!/usr/bin/env python3
"""Repeat the staggered-stall memory workload on stock and our relay in shuffled order."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import random
import statistics
import subprocess
import sys

from memory_pressure import summarize

ROOT = Path(__file__).resolve().parents[1]
ACTIONS = ["skip", "latest"]
POLICY = ["--scheduler", "drr", "--application-mbps", "2048",
          "--session-buffer-bytes", "16777216", "--global-buffer-bytes", "16777216",
          "--global-reservation", "object", "--max-group-bytes", "32768", "--max-subgroup-age-ms", "145"]
KEYS = ["peak_rss_mib", "rss_growth_per_stalled_viewer_mib", "stored_payload_peak_mib",
        "healthy_min_fresh_fps", "healthy_max_gap_ms", "stalled_worst_recovery_ms"]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--build-manifest", type=Path, required=True, help="0005 build with --build-client")
    p.add_argument("--stock-relay", type=Path, required=True)
    p.add_argument("--policies", nargs="+", default=["skip"], choices=ACTIONS)
    p.add_argument("--repeats", type=int, default=3)
    p.add_argument("--stalled", type=int, default=40)
    p.add_argument("--healthy", type=int, default=8)
    p.add_argument("--tracks", type=int, default=16)
    p.add_argument("--stagger", type=float, default=5)
    p.add_argument("--resume", type=float, default=12, help="seconds each stalled viewer reads after resuming")
    p.add_argument("--seed", type=int, default=4255)
    p.add_argument("--out", type=Path)
    args = p.parse_args()
    if args.repeats < 1 or args.stalled < 2 or args.healthy < 1 or not 1 <= args.tracks <= 16:
        p.error("need repeats >= 1, stalled >= 2, healthy >= 1 and 1..16 tracks")
    # A 128-picture window lasts 4.27 s at 30 frames/s; closer joins share media.
    if args.stagger * 30 < 128:
        p.error("stagger below 128/30 s makes stalled viewers share pinned subgroups")
    build_path = args.build_manifest.resolve()
    build = json.loads(build_path.read_text())
    stall_for = args.stagger * (args.stalled - 1) + 15
    duration = 3 + stall_for + args.resume
    workload = ["--clients", str(args.stalled + args.healthy), "--stall-clients", str(args.stalled),
                "--tracks", str(args.tracks), "--extra-track-clients", str(args.stalled),
                "--stall-stagger", f"{args.stagger:g}", "--stall-after", "3",
                "--stall-for", f"{stall_for:g}", "--duration", f"{duration:g}",
                "--frame-file", str(ROOT / "fixtures/live-frames.bin"), "--frame-subgroups",
                "--group-frames", "30", "--bitrate", "4000000", "--fps", "30",
                "--receive-window", "262144", "--stream-receive-window", "65536", "--max-uni-streams", "64",
                "--delivery-timeout-ms", "150", "--allow-subgroup-reset", "--allow-policy-termination",
                "--load-binary", build["client_binary"]]
    tag = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = (args.out or ROOT / "results" / f"local-memory-{tag}").resolve()
    out.mkdir(parents=True, exist_ok=False)
    rng = random.Random(args.seed)
    schedule = []
    for repeat in range(1, args.repeats + 1):
        relays = ["stock", *args.policies]
        rng.shuffle(relays)
        schedule += [{"repeat": repeat, "relay": relay, "directory": f"{relay}-r{repeat}"} for relay in relays]
    (out / "schedule.json").write_text(json.dumps(
        {"seed": args.seed, "workload": workload, "runs": schedule}, indent=2) + "\n")
    for index, run in enumerate(schedule, 1):
        print(f"[{index}/{len(schedule)}] {run['directory']}", flush=True)
        if run["relay"] == "stock":
            relay = ["--relay-binary", str(args.stock_relay.resolve())]
        else:
            relay = ["--relay-binary", build["binary"], "--variant-build-manifest", str(build_path),
                     *POLICY, "--subgroup-timeout-action", run["relay"]]
        command = [sys.executable, str(ROOT / "scripts/run_local.py"), *relay, *workload,
                   "--label", run["directory"], "--out", str(out / run["directory"])]
        # A failed run is an outcome to keep, not a reason to stop or retry.
        run["exit_code"] = subprocess.run(command, cwd=ROOT).returncode
        (out / "schedule.json").write_text(json.dumps(
            {"seed": args.seed, "workload": workload, "runs": schedule}, indent=2) + "\n")
    summaries = {}
    for run in schedule:
        summary = summarize(out / run["directory"])
        (out / run["directory"] / "memory-summary.json").write_text(json.dumps(summary, indent=1) + "\n")
        summaries.setdefault(run["relay"], []).append(
            {k: v for k, v in summary.items() if not k.endswith("_series") and k != "clients_detail"})
    medians = {relay: {key: statistics.median(r[key] for r in rows if r[key] is not None)
                       for key in KEYS if any(r[key] is not None for r in rows)}
               for relay, rows in summaries.items()}
    (out / "summary.json").write_text(json.dumps({"medians": medians, "runs": summaries}, indent=2) + "\n")
    print(json.dumps(medians, indent=2))
    print(out, flush=True)


if __name__ == "__main__":
    main()
