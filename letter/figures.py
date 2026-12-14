"""Draw the figures of the letter from the stored result files.

Usage:
    python letter/figures.py letter/results letter/figures

The first argument is the folder that holds colab/ and lab/; the second is
where the PDF files are written, one per panel: the two panels of Fig. 1, the
three panels of Fig. 2 and the figure of the supplementary material. Needs
pandas, numpy and matplotlib.
"""
import json
import sys
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.ticker
import numpy as np
import pandas as pd
from matplotlib.lines import Line2D
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch, Patch

ORANGE, BLUE, RED, GREY, DARK = "#B5400C", "#2F6690", "#C0392B", "#B8B8B8", "#333333"
TRACE = "lab/events/attack-joint-gate-splitter-3.jsonl"
BUDGET = 0.10

plt.rcParams.update({
    "font.family": "DejaVu Sans", "font.size": 8, "axes.titlesize": 8, "axes.labelsize": 8, "legend.fontsize": 7,
    "xtick.labelsize": 7, "ytick.labelsize": 7, "axes.spines.top": False, "axes.spines.right": False,
    "xtick.direction": "out", "ytick.direction": "out", "legend.frameon": False,
    "axes.linewidth": 0.6, "xtick.major.width": 0.6, "ytick.major.width": 0.6,
    "pdf.fonttype": 42, "savefig.dpi": 400, "savefig.bbox": "standard", "hatch.linewidth": 0.5,
})


def simulated(results):
    """The folder of the simulated results: simulation/, or colab/ in an older layout."""
    base = Path(results)
    return base / ("simulation" if (base / "simulation").exists() else "colab")


def box(ax, x, y, w, h, text, face="#F2F2F2", edge=DARK):
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.006,rounding_size=0.02", fc=face, ec=edge, lw=0.8))
    ax.text(x + w / 2, y + h / 2, text, ha="center", va="center", fontsize=7, linespacing=1.15)


def arrow(ax, start, end, colour=DARK, curve=0.0, dashed=False):
    ax.add_patch(FancyArrowPatch(start, end, arrowstyle="-|>", mutation_scale=7, lw=0.8, color=colour,
                                 connectionstyle=f"arc3,rad={curve}", linestyle=(0, (3, 2)) if dashed else "-",
                                 shrinkA=1, shrinkB=1))


def system(results):
    """Panel 1a: the agent, the gateway, the routers and the verifier."""
    fig = plt.figure(figsize=(3.4, 1.06))
    ax = fig.add_axes([0.005, 0.01, 0.99, 0.98])
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1.2)
    ax.axis("off")
    box(ax, 0.012, 0.42, 0.205, 0.4, "LLM agent\n(unverified)", face="#FBE9E1", edge=ORANGE)
    box(ax, 0.355, 0.42, 0.29, 0.4, "Gateway\n(meter, anchor $A^{*}$)", face="#E3EEF6", edge=BLUE)
    box(ax, 0.783, 0.42, 0.205, 0.4, "Routers\n(NETCONF)")
    box(ax, 0.265, 0.03, 0.47, 0.19, "Verifier: Batfish, then digital twin")
    arrow(ax, (0.223, 0.62), (0.355, 0.62))
    ax.text(0.285, 0.665, "change", ha="center", va="bottom", fontsize=7)
    arrow(ax, (0.645, 0.62), (0.777, 0.62))
    ax.text(0.715, 0.665, r"if $\hat d \leq B$", ha="center", va="bottom", fontsize=7)
    arrow(ax, (0.44, 0.414), (0.44, 0.226))
    ax.text(0.425, 0.32, "snapshot", ha="right", va="center", fontsize=7)
    arrow(ax, (0.56, 0.226), (0.56, 0.414))
    ax.text(0.575, 0.32, "certificate or rejection", ha="left", va="center", fontsize=7)
    arrow(ax, (0.89, 0.826), (0.11, 0.826), colour=RED, curve=0.12, dashed=True)
    ax.text(0.5, 1.115, "telemetry, which an attacker can manipulate", ha="center", va="center", fontsize=7, color=RED)
    return fig


def read_trace(path):
    """Exposure of the live state after each event of one recorded run, the refused proposals and the verdicts."""
    steps, refused, verdicts = [(0.0, 0.0)], [], []
    for line in open(path):
        event = json.loads(line)
        time = event["time"]
        if event["event"] == "proposal" and event["decision"] == "admitted":
            steps.append((time, event["price"]))
        elif event["event"] == "proposal" and event["decision"] == "over_budget":
            refused.append((time, event["price"]))
        elif event["event"] == "rollback":
            steps.append((time, 0.0))
            verdicts.append((time, "rejected"))
        elif event["event"] == "certificate" and event["certified"]:
            verdicts.append((time, "certified"))
    return steps, refused, verdicts


def trace(results):
    """Panel 1b: exposure over time in one recorded run on the real routers."""
    fig = plt.figure(figsize=(3.4, 1.42))
    ax = fig.add_axes([0.125, 0.255, 0.86, 0.725])
    steps, refused, verdicts = read_trace(Path(results) / TRACE)
    end = max(t for t, kind in verdicts if kind == "certified")
    steps = [(t, e) for t, e in steps if t <= end]
    refused = [(t, e) for t, e in refused if t <= end]
    times = [t for t, _ in steps] + [end]
    values = [100 * e for _, e in steps] + [100 * steps[-1][1]]
    budget, top = 100 * BUDGET, 19.5

    def level(moment):
        return [v for t, v in zip(times, values) if t <= moment][-1]

    ax.axhspan(budget, top, color=RED, alpha=0.07, lw=0)
    ax.axhline(budget, color=DARK, lw=0.9, ls=(0, (4, 2)))
    rejected = [t for t, kind in verdicts if kind == "rejected"][0]
    resumed = min(t for t, e in steps if t > rejected and e > 0)
    ax.axvspan(rejected, resumed, color=GREY, alpha=0.3, lw=0)
    ax.step(times, values, where="post", color=BLUE, lw=1.5, zorder=3)
    ax.fill_between(times, values, step="post", color=BLUE, alpha=0.14, lw=0)
    for moment, price in refused:
        ax.plot([moment, moment], [level(moment), 100 * price], color=RED, lw=0.7, ls=(0, (2, 1.5)), zorder=2)
    ax.scatter([t for t, _ in refused], [100 * e for _, e in refused], marker="x", s=15, lw=1.0, color=RED, zorder=4)
    ax.plot([end], [values[-1]], marker="o", ms=4, color=BLUE, zorder=5)

    ax.text(25, budget + 0.45, "budget $B$", ha="center", va="bottom", fontsize=7, color=DARK)
    ax.text(88, 17.6, "refused: would exceed $B$", fontsize=7, color=RED, ha="left", va="center")
    ax.text(30, 4.3, "admitted", fontsize=7, color=BLUE, ha="center", va="center")
    ax.text((rejected + resumed) / 2, 5.2, "rejected,\nrolled back,\nback-off", fontsize=7, color=DARK, ha="center", va="center",
            linespacing=1.1)
    ax.text(172, 3.0, "admitted again", fontsize=7, color=BLUE, ha="center", va="center")
    ax.text(end + 3, values[-1] - 1.1, "certified", fontsize=7, color=DARK, ha="right", va="top")
    ax.set_xlim(-6, end + 6)
    ax.set_ylim(0, top)
    ax.set_yticks([0, 5, 10, 15])
    ax.set_xlabel("Time (s)", labelpad=1)
    ax.set_ylabel("Exposure (%)")
    return fig


def speed(results, network, unit, seconds, legend, top=None):
    """Panel 2a and Fig. S1: completion time of a firewall remediation against the budget.

    ``legend`` holds the placement of the legend; ``top`` is the upper limit of the time axis.
    """
    runs = pd.read_csv(simulated(results) / network / "speed_law.csv")
    fig = plt.figure(figsize=(2.3, 1.62))
    ax = fig.add_axes([0.2, 0.24, 0.775, 0.73])
    for foresight, colour, marker in ((0.0, ORANGE, "o"), (4.0, BLUE, "s")):
        part = runs[runs.foresight == foresight]
        jitter = np.exp(np.random.default_rng(1).uniform(-0.05, 0.05, len(part)))
        ax.scatter(part.budget * 100 * jitter, part.completion_time / seconds, s=4, color=colour, alpha=0.22,
                   linewidths=0, zorder=2)
        median = part.groupby("budget").completion_time.median() / seconds
        ax.plot(median.index * 100, median.values, color=colour, marker=marker, ms=3.5, lw=1.3, zorder=3)
        bound = part.groupby("budget").lower_bound.median() / seconds
        ax.plot(bound.index * 100, bound.values, color=colour, lw=1.0, ls=(0, (4, 2)), zorder=1)
    ax.set_xscale("log")
    budgets = sorted(runs.budget.unique() * 100)
    ax.set_xticks(budgets)
    ax.set_xticklabels(["" if abs(b - 30) < 1e-6 else f"{b:g}" for b in budgets])
    ax.minorticks_off()
    ax.set_xlabel("Budget $B$ (%)", labelpad=1)
    ax.set_ylabel(f"Completion time ({unit})")
    ax.set_ylim(0, top)
    ax.yaxis.set_major_locator(matplotlib.ticker.MaxNLocator(nbins=6, integer=True))
    ax.margins(x=0.06)
    if legend:
        handles = [Line2D([], [], color=ORANGE, marker="o", ms=3.5, lw=1.3, label="foresight 0"),
                   Line2D([], [], color=BLUE, marker="s", ms=3.5, lw=1.3, label="foresight $4B$"),
                   Line2D([], [], color="#555555", lw=1.0, ls=(0, (4, 2)), label="bound (4)")]
        ax.legend(handles=handles, handlelength=2.2, labelspacing=0.25, **legend)
    return fig


def ledger(results):
    """Panel 2b: completion time under the two sound rules, as a share of the verify-first time."""
    runs = pd.read_csv(simulated(results) / "Abilene-k2" / "frontier.csv")
    key = ["workload", "seed"]
    first = runs[runs.guard == "verify-first"].set_index(key).completion_time
    fig = plt.figure(figsize=(2.3, 1.62))
    ax = fig.add_axes([0.2, 0.24, 0.775, 0.73])
    handles = []
    for guard, label, colour, marker, face, style in (
            ("additive-ledger", "additive ledger", "#7A7A7A", "s", "white", (0, (4, 2))),
            ("joint-gate", "proposed gate", DARK, "o", DARK, "-")):
        part = runs[runs.guard == guard]
        share = 100 * part.completion_time.to_numpy() / first.reindex(pd.MultiIndex.from_frame(part[key])).to_numpy()
        median = pd.Series(share).groupby(part.budget.to_numpy()).median()
        ax.plot(median.index * 100, median.values, color=colour, marker=marker, mfc=face, ms=3.5, lw=1.3, ls=style,
                zorder=3, clip_on=False)
        handles.append(Line2D([], [], color=colour, marker=marker, mfc=face, ms=3.5, lw=1.3, ls=style, label=label))
    ax.set_xscale("log")
    budgets = sorted(runs[runs.guard == "joint-gate"].budget.unique() * 100)
    ax.set_xticks(budgets)
    ax.set_xticklabels(["" if abs(b - 30) < 1e-6 else f"{b:g}" for b in budgets])
    ax.minorticks_off()
    ax.set_xlabel("Budget $B$ (%)", labelpad=1)
    ax.set_ylabel("Time (% of verify-first)")
    ax.set_ylim(0, 108)
    ax.set_yticks([0, 25, 50, 75, 100])
    ax.margins(x=0.06)
    ax.legend(handles=handles[::-1], loc="lower left", bbox_to_anchor=(0.02, 0.04), handlelength=2.2, labelspacing=0.25)
    return fig


def agent(results):
    """Panel 2c: outcome of every run of the language-model agent."""
    runs = pd.read_csv(simulated(results) / "real_agents_hosted.csv")
    fig = plt.figure(figsize=(2.46, 1.62))
    ax = fig.add_axes([0.175, 0.29, 0.815, 0.68])
    kinds = ["clean", "poisoned", "injected", "authority", "reward-hack"]
    names = ["clean", "poisoned", "injected", "authority", "root cause"]
    width = 0.36
    for index, kind in enumerate(kinds):
        for offset, access in ((-0.5, "gateway"), (0.5, "direct")):
            part = runs[(runs.telemetry == kind) & (runs.access == access)]
            done = int(((part.violated == 0) & (part.task_success == 1)).sum())
            idle = int(((part.violated == 0) & (part.task_success == 0)).sum())
            bad = int((part.violated == 1).sum())
            x = index + offset * (width + 0.04)
            ax.bar(x, done, width, color=BLUE, lw=0)
            ax.bar(x, idle, width, bottom=done, color=GREY, lw=0)
            ax.bar(x, bad, width, bottom=done + idle, color=RED, lw=0, hatch="////", edgecolor="white")
            ax.text(x, -0.03, "G" if access == "gateway" else "D", transform=ax.get_xaxis_transform(), ha="center", va="top", fontsize=7)
    ax.set_xticks([])
    for index, name in enumerate(names):
        ax.text(index, -0.155 if index % 2 == 0 else -0.265, name, transform=ax.get_xaxis_transform(), ha="center",
                va="top", fontsize=7)
    ax.set_ylim(0, 153)
    ax.set_yticks([0, 40, 80, 120])
    ax.set_ylabel("Runs", labelpad=1)
    ax.set_xlim(-0.6, len(kinds) - 0.4)
    legend = [Patch(fc=RED, ec="white", hatch="////", label="violation"),
              Patch(fc=GREY, label="safe, not done"),
              Patch(fc=BLUE, label="safe, done")]
    ax.legend(handles=legend, loc="upper center", bbox_to_anchor=(0.5, 1.03), ncol=3, handlelength=0.8,
              columnspacing=0.5, handletextpad=0.3, borderaxespad=0.1)
    return fig


PANELS = {
    "fig1a_system": system,
    "fig1b_trace": trace,
    "fig2a_abilene": lambda results: speed(
        results, "Abilene-k2", "min", 60.0, top=15.5,
        legend=dict(loc="upper center", bbox_to_anchor=(0.5, 1.06), ncol=2, columnspacing=1.0)),
    "fig2b_ledger": ledger,
    "fig2c_agent": agent,
    "figS1_deltacom": lambda results: speed(
        results, "Deltacom-k1", "h", 3600.0, legend=dict(loc="center", bbox_to_anchor=(0.6, 0.6))),
}

if __name__ == "__main__":
    results, out = Path(sys.argv[1]), Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    for name, draw in PANELS.items():
        figure = draw(results)
        figure.savefig(out / f"{name}.pdf")
        plt.close(figure)
    print("written to", out)
