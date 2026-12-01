#!/usr/bin/env python3
"""What do viewers who stop reading cost a relay, and who loses service when it runs out of memory?

Analyzes local (run_local.py) and PACE (ice_worker.py) run directories, including
runs where the relay died. A dead relay is an outcome: viewers keep their planned
observation window, so the silence after the failure counts against them.
"""
import argparse
import gzip
import json
import math
import statistics
from pathlib import Path

from live_delivery import FRESH_MS, track_result

WARMUP_S = 2
# Stock forwards at most this many subgroups per subscription at once
# (MAX_CONCURRENT_SUBGROUPS in moq-transport/src/session/subscribed.rs).
STOCK_SUBGROUP_TASKS = 128


def events(path):
    """Read plain or gzip JSONL. Ignore one truncated final line from a killed writer."""
    path = Path(path)
    if not path.exists():
        gz = path.with_name(path.name + ".gz")
        if not gz.exists():
            return []
        path = gz
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt") as stream:
        lines = stream.read().split("\n")
    out = []
    for index, line in enumerate(lines):
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            if index == len(lines) - 1:
                break  # partial write at the moment the process died
            raise
    return out


def prometheus(text):
    values = {}
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        name, _, raw = line.rpartition(" ")
        try:
            value = float(raw)
        except ValueError:
            continue
        base = name.split("{", 1)[0]
        # Labeled per-session gauges: keep the largest session.
        values[base] = max(value, values.get(base, value))
    return values


def load_run(run):
    """Normalize local and PACE layouts into one structure."""
    run = Path(run)
    if (run / "subscribers.jsonl").exists() or (run / "subscribers.jsonl.gz").exists():
        manifest = json.loads((run / "manifest.json").read_text())
        config = manifest["config"]
        records = events(run / "subscribers.jsonl")
        rss = [(s["timestamp_unix_us"], s["rss_bytes"]) for s in events(run / "process.jsonl")
               if s.get("role") == "relay" and s.get("rss_bytes")]
        metrics = [(m["timestamp_unix_us"], prometheus(m["text"])) for m in events(run / "metrics.jsonl")]
        failure = None if manifest["status"] == "complete" else manifest.get("error", manifest["status"])
        relay_exit = manifest.get("observed_exit_codes", {}).get("relay")
        cgroup = []
        layout = "local"
        policy_flags = {"--scheduler", "--application-mbps", "--subgroup-timeout-action",
                        "--session-buffer-bytes", "--global-buffer-bytes", "--max-group-bytes"}
        relay_kind = "ours" if policy_flags & set(manifest["commands"]["relay"]) else "stock"
    elif (run / "relay").is_dir():
        metadata = json.loads((run / "relay/metadata.json").read_text())
        config = metadata["configuration"]
        records = [e for i in (0, 1) for e in events(run / f"subscribers-{i}/stdout.jsonl")]
        # memory.jsonl is written directly to shared storage and survives a step kill;
        # process.jsonl is copied from node-local storage only on an orderly exit.
        cgroup = events(run / "relay/memory.jsonl")
        rss = [(s["timestamp_unix_us"], s["rss_bytes"]) for s in events(run / "relay/process.jsonl")
               if s.get("rss_bytes")] or [(s["timestamp_unix_us"], s["rss_bytes"]) for s in cgroup
                                         if s.get("rss_bytes")]
        metrics = [(round(m["time_unix"] * 1e6), prometheus(m["prometheus"]))
                   for m in events(run / "relay/metrics.jsonl")]
        failed = sorted(run.glob("*.failed.json"))
        failure = "; ".join(f"{p.name}: {json.loads(p.read_text()).get('error')}" for p in failed) or None
        if failure is None and not (run / "stop.json").exists():
            failure = "run ended without a stop marker (job killed?)"
        relay_exit = next((e.get("returncode") for e in events(run / "relay/worker.jsonl")
                           if e.get("event") == "child_exit"), None)
        layout = "pace"
        relay_kind = "ours" if metadata.get("relay_policy_flags") else "stock"
    else:
        raise ValueError(f"{run} is neither a run_local.py nor an ice_worker.py result")
    return dict(run=str(run.resolve()), layout=layout, config=config, records=records, rss=rss,
                metrics=metrics, failure=failure, relay_exit=relay_exit, cgroup=cgroup,
                relay_kind=relay_kind)


def client_view(records, client, warmup):
    mine = [e for e in records if e.get("client") == client]
    ready = next(e for e in mine if e.get("type") == "ready" and e.get("role") == "subscriber")
    complete = next((e for e in mine if e.get("type") == "complete"), None)
    start = ready["timestamp_unix_us"] + warmup * 1_000_000
    # Keep the planned window even if the relay died: missing frames count as gaps.
    end = ready["timestamp_unix_us"] + round(ready["duration"] * 1e6)
    pause = next((e["timestamp_unix_us"] for e in mine if e.get("type") == "stall_begin"), None)
    resume = next((e["timestamp_unix_us"] for e in mine if e.get("type") == "stall_end"), None)
    if pause is not None and resume is None:
        resume = end  # never resumed before the run ended
    if pause is None:
        segments, resume_at = [(start, end)], None
    elif resume >= end:
        segments, resume_at = [(start, max(start + 1, pause))], None
    else:
        segments, resume_at = [(start, max(start + 1, pause)), (resume, end)], resume
    tracks = [e["track"] for e in mine if e.get("type") == "track_ready"] or ["video"]
    per_track = []
    for track in tracks:
        objects = [e for e in mine if e.get("type") == "object" and e.get("track", "video") == track]
        per_track.append({"track": track, **track_result(objects, segments, resume_at)})
    recovered = [t["post_resume_ms"] for t in per_track]
    return {
        "client": client,
        "cohort": ready.get("cohort"),
        "tracks": len(tracks),
        "ready_us": ready["timestamp_unix_us"],
        "pause_us": pause,
        "resume_us": resume,
        "completed": complete is not None,
        "errors": [e.get("error") for e in mine if e.get("type") == "client_error"],
        "terminated_subscriptions": sum(e.get("type") == "subscription_terminated" for e in mine),
        "min_fresh_fps": min(t["fresh_fps"] for t in per_track),
        "max_gap_ms": max(t["max_gap_ms"] for t in per_track),
        "p99_fresh_age_ms": max((t["p99_fresh_frame_age_ms"] or 0) for t in per_track),
        # Every track must show a fresh frame published after the viewer resumed.
        "recovery_ms": (max(recovered) if all(r is not None for r in recovered) else None)
        if resume_at is not None else None,
        "per_track": per_track,
    }


def summarize(run, warmup=WARMUP_S, clocks_verified=None):
    data = load_run(run)
    records, config = data["records"], data["config"]
    if clocks_verified is None:
        clocks_verified = data["layout"] == "local"  # one host, one wall clock
    if not clocks_verified:
        # Publisher and viewers are on different hosts. Without a measured clock
        # bound, count every newer picture: rates and gaps stay receiver-local.
        records = [{**e, "latency_ms": 0} if e.get("type") == "object" else e for e in records]
    readies = sorted({e["client"] for e in records if e.get("type") == "ready" and e.get("role") == "subscriber"})
    t0 = min(e["timestamp_unix_us"] for e in records if e.get("type") == "ready")
    clients = [client_view(records, c, warmup) for c in readies]
    healthy = [c for c in clients if c["cohort"] == "healthy"]
    stalled = [c for c in clients if c["cohort"] == "stalled"]
    rss = data["rss"]
    peak_t, peak = max(rss, key=lambda s: s[1]) if rss else (None, None)
    baseline = statistics.median(v for t, v in rss if t <= t0 + 2e6) if any(t <= t0 + 2e6 for t, _ in rss) else None
    metric_peaks = {}
    for _, values in data["metrics"]:
        for name, value in values.items():
            metric_peaks[name] = max(value, metric_peaks.get(name, value))
    frame_bytes = int(config.get("bitrate", 4_000_000)) // (8 * int(config.get("fps", 30)))
    stalled_subscriptions = sum(c["tracks"] for c in stalled)
    stagger = float(config.get("stall_stagger") or 0)
    disjoint = stagger * int(config.get("fps", 30)) >= STOCK_SUBGROUP_TASKS
    per_subscription = STOCK_SUBGROUP_TASKS * frame_bytes if config.get("frame_subgroups") else None
    return {
        "run": data["run"],
        "layout": data["layout"],
        "relay": data["relay_kind"],
        "policy": config.get("subgroup_timeout_action") if data["relay_kind"] == "ours" else None,
        "failure": data["failure"],
        "relay_exit": data["relay_exit"],
        "clients": len(clients),
        "stalled_viewers": len(stalled),
        "stalled_subscriptions": stalled_subscriptions,
        "baseline_rss_mib": baseline / 2**20 if baseline else None,
        "peak_rss_mib": peak / 2**20 if peak else None,
        "peak_rss_at_s": (peak_t - t0) / 1e6 if peak_t else None,
        "final_rss_mib": rss[-1][1] / 2**20 if rss else None,
        "rss_growth_per_stalled_viewer_mib": ((peak - baseline) / len(stalled) / 2**20)
        if peak and baseline and stalled else None,
        "stored_payload_peak_mib": metric_peaks.get("moq_relay_peak_stored_payload_bytes", math.nan) / 2**20
        if "moq_relay_peak_stored_payload_bytes" in metric_peaks else None,
        "memory_limit_mib": next((s["cgroup"]["limit_bytes"] / 2**20 for s in data["cgroup"]
                                  if (s.get("cgroup") or {}).get("limit_bytes")), None),
        "cgroup_peak_mib": max(((s.get("cgroup") or {}).get("peak_bytes") or
                                (s.get("cgroup") or {}).get("current_bytes") or 0
                                for s in data["cgroup"]), default=0) / 2**20 or None,
        "oom_kills": max(((s.get("cgroup") or {}).get("limit_events", (s.get("cgroup") or {}).get("events", {}))
                          .get("oom_kill", 0) for s in data["cgroup"]), default=None),
        "global_admission_rejections": metric_peaks.get("moq_relay_global_admission_rejections"),
        "session_budget_rejections": metric_peaks.get("moq_relay_session_budget_rejections"),
        # Upper bound on what stock can pin with one picture per subgroup; distinct
        # windows only when viewers stall at least 128 frames apart.
        "stock_pinned_payload_bound_mib": stalled_subscriptions * per_subscription / 2**20
        if per_subscription and disjoint else None,
        "healthy_min_fresh_fps": min((c["min_fresh_fps"] for c in healthy), default=None),
        "healthy_max_gap_ms": max((c["max_gap_ms"] for c in healthy), default=None),
        "healthy_p99_fresh_age_ms": max((c["p99_fresh_age_ms"] for c in healthy), default=None)
        if clocks_verified else None,
        "stalled_recovered": sum(c["recovery_ms"] is not None for c in stalled),
        "stalled_worst_recovery_ms": max((c["recovery_ms"] for c in stalled if c["recovery_ms"] is not None), default=None),
        "terminated_subscriptions": sum(c["terminated_subscriptions"] for c in clients),
        "client_errors": sum(len(c["errors"]) for c in clients),
        "fresh_ms": FRESH_MS if clocks_verified else None,
        "freshness": "publication to receipt within 150 ms" if clocks_verified
        else "clocks unverified: any newer picture counts; ages are not reported",
        "clients_detail": [{k: v for k, v in c.items() if k != "per_track"} for c in clients],
        "rss_series": [((t - t0) / 1e6, v / 2**20) for t, v in rss],
        "stored_series": [((t - t0) / 1e6, v["moq_relay_stored_payload_bytes"] / 2**20)
                          for t, v in data["metrics"] if "moq_relay_stored_payload_bytes" in v],
        "cgroup_series": data["cgroup"],
    }


def fmt(value, digits=1):
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("runs", nargs="+", type=Path)
    p.add_argument("--warmup", type=float, default=WARMUP_S)
    p.add_argument("--save", action="store_true", help="write memory-summary.json into each run")
    p.add_argument("--clocks-verified", action="store_true",
                   help="PACE only: publisher/viewer clock offset has been measured and is small")
    args = p.parse_args()
    rows = []
    for run in args.runs:
        summary = summarize(run, args.warmup, True if args.clocks_verified else None)
        if args.save:
            (run / "memory-summary.json").write_text(json.dumps(summary, indent=1) + "\n")
        rows.append(summary)
    columns = [("relay", "relay"), ("policy", "policy"), ("failure", "failed"),
               ("baseline_rss_mib", "base MiB"), ("peak_rss_mib", "peak MiB"),
               ("rss_growth_per_stalled_viewer_mib", "MiB/stalled"),
               ("stored_payload_peak_mib", "stored MiB"), ("stock_pinned_payload_bound_mib", "stock bound MiB"),
               ("healthy_min_fresh_fps", "healthy min fps"), ("healthy_max_gap_ms", "healthy gap ms"),
               ("stalled_recovered", "recovered"), ("stalled_worst_recovery_ms", "worst recovery ms"),
               ("terminated_subscriptions", "terminated"), ("client_errors", "errors")]
    print(" | ".join(title for _, title in columns))
    for row in rows:
        print(" | ".join(fmt(bool(row[key]) if key == "failure" else row[key]) for key, _ in columns))
        print("   ", row["run"])


if __name__ == "__main__":
    main()
