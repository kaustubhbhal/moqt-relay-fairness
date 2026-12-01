#!/usr/bin/env python3
"""Plot completed reads in the fixed-pool experiment from its raw trial table."""
import csv
from pathlib import Path
from statistics import median

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import PercentFormatter

ROOT = Path(__file__).resolve().parents[1]
with (ROOT / "results/fixed-pool/2026-12-01/trials.csv").open() as source:
    rows = list(csv.DictReader(source))

labels = ["Backing only", "Group reservation", "Object reservation", "Object + session cap"]
policies = [("backing", "unlimited"), ("group", "unlimited"), ("object", "unlimited"), ("object", "bounded")]
fig, axes = plt.subplots(1, 2, figsize=(9.6, 3.8), sharey=True, layout="constrained")
for ax, capacity in zip(axes, ["64", "128"]):
    for offset, field, color, label in [
        (-0.17, "prompt_reads", "#22619a", "Immediate reader"),
        (0.17, "delayed_reads_including_drain", "#d77b2b", "Delayed reader"),
    ]:
        values = []
        for mode, session in policies:
            trials = [r for r in rows if (r["mode"], r["session_policy"], r["cap_mib"], r["layout"])
                      == (mode, session, capacity, "distinct")]
            assert len(trials) == 3
            values.append(median(100 * int(r[field]) / int(r["prompt_opportunities"]) for r in trials))
        bars = ax.barh([i + offset for i in range(4)], values, height=0.30, label=label, color=color)
        ax.bar_label(bars, labels=[f"{v:g}%" for v in values], padding=3, fontsize=9)
    ax.set_title(f"{capacity} MiB of payload backing")
    ax.set_yticks(range(4), labels)
    ax.set_xlim(0, 119)
    ax.set_xticks([0, 25, 50, 75, 100])
    ax.xaxis.set_major_formatter(PercentFormatter())
    ax.grid(axis="x", alpha=0.2)
    ax.set_axisbelow(True)
    ax.spines[["top", "right"]].set_visible(False)
axes[0].invert_yaxis()
fig.supxlabel("Completed reads out of 3,072 opportunities per reader cohort", fontsize=10)
fig.legend(*axes[0].get_legend_handles_labels(), loc="outside upper center", ncols=2, frameon=False)
fig.savefig(ROOT / "docs/figures/fixed-pool-delivery.png", dpi=180)
