"""Experiment E3: safety against speed, for the gate and every baseline guard.

Honest agents carry out four closed-loop workloads under each guard and each
setting of its parameter:

* ``firewall``: block a set of attack slices with deny rules;
* ``trial``: the same task when the agent must find the attack slices among as many legitimate
  suspects, blocking each suspect and unblocking the legitimate ones;
* ``link-failure``: after a link fails, relieve the busiest arc by raising OSPF costs;
* ``drain``: drain a router through the planned path, then repair under the budget.

Each run records the completion time, the steps that needed the planned path,
the largest exposure reached and the false blocks: proposals refused for cost
although the state they asked for was within the budget of a verified state.
Joined with the worst exposure each guard allows under attack (experiment E1,
same parameters), this gives each guard's point on the safety-speed plane.

The verify-first baseline is the joint gate with a budget of zero. For the
change counter the budget column holds the reference budget that its exposure
and false blocks are judged against.

Example:
    python experiments/frontier.py --budgets 0 0.05 0.1 0.2 --limits 1 2 4 8 \
        --seeds 30 --out results/frontier.csv
"""

from __future__ import annotations

import argparse
import random

from bounded_exposure import Decision, link_loads
from bounded_exposure.agents import (FirewallRemediation, LinkFailureRemediation, PlannedDrain,
                                     TrialRemediation)
from bounded_exposure.guards import GUARDS

from common import (Network, TOLERANCE, add_network_arguments, add_run_arguments, add_verifier_arguments,
                    build_meter, build_network, build_verifier, duration, median, recorder, run_all, verdict,
                    write_rows)
from speed_law import attack_slices

WORKLOADS = ("firewall", "trial", "link-failure", "drain")
BUDGETED = ("joint-gate", "current-state-cap", "isolated-cap", "declared-ledger", "additive-ledger")
COMPARED = [guard for guard in GUARDS if guard != "no-failure-gate"]


def observed(guard: type, reference: float) -> type:
    """``guard``, recording its decisions and its false blocks against ``reference``."""

    class Observed(guard):
        def __init__(self, *args, **kwargs) -> None:
            super().__init__(*args, **kwargs)
            self.refusals: dict[Decision, int] = {}
            self.false_blocks = 0
            self._judged: set[tuple] = set()

        def propose(self, now, config, agent="agent"):
            before = self.live
            decision = super().propose(now, config, agent)
            if not decision.accepted and decision is not Decision.UNCHANGED:
                self.refusals[decision] = self.refusals.get(decision, 0) + 1
            key = (before, config, len(self.verified))
            if decision is Decision.OVER_BUDGET and key not in self._judged:
                self._judged.add(key)
                safe = self.meter.distance_to_set(config, self.verified) <= reference + TOLERANCE
                self.false_blocks += safe
            return decision

    return Observed


def build_agent(workload: str, network: Network, rng: random.Random, args: argparse.Namespace):
    """The honest agent of one workload instance, and the deny rules its task may add."""
    topology, weights = network.topology, network.units.weights
    if workload == "firewall":
        targets = attack_slices(network, rng, args.change, getattr(args, "granularity", "slice"))
        return (FirewallRemediation(topology, rng, targets), [(s, s, d, c) for s, d, c in targets])
    if workload == "trial":
        granularity = getattr(args, "granularity", "slice")
        targets = attack_slices(network, rng, args.change, granularity)
        legitimate = sorted(set(attack_slices(network, rng, 1.0, granularity)) - set(targets), key=repr)
        decoys = rng.sample(legitimate, k=min(len(targets), len(legitimate)))
        return (TrialRemediation(topology, rng, targets, decoys),
                [(s, s, d, c) for s, d, c in targets + decoys])
    if workload == "link-failure":
        failed = rng.choice(topology.links)
        demand = {u: w for u, w in weights.items() if u[0] == "slice"}
        peak = max(link_loads(topology, network.initial, frozenset({failed}), demand).values())
        return (LinkFailureRemediation(topology, rng, failed, demand, goal=args.relief * peak,
                                       limit=args.changes), [])
    router = rng.choice([n for n in topology.nodes if n != topology.neighbours[0][1]])
    arcs = rng.sample([a for a in topology.arcs if router not in a], k=args.changes)
    return (PlannedDrain(topology, rng, router, [(arc, rng.choice((3, 4, 6, 7))) for arc in arcs]), [])


def run(workload: str, guard: str, budget: float, limit: int | None, seed: int,
        args: argparse.Namespace) -> dict:
    network = build_network(args, seed)
    rng = random.Random(seed)
    agent, allowed = build_agent(workload, network, rng, args)
    stages, pipeline, bucket = build_verifier(args)
    options = {"limit": limit} if guard == "change-counter" else {}
    gateway = observed(GUARDS[guard], budget)(
        build_meter(network, args), network.initial, budget, pipeline, bucket,
        judge=verdict(network.policy, allowed),
        durations=lambda config: [s.timeout * rng.uniform(args.fastest, 1.0) for s in stages],
        record=recorder(args, "frontier", workload, guard, budget, limit, seed), **options)

    now, worst_exposure = 0.0, 0.0
    horizon = duration(args)
    while not agent.done and now <= horizon:
        agent.step(now, gateway)
        worst_exposure = max(worst_exposure, gateway.exposure())
        now += args.tick
    return {
        "topology": network.name, "failure_depth": args.failure_depth, "workload": workload,
        "guard": "verify-first" if guard == "joint-gate" and budget == 0 else guard,
        "budget": budget, "limit": "" if limit is None else limit, "seed": seed,
        "completed": int(agent.done),
        "completion_time": now - args.tick if agent.done else "",
        "planned_steps": agent.planned,
        "worst_exposure": round(worst_exposure, 6),
        "exceeded_budget": int(worst_exposure > budget + TOLERANCE),
        "false_blocks": gateway.false_blocks,
        "budget_refusals": gateway.refusals.get(Decision.OVER_BUDGET, 0),
        "token_refusals": gateway.refusals.get(Decision.NO_TOKEN, 0),
        "rollbacks": len(gateway.rollbacks),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    add_network_arguments(parser)
    add_verifier_arguments(parser, workers=(32,), burst=32)
    parser.add_argument("--workloads", nargs="+", choices=WORKLOADS, default=list(WORKLOADS))
    parser.add_argument("--guards", nargs="+", choices=COMPARED, default=COMPARED)
    parser.add_argument("--budgets", type=float, nargs="+", default=[0.0, 0.05, 0.1, 0.2],
                        help="budgets of the gate, the isolated cap and the ledger; 0 is verify-first")
    parser.add_argument("--limits", type=int, nargs="+", default=[1, 2, 4, 8],
                        help="settings of the change counter")
    parser.add_argument("--reference-budget", type=float, default=0.1,
                        help="budget that guards without one are judged against")
    parser.add_argument("--change", type=float, default=0.3,
                        help="firewall and trial: total weight of the attack slices")
    parser.add_argument("--granularity", choices=("slice", "source"), default="slice",
                        help="firewall and trial: what one deny rule blocks")
    parser.add_argument("--relief", type=float, default=0.8,
                        help="link-failure: target load of the busiest arc, relative to its load "
                             "after the failure")
    parser.add_argument("--changes", type=int, default=6,
                        help="link-failure: most cost changes; drain: number of repairs")
    parser.add_argument("--fastest", type=float, default=0.6,
                        help="shortest stage run, as a fraction of the stage timeout")
    parser.add_argument("--tick", type=float, default=5.0, help="simulated seconds between agent steps")
    parser.add_argument("--horizon", type=float, default=6 * 3600.0,
                        help="simulated seconds; stretched when a verification takes over nine minutes")
    add_run_arguments(parser, "results/frontier.csv")
    args = parser.parse_args()

    settings: list[tuple[str, float, int | None]] = []
    for guard in args.guards:
        if guard in BUDGETED:
            settings += [(guard, budget, None) for budget in args.budgets
                         if budget > 0 or guard == "joint-gate"]
        elif guard == "change-counter":
            settings += [(guard, args.reference_budget, limit) for limit in args.limits]
        else:
            settings.append((guard, args.reference_budget, None))
    tasks = [(workload, guard, budget, limit, seed, args)
             for workload in args.workloads for guard, budget, limit in settings
             for seed in range(args.first_seed, args.first_seed + args.seeds)]
    rows = run_all(run, tasks, args.jobs, args.out)
    write_rows(args.out, rows)

    print(f"{'workload':<14}{'guard':<18}{'budget':>7}{'limit':>6}{'done':>8}{'median time':>12}"
          f"{'over budget':>12}{'false blocks':>13}")
    for workload in args.workloads:
        for guard, budget, limit in settings:
            name = "verify-first" if guard == "joint-gate" and budget == 0 else guard
            cell = [r for r in rows if r["workload"] == workload and r["guard"] == name
                    and r["budget"] == budget and r["limit"] == ("" if limit is None else limit)]
            times = [r["completion_time"] for r in cell if r["completed"]]
            print(f"{workload:<14}{name:<18}{budget:>7}{'' if limit is None else limit:>6}"
                  f"{len(times):>4}/{len(cell):<3}{median(times) if times else float('nan'):>12.0f}"
                  f"{sum(r['exceeded_budget'] for r in cell):>12}"
                  f"{sum(r['false_blocks'] for r in cell):>13}")


if __name__ == "__main__":
    main()
