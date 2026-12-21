"""Draw results/pareto.png from results/summary.json: cost per resolved case (log) against success.

    python3 scripts/pareto.py      (needs matplotlib; the agent itself does not)
"""
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
s = json.loads((ROOT / "results" / "summary.json").read_text())
LEAN, LOOP = "#257de0", "#f47230"   # validated pair; every point also carries a text label and its own marker
INK, MUTED, GRID = "#1f1f1f", "#6b6b6b", "#e6e6e6"

points = [r for r in s["public"] if r["status"] == "completed" and r["point"] != "P5"]
if s["p5_average"]:
    points.append({**s["p5_average"], "point": "P5 (avg of 3)"})
plotted = [r for r in points if r["cpr"]]                     # a $0 point cannot sit on a log axis
free = [r for r in points if not r["cpr"]]

fig, ax = plt.subplots(figsize=(8, 5.2), dpi=160)
for side in ("top", "right"):
    ax.spines[side].set_visible(False)
for side in ("left", "bottom"):
    ax.spines[side].set_color(MUTED)
ax.tick_params(colors=MUTED, labelsize=9)
ax.grid(True, which="major", color=GRID, linewidth=0.8)
ax.set_axisbelow(True)

t = s["targets"]
ax.axvline(t["cpr"], color=MUTED, linewidth=1, linestyle=(0, (4, 3)))
ax.axhline(t["success"] / 1.8, color=MUTED, linewidth=1, linestyle=(0, (4, 3)))
ax.text(t["cpr"] * 0.93, 38.5, "0.1x baseline cost", rotation=90, ha="right", va="bottom", color=MUTED, fontsize=8)
ax.text(1.06e-4, t["success"] / 1.8 + 0.7, "85.3% success target", color=MUTED, fontsize=8)

b = s["baseline"]
ax.scatter([b["cpr"]], [b["success"] / 1.8], s=70, marker="D", facecolor="white", edgecolor=INK, linewidth=1.5, zorder=3)
ax.annotate("Baseline (published)", (b["cpr"], b["success"] / 1.8), xytext=(-8, 8), textcoords="offset points",
            ha="right", fontsize=8.5, color=INK)
for r in plotted:
    loop = r["point"] in ("P0", "P1", "P2", "P3")
    ax.scatter([r["cpr"]], [r["success"] / 1.8], s=64, marker="s" if loop else "o", color=LOOP if loop else LEAN,
               edgecolor="white", linewidth=2, zorder=4)
    ax.annotate(r["point"], (r["cpr"], r["success"] / 1.8), xytext=(7, -3), textcoords="offset points",
                fontsize=8.5, color=INK)

ax.set_xscale("log")
ax.set_xlim(1e-4, 3e-2)
ax.set_ylim(35, 100)
ax.set_xlabel("Cost per resolved case, USD (log scale)", color=INK, fontsize=9.5)
ax.set_ylabel("Goal success, % of 180 public cases", color=INK, fontsize=9.5)
ax.set_title("Cost per resolved case against success, frozen agent (cdec807)", color=INK, fontsize=11, loc="left")
handles = [plt.Line2D([], [], marker="o", linestyle="", color=LEAN, label="one call, then code (P4 to P8)"),
           plt.Line2D([], [], marker="s", linestyle="", color=LOOP, label="agent loop (P0 to P3)"),
           plt.Line2D([], [], marker="D", linestyle="", markerfacecolor="white", markeredgecolor=INK, label="published baseline")]
ax.legend(handles=handles, loc="lower right", frameon=False, fontsize=8.5)
note = "Better is up and to the left. One run per point, P5 averaged over 3."
if free:
    note += " Not shown: " + ", ".join(f"{r['point']} ({r['success'] / 1.8:.1f}%, $0, no model)" for r in free) + "."
fig.text(0.01, 0.01, note, fontsize=7.5, color=MUTED)
fig.tight_layout(rect=(0, 0.03, 1, 1))
fig.savefig(ROOT / "results" / "pareto.png")
print("wrote results/pareto.png with", len(plotted), "points")
