#!/usr/bin/env python3
"""Show each on-time video frame in the first matched pause trial."""
from pathlib import Path
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from isolation_experiment import read_events

root = Path(__file__).resolve().parents[1]
archive = root / "results/live/2026-12-01/frame-groups"
fig, axes = plt.subplots(2, 1, figsize=(9.4, 5.6), sharex=True, layout="constrained")
labels = [(0, f"track-{i}") for i in range(4)] + [(i, "track-0") for i in range(1, 4)]
for ax, case, title, color in zip(
    axes,
    ["drr-paused", "latest-paused"],
    ["DRR and byte limits", "DRR, byte limits and latest-subgroup admission"],
    ["#8a6455", "#176e83"],
):
    events = read_events(archive / f"{case}-r1" / "subscribers.jsonl")
    for row, (client, track) in enumerate(labels):
        client_events = [e for e in events if e.get("client") == client]
        (start,) = [
            e["timestamp_unix_us"] for e in client_events if e["type"] == "ready"
        ]
        if client == 0:
            pause, resume = [
                (e["timestamp_unix_us"] - start) / 1e6
                for e in client_events
                if e["type"] in ("stall_begin", "stall_end")
            ]
            ax.barh(
                row, resume - pause, left=pause, height=0.95, color="#e2e2e2", zorder=0
            )
        times = []
        high = -1
        for e in sorted(
            (e for e in client_events if e["type"] == "object" and e["track"] == track),
            key=lambda e: e["received_unix_us"],
        ):
            if e["seq"] <= high:
                continue
            high = e["seq"]
            if 0 <= e["latency_ms"] <= 150:
                times.append((e["received_unix_us"] - start) / 1e6)
        ax.vlines(times, row - 0.36, row + 0.36, color=color, lw=0.95)
    ax.set_title(title, loc="left", fontweight="bold")
    ax.set_yticks(
        range(7),
        [f"Viewer {c+1} · track {int(t[-1])+1}" for c, t in labels],
        fontsize=8,
    )
    ax.set_ylim(6.65, -0.65)
    ax.set_xlim(2, 12)
    ax.spines[["top", "right"]].set_visible(False)
axes[1].set_xlabel(
    "Seconds since subscription setup. Gray marks the deliberate reader pause."
)
fig.savefig(root / "docs/figures/live-delivery.png", dpi=170)
