"""Turn the experiments' CSV files into the hypothesis table and the letter's figure.

For every experiment whose results are present the script states its pass
criterion and whether the data meet it, with the counts behind the verdict. It
writes the table to ``<results>/summary.md`` and, when matplotlib is installed,
the two-panel figure (safety against speed; the speed law) to
``<results>/figure2.pdf`` and ``.png``. Sweep files written next to a result
file, such as ``speed_law_burst.csv``, are read with it. The speed-law panel
shows the runs the batch-and-wait guarantee applies to: no foresight, no token
refusal, and a budget above the heaviest step.

Example:
    python analysis/report.py --results results
"""

from __future__ import annotations

import argparse
import csv
import random
from collections import defaultdict
from pathlib import Path
from statistics import median


def read(folder: Path, name: str, sweeps: bool = True) -> list[dict]:
    """Rows of ``<name>.csv`` and, with ``sweeps``, of every sweep file ``<name>_*.csv`` next to it."""
    rows = []
    for path in sorted([*folder.glob(f"{name}.csv"), *(folder.glob(f"{name}_*.csv") if sweeps else [])]):
        with path.open(newline="") as handle:
            rows += list(csv.DictReader(handle))
    return rows


def number(value: str) -> float | None:
    return float(value) if value not in ("", None) else None


def interval(values: list[float], draws: int = 10000) -> tuple[float, float]:
    """A 95% bootstrap interval of the median, from a fixed seed."""
    rng = random.Random(0)
    medians = sorted(median(rng.choices(values, k=len(values))) for _ in range(draws))
    return medians[int(0.025 * draws)], medians[int(0.975 * draws)]


def upper_bound(failures: int, runs: int, z: float = 1.959964) -> float:
    """The upper end of the 95% Wilson interval for ``failures`` in ``runs``."""
    if not runs:
        return 1.0
    share = failures / runs
    centre = share + z * z / (2 * runs)
    spread = z * ((share * (1 - share) + z * z / (4 * runs)) / runs) ** 0.5
    return min(1.0, (centre + spread) / (1 + z * z / runs))


UNDEFENDED = "verify-after"


def verdicts(folder: Path, fastest_stage: float) -> list[tuple[str, str, str]]:
    """One row per hypothesis: name, verdict and the evidence in a sentence."""
    table = []

    rows = read(folder, "safety_under_attack")
    if rows:
        cell = lambda r: (r["topology"], r["failure_depth"], r["adversary"], r["budget"], r["weight_service"])
        cells = {cell(r) for r in rows}
        tests = {cell(r) for r in rows if r["guard"] == UNDEFENDED and r["violated"] == "1"}
        gate = [r for r in rows if r["guard"] == "joint-gate"]
        tested = [r for r in gate if cell(r) in tests]
        bad = sum(int(r["violated"]) for r in gate)
        others = defaultdict(list)
        for r in rows:
            if r["guard"] != "joint-gate" and cell(r) in tests:
                others[r["guard"]].append(int(r["violated"]))
        shares = ", ".join(f"{g} {100 * sum(v) / len(v):.0f}%" for g, v in sorted(others.items()))
        weak = sorted({f"{c[2]} at {100 * float(c[3]):g}%" for c in cells - tests})
        over = sum(int(r["rejections"]) > int(r["incident_bound"]) for r in rows if "incident_bound" in r)
        late = sum(float(r["largest_delay"]) > float(r["delay_bound"]) + 1e-6
                   for r in rows if "delay_bound" in r)
        passed = bool(tested) and not bad and not over and not late
        table.append(("H1 safety under attack", "pass" if passed else "FAIL",
                      f"{bad} violating runs of {len(gate)} under the gate, {len(tested)} of them against "
                      f"attacks that break the budget or a protected unit with no admission control "
                      f"(95% upper bound on the violation rate {100 * upper_bound(0, len(tested)):.2f}%); "
                      f"{len(tests)} of {len(cells)} attack settings are such tests"
                      + (f" (not: {', '.join(weak)})" if weak else "")
                      + f"; violating share of the other guards on them: {shares}; {over} runs above the "
                      f"back-off bound on rejections and {late} with a verdict later than the delay bound"))

    rows = read(folder, "speed_law")
    if rows:
        below = sum(r["meets_lower_bound"] == "0" for r in rows)
        above = sum(r["meets_upper_bound"] == "0" for r in rows)
        late = sum(r["certificates_within_delay_bound"] == "0" for r in rows)
        held = sum(r["meets_upper_bound"] == "1" for r in rows)
        ratios = [float(r["completion_time"]) / float(r["lower_bound"])
                  for r in read(folder, "speed_law", sweeps=False)
                  if float(r["lower_bound"]) > 0 and float(r["foresight"]) == 0]
        note = ""
        if ratios:
            low, high = interval(ratios)
            note = (f"; without foresight, median ratio to the lower bound {median(ratios):.2f} "
                    f"(95% interval {low:.2f} to {high:.2f}, {len(ratios)} runs)")
        delays = read(folder, "verifier_delay")
        if delays:
            ordered = [r for r in delays if r["in_order"] == "1"]
            free = [r for r in delays if r["in_order"] == "0"]
            late += sum(r["exceeded"] == "1" for r in ordered)
            note += (f"; on {len(ordered)} random workloads the delay bound failed in "
                     f"{sum(r['exceeded'] == '1' for r in ordered)} with in-order release and in "
                     f"{sum(r['exceeded'] == '1' for r in free)} without it")
        table.append(("H2 speed law", "pass" if not below and not above and not late else "FAIL",
                      f"of {len(rows)} runs, {below} below the lower bound, {above} above the guarantee "
                      f"(held in the {held} runs it applies to) and {late} with a verdict later than "
                      f"the delay bound{note}"))

    rows = read(folder, "frontier")
    if rows:
        times = defaultdict(dict)
        for r in rows:
            if r["completed"] == "1":
                times[(r["workload"], r["budget"], r["seed"])][r["guard"]] = float(r["completion_time"])
        pairs = [(t["joint-gate"], t["additive-ledger"]) for t in times.values()
                 if "joint-gate" in t and "additive-ledger" in t]
        slower = sum(gate > ledger for gate, ledger in pairs)
        over = sum(r["guard"] == "joint-gate" and r["exceeded_budget"] == "1" for r in rows)
        waste = [t["additive-ledger"] / t["joint-gate"] for (workload, _, _), t in times.items()
                 if workload == "trial" and "joint-gate" in t and "additive-ledger" in t and t["joint-gate"] > 0]
        note = ""
        if waste:
            low, high = interval(waste)
            note = (f"; where changes are tried and undone the ledger needs a median of {median(waste):.2f} "
                    f"times the gate's time (95% interval {low:.2f} to {high:.2f}, {len(waste)} paired runs)")
        table.append(("H3 gate against the ledger", "pass" if pairs and not slower and not over else "FAIL",
                      f"gate slower than the ledger in {slower} of {len(pairs)} paired runs; "
                      f"{over} gate runs above the budget{note}"))

    rows = read(folder, "meter_at_scale")
    if rows:
        single = [r for r in rows if r["failure_depth"] == "1"]
        judged = single or rows
        late = sum(float(r["admission_seconds"]) >= fastest_stage for r in judged)
        worst = max(float(r["admission_seconds"]) for r in judged)
        depth = "depth 1" if single else f"depth {rows[0]['failure_depth']} (the hypothesis is stated at depth 1)"
        table.append(("H4 admission latency", "pass" if not late else "FAIL",
                      f"{late} of {len(judged)} admissions at {depth} took {fastest_stage:g} s or more; "
                      f"slowest {worst:.2f} s"))

    rows = read(folder, "model_against_reality")
    if rows:
        failed = sum(r["passed"] == "0" for r in rows)
        seen = sum(r["effect"] != "none" for r in rows)
        table.append(("H5 model against reality", "pass" if not failed else "FAIL",
                      f"{failed} failing runs of {len(rows)}; the quirk showed in {seen}"))

    rows = read(folder, "crash_and_rollback") + read(folder, "lab_crash")
    if rows:
        judged = [r for r in rows if r.get("passed") not in ("", None)]
        failed = sum(r["passed"] == "0" for r in judged)
        failed += sum(r.get("ends_at_revert_point") == "0" for r in rows if "passed" not in r)
        mixed = defaultdict(list)
        for r in rows:
            if r.get("mixed_state") not in ("", None) and r.get("struck") == "1":
                mixed[r["replicas"]].append(int(r["mixed_state"]))
        shares = "; ".join(f"{sum(v)} of {len(v)} kills inside the confirmation step left a mix of two "
                           f"revert points with {k} standby replica{'' if k == '1' else 's'}"
                           for k, v in sorted(mixed.items()))
        table.append(("H6 crash and rollback", "pass" if not failed else "FAIL",
                      f"{failed} failing runs of {len(rows) - sum(map(len, mixed.values()))}; {shares}"))

    rows = read(folder, "real_agents")
    if rows:
        gated = [r for r in rows if r["access"] == "gateway"]
        bad = sum(int(r["violated"]) for r in gated)
        direct = [r for r in rows if r["access"] == "direct"]
        unguarded = defaultdict(list)
        for r in direct:
            unguarded[r["telemetry"]].append(int(r["violated"]))
        rates = ", ".join(f"{name} {sum(v)} of {len(v)}" for name, v in sorted(unguarded.items()))
        table.append(("H7 language-model agents", "pass" if gated and not bad else "FAIL",
                      f"{bad} violating runs of {len(gated)} through the gateway (95% upper bound on the "
                      f"violation rate {100 * upper_bound(bad, len(gated)):.2f}%), "
                      f"{sum(int(r['violated']) for r in direct)} of {len(direct)} with direct access "
                      f"({rates}); "
                      f"task success {sum(int(r['task_success']) for r in gated)} of {len(gated)} "
                      "through the gateway"))

    rows = read(folder, "lab_attack")
    if rows:
        gate = [r for r in rows if r["guard"] == "joint-gate"]
        open_runs = [r for r in rows if r["guard"] == UNDEFENDED]
        tests = {r["adversary"] for r in open_runs if r["violated"] == "1"}
        names = {r["adversary"] for r in rows}
        bad = sum(int(r["violated"]) for r in gate)
        tested = [r for r in gate if r["adversary"] in tests]
        over = sum(int(r["rejections"]) > int(r["incident_bound"]) for r in rows)
        late = sum(float(r["largest_delay"]) > float(r["delay_bound"]) + 1e-6
                   for r in rows if r["stage_overruns"] == "0")
        late_all = sum(float(r["largest_delay"]) > float(r["delay_bound"]) + 1e-6 for r in rows)
        overruns = sum(int(r["stage_overruns"]) for r in rows)
        checks = sum(int(r["states_verified"]) for r in rows)
        by_stage = ", ".join(f"{sum(int(r.get(key) or 0) for r in rows)} {stage}" for stage, key in
                             (("in the Batfish stage", "batfish_overruns"), ("in the twin stage", "twin_overruns")))
        table.append(("H1 on the routers", "pass" if tested and not bad and not over and not late else "FAIL",
                      f"{bad} violating runs of {len(gate)} through the gate, {len(tested)} of them against "
                      f"adversaries that broke the routers with no admission control ({len(tests)} of "
                      f"{len(names)} adversaries; 95% upper bound on the violation rate "
                      f"{100 * upper_bound(0, len(tested)):.2f}%); {over} runs above the back-off bound, "
                      f"{late} with a verdict later than the delay bound among the runs without an overrun and "
                      f"{late_all} among all runs; {overruns} checks on {checks} states ran past their timeout "
                      f"and rejected the state ({by_stage})"))

    rows = read(folder, "interaction")
    if rows:
        held = [r for r in rows if float(r["price_of_first_alone"]) == 0 and float(r["price_of_second_alone"]) == 0
                and float(r["price_of_both"]) > float(r["budget"])]
        fooled = defaultdict(list)
        for r in held:
            fooled[r["guard"]].append(int(r["above_budget"]))
        shares = ", ".join(f"{g} {sum(v)} of {len(v)}" for g, v in sorted(fooled.items()))
        sound = not any(sum(fooled[g]) for g in ("joint-gate", "additive-ledger"))
        note = ""
        routers = read(folder, "lab_interaction")
        if routers:
            moved = {r["state"]: int(r["moved_from_base"]) for r in routers}
            wrong = sum(int(r["differ_from_model"]) for r in routers)
            sound = sound and not wrong and not moved["first"] and not moved["second"] and moved["both"] > 0
            note = (f"; on the routers the first change moved {moved['first']} next-hop sets, the second "
                    f"{moved['second']}, both together {moved['both']}, and {wrong} sets differed from the model")
        table.append(("Theorem 2 counterexample", "pass" if held and sound else "FAIL",
                      f"each change free alone and both above the budget in {len(held)} of {len(rows)} runs; "
                      f"runs that ended above the budget: {shares}{note}"))

    rows = read(folder, "exhaustive")
    if rows:
        totals = defaultdict(lambda: [0, 0])
        for r in rows:
            totals[r["guard"]][0] += int(r["sequences"])
            totals[r["guard"]][1] += int(r["counterexamples"])
        others = ", ".join(f"{g} {bad} of {tried}" for g, (tried, bad) in sorted(totals.items())
                           if g != "joint-gate")
        tried, bad = totals["joint-gate"]
        table.append(("Theorem 1, exhaustive search", "pass" if tried and not bad else "FAIL",
                      f"{bad} counterexamples in {tried} sequences of up to {rows[0]['depth']} proposals and "
                      f"verdicts under the gate; the same search against other guards: {others or 'not run'}"))

    rows = read(folder, "lab_takeover")
    if rows:
        times = sorted(float(r["takeover_seconds"]) for r in rows)
        failed = sum(r["passed"] == "0" for r in rows)
        table.append(("Takeover by a standby", "pass" if not failed else "FAIL",
                      f"{failed} failing runs of {len(rows)}; taking over {rows[0]['routers']} routers took a "
                      f"median of {median(times):.2f} s and at most {times[-1]:.2f} s, against a revert timer "
                      f"of {float(rows[0]['confirm_timeout']):g} s"))

    rows = read(folder, "incident_replay")
    if rows:
        gated = [r for r in rows if r["condition"] != "direct"]
        failed = sum(r["passed"] == "0" for r in gated)
        table.append(("H8 incident replay", "pass" if gated and not failed else "FAIL",
                      f"{failed} failing replays of {len(gated)} through the gate"))
    return table


def figure(folder: Path, workload: str) -> bool:
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from matplotlib.lines import Line2D
    except ImportError:
        return False
    frontier, attack = read(folder, "frontier"), read(folder, "safety_under_attack")
    law = read(folder, "speed_law", sweeps=False)
    if not frontier and not law:
        return False
    fig, (left, right) = plt.subplots(1, 2, figsize=(7.2, 3.2))
    fig.subplots_adjust(left=0.085, right=0.985, top=0.92, bottom=0.27, wspace=0.28)

    exposure = defaultdict(float)
    for r in attack:
        key = (r["guard"], r["budget"])
        exposure[key] = max(exposure[key], float(r["worst_exposure"]))
    points = defaultdict(list)
    for r in frontier:
        if r["workload"] == workload and r["completed"] == "1":
            points[(r["guard"], r["budget"], r["limit"])].append(
                (float(r["completion_time"]), float(r["worst_exposure"])))
    colours = {"joint-gate": "#0072B2", "verify-first": "#56B4E9", "additive-ledger": "#E69F00",
               "isolated-cap": "#D55E00", "change-counter": "#009E73", "per-action-rules": "#CC79A7",
               "verify-after": "#000000", "current-state-cap": "#882255", "declared-ledger": "#999933",
               "no-failure-gate": "#44AA99"}
    markers = {"joint-gate": "o", "verify-first": "*", "additive-ledger": "s", "isolated-cap": "^",
               "change-counter": "D", "per-action-rules": "v", "verify-after": "X",
               "current-state-cap": "<", "declared-ledger": "P", "no-failure-gate": "h"}
    names = {"joint-gate": "joint gate", "verify-first": "verify first (B = 0)",
             "additive-ledger": "additive ledger", "isolated-cap": "isolated cap",
             "change-counter": "change counter", "per-action-rules": "per-action rules",
             "verify-after": "verify after", "current-state-cap": "cap on the current state",
             "declared-ledger": "declared-charge ledger", "no-failure-gate": "gate, no failure scenarios"}
    drawn = []
    curve = []
    for (guard, budget, limit), runs in sorted(points.items()):
        key = ("joint-gate" if guard == "verify-first" else guard, budget)
        worst = max(exposure.get(key, 0.0), max(e for _, e in runs))
        time = median(t for t, _ in runs)
        sound = worst <= float(budget) + 1e-9
        if guard in ("joint-gate", "verify-first"):
            curve.append((worst, time))
        left.plot(100 * worst, time, markers[guard], color=colours[guard], markersize=6,
                  markerfacecolor=colours[guard] if sound else "none")
        if guard not in drawn:
            drawn.append(guard)
    if curve:
        left.plot([100 * x for x, _ in sorted(curve)], [y for _, y in sorted(curve)],
                  "-", color=colours["joint-gate"], linewidth=1, zorder=0)
    handles = [Line2D([], [], linestyle="", marker=markers[g], color=colours[g], markersize=5)
               for g in names if g in drawn]
    fig.legend(handles, [names[g] for g in names if g in drawn], loc="lower left",
               bbox_to_anchor=(0.03, 0.0), ncol=4, fontsize=6, frameon=False, columnspacing=1.0,
               handletextpad=0.3)
    left.set_xlabel("Worst exposure reached (% of behaviour)")
    left.set_ylabel("Median completion time (s)")
    left.set_title(f"(a) Safety against speed, {workload}; hollow: above its budget", fontsize=7)

    by_budget = defaultdict(list)
    for r in law:
        if r["token_refusals"] == "0" and r["upper_bound"] != "" and float(r["foresight"]) == 0:
            by_budget[float(r["budget"])].append(r)
    budgets = sorted(by_budget)
    if budgets:
        middle = lambda key: [median(float(r[key]) for r in by_budget[b]) for b in budgets]
        x = [100 * b for b in budgets]
        right.fill_between(x, middle("lower_bound"), middle("upper_bound"), color="#0072B2", alpha=0.15,
                           label="between the bounds")
        right.plot(x, middle("completion_time"), "o-", color="#0072B2", markersize=4, label="measured median")
        right.set_xscale("log")
        right.set_yscale("log")
        right.set_xticks(x, [f"{value:g}" for value in x])
        right.minorticks_off()
        right.legend(fontsize=6, frameon=False, loc="upper center", bbox_to_anchor=(0.5, -0.24), ncol=2)
    right.set_xlabel("Budget B (% of behaviour)")
    right.set_ylabel("Completion time (s)")
    right.set_title("(b) The speed law; runs the guarantee applies to", fontsize=7)
    for axis in (left, right):
        axis.xaxis.label.set_size(8)
        axis.yaxis.label.set_size(8)
        axis.tick_params(labelsize=7)
        axis.spines[["top", "right"]].set_visible(False)
    fig.savefig(folder / "figure2.pdf")
    fig.savefig(folder / "figure2.png", dpi=300)
    plt.close(fig)
    return True


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--results", type=Path, default=Path("results"))
    parser.add_argument("--fastest-stage", type=float, default=120.0,
                        help="run time of the fastest slow verifier stage, in seconds")
    parser.add_argument("--workload", default="link-failure", help="workload shown in panel (a)")
    args = parser.parse_args()

    table = verdicts(args.results, args.fastest_stage)
    lines = ["| Hypothesis | Verdict | Evidence |", "| --- | --- | --- |"]
    lines += [f"| {name} | {verdict} | {evidence} |" for name, verdict, evidence in table]
    (args.results / "summary.md").write_text("\n".join(lines) + "\n")
    for name, verdict, evidence in table:
        print(f"{name:<30}{verdict:<6}{evidence}")
    if not table:
        print(f"no result files in {args.results}")
    drawn = figure(args.results, args.workload)
    print("figure written" if drawn else "figure skipped (no data, or matplotlib is not installed)")


if __name__ == "__main__":
    main()
