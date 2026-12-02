#!/usr/bin/env python3
"""One row per archived memory run, for slides, papers and plots.

Reads every run under results/memory/DATE/<experiment>/ (local runner and worker
layouts) and writes all-runs.csv and all-runs.json beside them. Freshness uses the
150 ms threshold: every archived run shares one host clock (the Mac, or the one
Docker VM all four roles ran in).
"""
import argparse
import csv
import json
import statistics
from pathlib import Path

from memory_pressure import load_run, summarize, events

EXPERIMENTS = {
    "docker": "Docker, relay cgroup limit",
    "matrix-0006": "Local matrix: stock vs 0006",
    "matrix": "Local matrix: stock vs 0005",
    "leak-probe": "Constant-stall leak probe",
    "exploratory": "Exploratory and smoke runs",
}
COLUMNS = ["experiment", "run", "relay", "patch", "policy", "relay_memory_limit_mib", "stalled_viewers",
           "tracks_per_stalled_viewer", "healthy_viewers", "stall_stagger_s", "completed", "relay_killed",
           "relay_exit", "oom_kills", "killed_at_s", "stalled_at_kill", "baseline_rss_mib", "peak_rss_mib",
           "rss_growth_per_stalled_viewer_mib", "stored_payload_peak_mib", "healthy_min_fresh_fps",
           "healthy_max_gap_ms", "healthy_p99_fresh_age_ms", "stalled_recovered", "recovery_median_ms",
           "recovery_worst_ms", "client_errors", "terminated_subscriptions"]


def describe(run, experiment):
    data = load_run(run)
    s = summarize(run, clocks_verified=True)
    config = data["config"]
    patch, limit = None, None
    if data["layout"] == "local":
        manifest = json.loads((run / "manifest.json").read_text())
        patch = (manifest.get("variant_build") or {}).get("patch_sha256")
    elif (run / "launcher.json").exists():
        launcher = json.loads((run / "launcher.json").read_text())
        patch = launcher.get("patch_sha256")
        limit = launcher.get("relay_memory_max")
    records = data["records"]
    t0 = min(e["timestamp_unix_us"] for e in records if e.get("type") == "ready")
    killed_at = stalled_at = None
    exit_event = next((e for e in events(run / "relay/worker.jsonl") if e.get("event") == "child_exit"), None) \
        if data["layout"] != "local" else None
    if exit_event is not None:
        at = exit_event["time_unix"] * 1e6
        killed_at = round((at - t0) / 1e6, 1)
        stalled_at = sum(e.get("type") == "stall_begin" and e["timestamp_unix_us"] <= at for e in records) \
            - sum(e.get("type") == "stall_end" and e["timestamp_unix_us"] <= at for e in records)
    stalled = [c for c in s["clients_detail"] if c["cohort"] == "stalled"]
    recoveries = [c["recovery_ms"] for c in stalled if c["recovery_ms"] is not None]
    rnd = lambda v, d=1: None if v is None else round(v, d)
    return {
        "experiment": EXPERIMENTS.get(experiment, experiment), "run": run.name, "relay": s["relay"],
        "patch": (patch or "")[:16] or None, "policy": s["policy"],
        "relay_memory_limit_mib": None if limit in (None, "max") else round(limit / 2**20),
        "stalled_viewers": len(stalled), "tracks_per_stalled_viewer": max((c["tracks"] for c in stalled), default=0),
        "healthy_viewers": s["clients"] - len(stalled), "stall_stagger_s": float(config.get("stall_stagger") or 0),
        "completed": s["failure"] is None, "relay_killed": s["relay_exit"] == -9 or bool(s["oom_kills"]),
        "relay_exit": s["relay_exit"], "oom_kills": s["oom_kills"], "killed_at_s": killed_at if s["relay_exit"] == -9 else None,
        "stalled_at_kill": stalled_at if s["relay_exit"] == -9 else None,
        "baseline_rss_mib": rnd(s["baseline_rss_mib"]), "peak_rss_mib": rnd(s["peak_rss_mib"]),
        "rss_growth_per_stalled_viewer_mib": rnd(s["rss_growth_per_stalled_viewer_mib"], 2),
        "stored_payload_peak_mib": rnd(s["stored_payload_peak_mib"], 2),
        "healthy_min_fresh_fps": rnd(s["healthy_min_fresh_fps"]), "healthy_max_gap_ms": rnd(s["healthy_max_gap_ms"], 0),
        "healthy_p99_fresh_age_ms": rnd(s["healthy_p99_fresh_age_ms"], 0),
        "stalled_recovered": len(recoveries),
        "recovery_median_ms": rnd(statistics.median(recoveries), 0) if recoveries else None,
        "recovery_worst_ms": rnd(max(recoveries), 0) if recoveries else None,
        "client_errors": s["client_errors"], "terminated_subscriptions": s["terminated_subscriptions"],
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("archive", type=Path, nargs="?",
                   default=Path(__file__).resolve().parents[1] / "results/memory/2026-12-01")
    args = p.parse_args()
    rows = []
    for experiment in EXPERIMENTS:
        folder = args.archive / experiment
        if not folder.is_dir():
            continue
        schedule = json.loads((folder / "schedule.json").read_text())["runs"]
        for entry in schedule:
            run = folder / (entry["directory"] if isinstance(entry, dict) else f"{entry[1]}-r{entry[0]}")
            rows.append(describe(run, experiment))
            print(f"{rows[-1]['experiment']:30} {run.name:40} peak {rows[-1]['peak_rss_mib']} MiB"
                  f"{'  KILLED' if rows[-1]['relay_killed'] else ''}", flush=True)
    with (args.archive / "all-runs.csv").open("w", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    (args.archive / "all-runs.json").write_text(json.dumps(rows, indent=1) + "\n")
    print(args.archive / "all-runs.csv")


if __name__ == "__main__":
    main()
