#!/usr/bin/env python3
"""Slide figures from the archived memory runs: peak memory by condition, and the 0005 leak vs 0006."""
import argparse
import csv
import statistics
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

from memory_pressure import summarize
from plot_memory_pressure import COLORS, EXTRA, INK, INK2, MUTED, SURFACE, style

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT / "results/memory/2026-12-01"
OURS_0005 = EXTRA[0]


def rows(experiment):
    with (ARCHIVE / "all-runs.csv").open() as stream:
        return [r for r in csv.DictReader(stream) if r["experiment"] == experiment]


def summary(out):
    docker, m6, m5 = rows("Docker, relay cgroup limit"), rows("Local matrix: stock vs 0006"), rows("Local matrix: stock vs 0005")
    pick = lambda rs, prefix, relay: [r for r in rs if r["run"].startswith(prefix) and r["relay"] == relay]
    groups = [
        ("Docker, relay limited to 2 GiB · 64 stalled viewers × 16 tracks", [
            ("Stock", COLORS["stock"], pick(docker, "oom-", "stock")),
            ("Ours (0006)", COLORS["ours"], pick(docker, "oom-", "ours"))]),
        ("Docker, no limit (calibration) · same workload", [
            ("Stock", COLORS["stock"], pick(docker, "calib-", "stock")),
            ("Ours (0006)", COLORS["ours"], pick(docker, "calib-", "ours"))]),
        ("macOS, no limit · 40 stalled viewers × 16 tracks", [
            ("Stock", COLORS["stock"], [r for r in m6 if r["relay"] == "stock"]),
            ("Ours (0005, before the leak fix)", OURS_0005, [r for r in m5 if r["relay"] == "ours"]),
            ("Ours (0006)", COLORS["ours"], [r for r in m6 if r["relay"] == "ours"])]),
    ]
    fig, ax = plt.subplots(figsize=(9.4, 5.6), layout="constrained")
    fig.set_facecolor(SURFACE)
    y, ticks, labels = 0.0, [], []
    for title, bars in groups:
        ax.text(0, y - 0.15, title, fontsize=9.5, color=INK, fontweight="bold", va="bottom",
                transform=ax.get_yaxis_transform())
        y += 0.55
        for name, color, runs in bars:
            peaks = [float(r["peak_rss_mib"]) for r in runs]
            value = statistics.median(peaks)
            ax.barh(y, value, height=0.62, color=color, edgecolor=SURFACE, linewidth=2)
            killed = sum(r["relay_killed"] == "True" for r in runs)
            note = f"{value:,.0f} MiB" + (f" (median of {len(runs)})" if len(runs) > 1 else "")
            if killed:
                note += f" · OOM-killed in {killed}/{len(runs)}"
            ax.annotate(note, (value, y), xytext=(6, 0), textcoords="offset points", va="center",
                        fontsize=9, color=INK2)
            ticks.append(y)
            labels.append(name)
            y += 0.8
        y += 0.5
    ax.axvline(2048, color=MUTED, ls="--", lw=1)
    ax.annotate("2 GiB limit (top group)", (2048, 0), xycoords=("data", "axes fraction"),
                xytext=(-4, 4), textcoords="offset points", ha="right", fontsize=9, color=INK2)
    ax.set_yticks(ticks, labels)
    ax.set_ylim(y - 0.3, -0.6)
    ax.set_xlim(0, 3700)
    ax.set_xlabel("peak relay resident memory (MiB)")
    ax.set_title("Peak relay memory when viewers stop reading 5 s apart", loc="left", color=INK, fontsize=11)
    style(ax)
    ax.grid(axis="y", visible=False)
    ax.grid(axis="x", color="#ecebe7", lw=0.8)
    fig.savefig(out, dpi=160, facecolor=SURFACE)
    print(out)


def leak(out):
    fig, ax = plt.subplots(figsize=(9.4, 4.4), layout="constrained")
    fig.set_facecolor(SURFACE)
    runs = [("leak-drr-skip", "Ours (0005)", OURS_0005), ("leak-0006-drr-skip", "Ours (0006, fixed)", COLORS["ours"])]
    stall = None
    for name, label, color in runs:
        s = summarize(ARCHIVE / "leak-probe" / name)
        t0 = min(c["ready_us"] for c in s["clients_detail"])
        pauses = [c["pause_us"] for c in s["clients_detail"] if c["pause_us"]]
        resumes = [c["resume_us"] for c in s["clients_detail"] if c["resume_us"]]
        stall = ((max(pauses) - t0) / 1e6, (min(resumes) - t0) / 1e6)
        x, y = zip(*s["rss_series"])
        ax.plot(x, y, color=color, lw=2, label=label)
        inside = [(t, v) for t, v in s["rss_series"] if stall[0] + 5 <= t <= stall[1] - 5]
        mean_t = sum(t for t, _ in inside) / len(inside)
        mean_v = sum(v for _, v in inside) / len(inside)
        slope = sum((t - mean_t) * (v - mean_v) for t, v in inside) / sum((t - mean_t) ** 2 for t, _ in inside)
        ax.annotate(f"{label}: {inside[0][1]:.0f} → {inside[-1][1]:.0f} MiB while stalled ({slope * 1024:,.0f} KiB/s)",
                    (x[-1], y[-1]), xytext=(-4, 6), textcoords="offset points", ha="right", va="bottom",
                    fontsize=9, color=INK2)
    ax.axvspan(*stall, color="#ecebe7", zorder=0)
    ax.annotate("8 viewers × 16 tracks stalled", (sum(stall) / 2, 0), xycoords=("data", "axes fraction"),
                xytext=(0, 6), textcoords="offset points", ha="center", fontsize=9, color=INK2)
    ax.set_ylim(0, 115)
    ax.set_xlabel("seconds since the first viewer joined")
    ax.set_ylabel("relay resident memory (MiB)")
    ax.set_title("A constant stall: 0005 grows without bound, 0006 stays flat (stored media 0.25 MiB in both)",
                 loc="left", color=INK, fontsize=11)
    ax.legend(loc="upper left", frameon=False, labelcolor=INK2, fontsize=9)
    style(ax)
    fig.savefig(out, dpi=160, facecolor=SURFACE)
    print(out)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out-dir", type=Path, default=ROOT / "docs/figures")
    args = p.parse_args()
    summary(args.out_dir / "memory-summary.png")
    leak(args.out_dir / "memory-leak-0005-vs-0006.png")


if __name__ == "__main__":
    main()
