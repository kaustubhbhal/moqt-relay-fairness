#!/usr/bin/env python3
"""Relay memory and healthy viewers' frames over time, for matched stock and 0005 runs."""
import argparse
from collections import Counter
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

from memory_pressure import load_run

# Dataviz reference palette, validated for color-vision deficiency, in fixed slot
# order: ours (slot 1), stock (slot 2), then further builds of ours.
COLORS = {"ours": "#2a78d6", "stock": "#eb6834"}
EXTRA = ["#1baf7a", "#eda100"]
SURFACE, INK, INK2, MUTED, AXIS, GRID = "#fcfcfb", "#0b0b0b", "#52514e", "#898781", "#c3c2b7", "#ecebe7"


def style(ax):
    ax.set_facecolor(SURFACE)
    ax.spines[["top", "right"]].set_visible(False)
    ax.spines[["left", "bottom"]].set_color(AXIS)
    ax.tick_params(colors=INK2, labelsize=9)
    ax.xaxis.label.set_color(INK2)
    ax.yaxis.label.set_color(INK2)
    ax.grid(axis="y", color=GRID, lw=0.8)
    ax.set_axisbelow(True)


def end_label(ax, x, y, text, right_edge):
    # Labels wear text ink; the line beside them carries the identity.
    near_edge = x > 0.8 * right_edge
    ax.annotate(text, (x, y), xytext=(-4 if near_edge else 8, 6 if near_edge else 0),
                textcoords="offset points", ha="right" if near_edge else "left",
                va="bottom" if near_edge else "center", fontsize=9, color=INK2)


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
    # One time axis, three panels: never a second y-scale on one plot.
    fig, (memory, stalled, frames) = plt.subplots(
        3, 1, figsize=(9.4, 7.2), sharex=True, layout="constrained", height_ratios=[3, 1.1, 1.8])
    fig.set_facecolor(SURFACE)
    right_edge = max(max(x for x, _ in run["rss"]) for run in runs)
    used, extra = [], iter(EXTRA)
    for index, run in enumerate(runs):
        color = COLORS[run["kind"]]
        if color in used:  # a second build of the same relay takes the next slot
            color = next(extra)
        used.append(color)
        label = args.labels[index] if args.labels else ("stock relay" if run["kind"] == "stock" else "our relay")
        x, y = zip(*run["rss"])
        memory.plot(x, y, color=color, lw=2, label=label, solid_capstyle="round")
        if run["failed"] and run["last_rss_s"] is not None:
            memory.plot(run["last_rss_s"], y[-1], marker="X", ms=10, color=color, mec=SURFACE, mew=1.5, zorder=5)
            # Below the marker: a killed relay sits right under the limit line.
            memory.annotate(f"{label}: killed at {y[-1]:,.0f} MiB", (run["last_rss_s"], y[-1]),
                            xytext=(10, -10), textcoords="offset points", ha="left", va="top",
                            fontsize=9, color=INK2)
        else:
            end_label(memory, x[-1], y[-1], f"{label}: {max(y):,.0f} MiB peak", right_edge)
        frames.plot(*run["fps"], color=color, lw=1.6, label=label)
    limit = next((run["limit"] for run in runs if run["limit"]), None)
    if limit and limit < 2**40:  # an unlimited cgroup reports no finite limit
        memory.axhline(limit, color=MUTED, ls="--", lw=1)
        memory.annotate(f"relay memory limit {limit / 1024:.1f} GiB", (1, limit),
                        xycoords=("axes fraction", "data"), textcoords="offset points",
                        xytext=(-4, 4), ha="right", fontsize=9, color=INK2)
        memory.set_ylim(0, limit * 1.12)
    # A relay that died ends its viewers' schedule early; use the fullest one.
    pauses, resumes = max((run["stalled"] for run in runs), key=lambda pr: len(pr[0]) + len(pr[1]))
    times = sorted({0, *pauses, *resumes})
    count = [sum(p <= t for p in pauses) - sum(r <= t for r in resumes) for t in times]
    stalled.step(times, count, where="post", color=MUTED, lw=1.5)
    stalled.set_ylim(0, max(count + [1]) * 1.15)
    stalled.set_ylabel("viewers\nstalled")
    memory.set_ylabel("relay resident memory (MiB)")
    memory.set_ylim(bottom=0)
    memory.legend(loc="center right", frameon=False, labelcolor=INK2, fontsize=9)
    memory.set_title(args.title, loc="left", color=INK, fontsize=11)
    frames.set_ylabel(f"per healthy viewer\n{runs[0]['fresh_label']}")
    frames.set_xlabel("seconds since the first viewer joined")
    frames.set_ylim(bottom=0)
    for ax in (memory, stalled, frames):
        style(ax)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(args.out, dpi=160, facecolor=SURFACE)
    print(args.out)


if __name__ == "__main__":
    main()
