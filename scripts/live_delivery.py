#!/usr/bin/env python3
"""Compare DRR and opt-in live forwarding over real QUIC. Evaluate every requested track."""
import argparse
import hashlib
import json
import random
import subprocess
import sys
from pathlib import Path

from isolation_experiment import percentile, read_events, summarize_run

ROOT = Path(__file__).resolve().parents[1]
FRESH_MS = 150
MAX_GAP_MS = 500
MIN_FPS = 4
WARMUP = 2
CASES = {
    "drr": ("drr", 0, 1),
    "latest": ("latest", 0, 1),
    "drr-paused": ("drr", 1, 1),
    "latest-paused": ("latest", 1, 1),
    "link-drr": ("drr", 0, 1),
    "link-latest": ("latest", 0, 1),
    "subgroups-drr-paused": ("drr", 1, 30),
    "subgroups-latest": ("latest", 0, 30),
    "subgroups-latest-paused": ("latest", 1, 30),
    "timeout-paused": ("skip", 1, 1),
    "one-second-groups": ("latest", 1, 30),
}


def track_result(objects, segments, resume):
    """Present only verified, newer frames. Include both edges of every active interval."""
    frames = []
    greatest = -1
    for e in sorted(objects, key=lambda x: x["received_unix_us"]):
        if e["media_bytes"] <= 0:
            raise ValueError("expected a verified JPEG")
        if e["seq"] > greatest:
            greatest = e["seq"]
            if 0 <= e["latency_ms"] <= FRESH_MS:
                frames.append(e)
    gaps, ages, counts, response = [], [], [], None
    fresh_display_us = 0
    for left, right in segments:
        if right <= left:
            raise ValueError("empty measurement interval")
        accepted = [
            e
            for e in frames
            if left <= e["received_unix_us"] < right
            and (left != resume or e["sent_unix_us"] >= resume)
        ]
        # The last rendered picture ages between arrivals. Measure how long
        # a newly received fresh frame can actually keep a display within 150 ms.
        covered_until = left
        for frame in accepted:
            available = max(frame["received_unix_us"], covered_until)
            expires = min(right, frame["sent_unix_us"] + FRESH_MS * 1000)
            fresh_display_us += max(0, expires - available)
            covered_until = max(covered_until, expires)
        times = [left, *(e["received_unix_us"] for e in accepted), right]
        gaps.extend((b - a) / 1000 for a, b in zip(times, times[1:]))
        ages.extend(e["latency_ms"] for e in accepted)
        counts.append(len(accepted))
        if left == resume and accepted:
            response = (accepted[0]["received_unix_us"] - resume) / 1000
    seconds = sum(b - a for a, b in segments) / 1e6
    fps = sum(counts) / seconds
    return {
        "active_seconds": seconds,
        "fresh_frames": sum(counts),
        "fresh_fps": fps,
        "active_time_with_frame_within_150ms": fresh_display_us / (seconds * 1e6),
        "max_gap_ms": max(gaps),
        "p99_fresh_frame_age_ms": percentile(ages, 0.99),
        "post_resume_ms": response,
        "passes": fps >= MIN_FPS
        and max(gaps) <= MAX_GAP_MS
        and (resume is None or response is not None),
    }


def evaluate_tracks(result, records, warmup=WARMUP):
    tracks = []
    for c in result["clients"]:
        events = [e for e in records if e.get("client") == c["client"]]
        (ready,) = [e for e in events if e["type"] == "ready"]
        (complete,) = [e for e in events if e["type"] == "complete"]
        start = ready["timestamp_unix_us"] + warmup * 1_000_000
        end = min(
            complete["timestamp_unix_us"],
            ready["timestamp_unix_us"] + round(ready["duration"] * 1e6),
        )
        resume = None
        segments = [(start, end)]
        if c["cohort"] == "stalled":
            (pause,) = [
                e["timestamp_unix_us"] for e in events if e["type"] == "stall_begin"
            ]
            (resume,) = [
                e["timestamp_unix_us"] for e in events if e["type"] == "stall_end"
            ]
            segments = [(start, pause), (resume, end)]
        expected = [e["track"] for e in events if e["type"] == "track_ready"]
        if len(set(expected)) != c["tracks"]:
            raise ValueError("unexpected subscription count")
        for name in expected:
            obs = [e for e in events if e["type"] == "object" and e["track"] == name]
            tracks.append(
                dict(
                    client=c["client"],
                    track=name,
                    **track_result(obs, segments, resume),
                )
            )
    return tracks


def analyze(directory):
    result = summarize_run(directory, WARMUP, save=False)
    tracks = evaluate_tracks(result, read_events(directory / "subscribers.jsonl"))
    if len(tracks) != 7:
        raise ValueError("expected seven measured subscriptions")
    return {
        "passes": all(t["passes"] for t in tracks)
        and result["terminated_subscriptions"] == 0,
        "tracks": tracks,
        "terminations": result["terminated_subscriptions"],
        "jain": result["jain_session_throughput"],
        "total_mbps": result["aggregate_throughput_mbps"],
        "timely_mbps": sum(c["timely_mbps"] for c in result["clients"]),
        "rss_peak": result["peak_relay_rss_bytes"],
        "stored_peak": result["resource_metric_maxima"][
            "moq_relay_peak_stored_payload_bytes"
        ],
        "publisher_fps": result["publisher_objects_per_second"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--cases", nargs="+", choices=CASES, default=list(CASES))
    parser.add_argument("--budget-mib", type=int, choices=[16, 48], default=16)
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()
    build = json.loads(args.manifest.read_text())
    if args.repeats < 1 or len(set(args.cases)) != len(args.cases):
        parser.error("use distinct cases and positive repeats")
    fixture = ROOT / "fixtures/live-frames.bin"
    args.out.mkdir(parents=True, exist_ok=False)
    rng = random.Random(4251)
    runs = []
    for rep in range(1, args.repeats + 1):
        order = args.cases.copy()
        rng.shuffle(order)
        runs.extend(
            {"case": case, "repeat": rep, "directory": f"{case}-r{rep}"}
            for case in order
        )
    (args.out / "schedule.json").write_text(
        json.dumps(
            {
                "seed": 4251,
                "fresh_ms": FRESH_MS,
                "max_gap_ms": MAX_GAP_MS,
                "min_fps": MIN_FPS,
                "warmup": WARMUP,
                "budget_mib": args.budget_mib,
                "fixture_sha256": hashlib.sha256(fixture.read_bytes()).hexdigest(),
                "runs": runs,
            },
            indent=2,
        )
        + "\n"
    )
    rows = []
    for run in runs:
        policy, stalled, group = CASES[run["case"]]
        out = (args.out / run["directory"]).resolve()
        command = [
            sys.executable,
            str(ROOT / "scripts/run_local.py"),
            "--duration",
            "12",
            "--clients",
            "4",
            "--tracks",
            "4",
            "--extra-track-clients",
            "1",
            "--stall-after",
            "4",
            "--stall-for",
            "2",
            "--stall-clients",
            str(stalled),
            "--application-mbps",
            "12",
            "--scheduler",
            "drr",
            "--global-reservation",
            "object",
            "--global-buffer-bytes",
            str(args.budget_mib * 1024**2),
            "--session-buffer-bytes",
            str(args.budget_mib * 1024**2),
            "--max-group-bytes",
            str(
                32768 if group == 1 or run["case"].startswith("subgroups-") else 524288
            ),
            "--group-frames",
            str(group),
            "--frame-file",
            str(fixture),
            "--delivery-timeout-ms",
            "150",
            "--allow-subgroup-reset",
            "--allow-policy-termination",
            "--receive-window",
            "262144",
            "--stream-receive-window",
            "65536",
            "--max-uni-streams",
            "64",
            "--relay-binary",
            build["binary"],
            "--load-binary",
            build["client_binary"],
            "--variant-build-manifest",
            str(args.manifest.resolve()),
            "--out",
            str(out),
        ]
        if run["case"].startswith("link-"):
            command.extend(["--viewer-link-mbps", "2"])
        if run["case"].startswith("subgroups-"):
            command.append("--frame-subgroups")
        if policy != "drr":
            command.extend(
                ["--subgroup-timeout-action", policy, "--max-subgroup-age-ms", "145"]
            )
        rc = subprocess.run(command, cwd=ROOT).returncode
        row = analyze(out) if rc == 0 else {"passes": False, "run_exit_code": rc}
        rows.append(dict(**run, **row))
        (args.out / "summary.json").write_text(json.dumps(rows, indent=2) + "\n")
        print(run["directory"], row["passes"], flush=True)


if __name__ == "__main__":
    main()
