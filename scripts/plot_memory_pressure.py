#!/usr/bin/env python3
"""Relay memory and healthy viewers' frames over time, for matched stock and 0005 runs."""
import argparse
from collections import Counter
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

from memory_pressure import load_run

COLORS = {"stock": "#a4462f", "ours": "#176e83"}
# Used in order when runs are given explicit labels.
PALETTE = ["#a4462f", "#8f8a7d", "#176e83", "#5a4e9c"]


def series(run, clocks_verified):
    data = load_run(run)
    records = data["records"]
    t0 = min(e["timestamp_unix_us"] for e in records if e.get("type") == "ready")
    seconds = lambda us: (us - t0) / 1e6
    pauses = sorted(seconds(e["timestamp_unix_us"]) for e in records if e.get("type") == "stall_begin")
    resumes = sorted(seconds(e["timestamp_unix_us"]) for e in records if e.get("type") == "stall_end")
    healthy = {e["client"] for e in records if e.get("type") == "ready" and e.get("cohort") == "healthy"}
    end = max(seconds(e["timestamp_unix_us"] + round(e["duration"] * 1e6))
              for e in records if e.get("type") == "ready" and e["client"] in healthy)
    per_second, newest = Counter(), {}
    fresh = 150 if (clocks_verified or data["layout"] == "local") else float("inf")
    for e in sorted((e for e in records if e.get("type") == "object" and e["client"] in healthy),
                    key=lambda e: e["received_unix_us"]):
        key = (e["client"], e.get("track", "video"))
        if e["seq"] > newest.get(key, -1):
            newest[key] = e["seq"]
            if e["latency_ms"] <= fresh:
                per_second[int(seconds(e["received_unix_us"]))] += 1
    span = range(0, int(end))
    fps = [per_second[s] / len(healthy) for s in span]
    limit = next((s["cgroup"]["limit_bytes"] / 2**20 for s in data["cgroup"]
                  if (s.get("cgroup") or {}).get("limit_bytes")), None)
    return {
        "kind": data["relay_kind"],
        "rss": [(seconds(t), v / 2**20) for t, v in data["rss"]],
        "stalled": (pauses, resumes),
        "fps": (list(span), fps),
        "limit": limit,
        "failed": data["failure"] is not None,
        "last_rss_s": seconds(data["rss"][-1][0]) if data["rss"] else None,
        "fresh_label": "fresh frames/s (≤150 ms)" if fresh != float("inf") else "frames/s received",
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("runs", nargs="+", type=Path, help="matched run directories (stock and ours)")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--clocks-verified", action="store_true")
    p.add_argument("--title", default="Viewers who stop reading at different times")
    p.add_argument("--labels", nargs="+", help="one legend label per run, in order")
    args = p.parse_args()
    runs = [series(run, args.clocks_verified) for run in args.runs]
    if args.labels and len(args.labels) != len(runs):
        p.error("give one label per run")
    fig, (memory, frames) = plt.subplots(2, 1, figsize=(9.4, 6.4), sharex=True, layout="constrained",
                                         height_ratios=[3, 2])
    stalled_axis = memory.twinx()
    used = []
    for index, run in enumerate(runs):
        # Keep stock red and ours teal; a second run of the same kind takes the next free color.
        color = COLORS[run["kind"]]
        if color in used:
            color = next(c for c in PALETTE if c not in used)
        used.append(color)
        if args.labels:
            label = args.labels[index]
        else:
            label = "stock relay" if run["kind"] == "stock" else "our relay"
        x, y = zip(*run["rss"])
        memory.plot(x, y, color=color, lw=2, label=f"{label} RSS")
        if run["failed"] and run["last_rss_s"] is not None:
            memory.plot(run["last_rss_s"], y[-1], marker="X", ms=11, color=color, zorder=5)
            memory.annotate("relay killed", (run["last_rss_s"], y[-1]), textcoords="offset points",
                            xytext=(10, -16), color=color, fontsize=9)
        frames.plot(*run["fps"], color=color, lw=1.6, label=label)
    limit = next((run["limit"] for run in runs if run["limit"]), None)
    if limit and limit < 2**40:  # an unlimited cgroup reports no finite limit
        memory.axhline(limit, color="#555", ls="--", lw=1)
        memory.annotate(f"relay memory limit {limit / 1024:.1f} GiB", (1, limit),
                        xycoords=("axes fraction", "data"), textcoords="offset points",
                        xytext=(-4, 4), ha="right", fontsize=9, color="#555")
        memory.set_ylim(0, limit * 1.12)
    # A relay that died ends its viewers' schedule early; use the fullest one.
    pauses, resumes = max((run["stalled"] for run in runs), key=lambda pr: len(pr[0]) + len(pr[1]))
    times = sorted({0, *pauses, *resumes})
    count = [sum(p <= t for p in pauses) - sum(r <= t for r in resumes) for t in times]
    stalled_axis.step(times, count, where="post", color="#888", lw=1, ls=":")
    stalled_axis.set_ylabel("viewers stalled (dotted)", color="#666")
    stalled_axis.set_ylim(0, max(count + [1]) * 1.15)
    memory.set_ylabel("relay resident memory (MiB)")
    memory.set_ylim(bottom=0)
    memory.legend(loc="center right", frameon=False)
    memory.set_title(args.title, loc="left")
    frames.set_ylabel(f"per healthy viewer\n{runs[0]['fresh_label']}")
    frames.set_xlabel("seconds since the first viewer joined")
    frames.set_ylim(bottom=0)
    frames.legend(loc="lower left", frameon=False)
    for ax in (memory, frames):
        ax.spines[["top"]].set_visible(False)
        ax.grid(axis="y", color="#eee")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(args.out, dpi=160)
    print(args.out)


if __name__ == "__main__":
    main()
