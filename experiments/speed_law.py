"""Experiment E2 in simulated time: the speed law for closed-loop change.

An honest agent blocks attack traffic whose total weight is the change ``M``.
For every budget, foresight, burst and seed the script records the completion
time, the lower bound that holds for any policy with that foresight
(Theorem 3), the batch-and-wait guarantee (Theorem 4) and whether every
verdict arrived within the delay bound ``D``. The guarantee is stated for an
agent without foresight; it applies when verification tokens never run out and
the budget exceeds the heaviest step, so other runs are reported but not held
to it.

Example:
    python experiments/speed_law.py --budgets 0.02 0.05 0.1 0.2 --seeds 30 \
        --out results/speed_law.csv
"""

from __future__ import annotations

import argparse
import random

from bounded_exposure import Decision, batch_and_wait_bound, time_lower_bound
from bounded_exposure.agents import FirewallRemediation, ForesightRemediation
from bounded_exposure.guards import JointGate

from common import (CUSTOMER, Network, add_network_arguments, add_run_arguments,
                    add_verifier_arguments, build_meter, build_network, build_verifier, median,
                    recorder, run_all, verdict, write_rows)


class CountingGate(JointGate):
    """The joint gate, counting the proposals refused for lack of a token."""

    token_refusals = 0

    def propose(self, now, config, agent="agent"):
        decision = super().propose(now, config, agent)
        self.token_refusals += decision is Decision.NO_TOKEN
        return decision


def attack_slices(network: Network, rng: random.Random, change: float,
                  granularity: str = "slice") -> list[tuple]:
    """Attack traffic to block, drawn at random until its weight reaches ``change``.

    With ``slice`` granularity each target is one open customer slice
    ``(source, destination, service)``. With ``source`` granularity each target
    is all traffic of one service from one router, ``(source, None, service)``:
    a compromised site, blocked by one rule.
    """
    weights, nodes = network.units.weights, network.topology.nodes
    closed = lambda s, d, c: any(rule[1] == s and rule[2] in (None, d) and rule[3] in (None, c)
                                 for rule in network.policy if rule[0] == s)
    if granularity == "slice":
        targets = [u[1:] for u in sorted(weights) if u[0] == "slice" and u[3] in CUSTOMER
                   and u not in network.units.protected and not closed(*u[1:])]
    else:
        targets = [(s, None, c) for s in nodes for c in CUSTOMER]
    rng.shuffle(targets)
    chosen, total = [], 0.0
    for target in targets:
        if total >= change:
            break
        chosen.append(target)
        total += target_weight(network, target)
    return chosen


def target_weight(network: Network, target: tuple) -> float:
    """The weight of the slices one target's deny rule newly stops."""
    source, destination, service = target
    weights = network.units.weights
    closed = lambda d: any(rule[1] == source and rule[2] in (None, d) and rule[3] in (None, service)
                           for rule in network.policy if rule[0] == source)
    ends = network.topology.nodes if destination is None else (destination,)
    return sum(weights[("slice", source, d, service)] for d in ends if d != source and not closed(d))


def run(budget: float, foresight: float, burst: int, seed: int, args: argparse.Namespace) -> dict:
    """One run; ``foresight`` is given as a multiple of the budget."""
    args = argparse.Namespace(**{**vars(args), "burst": burst})
    network = build_network(args, seed)
    rng = random.Random(seed)
    targets = attack_slices(network, rng, args.change, args.granularity)
    heaviest = max(target_weight(network, t) for t in targets)
    stages, pipeline, bucket = build_verifier(args)
    gateway = CountingGate(
        build_meter(network, args), network.initial, budget, pipeline, bucket,
        judge=verdict(network.policy, [(s, s, d, c) for s, d, c in targets]),
        durations=lambda config: [s.timeout * rng.uniform(args.fastest, 1.0) for s in stages],
        record=recorder(args, "speed-law", budget, foresight, burst, seed))
    if foresight > 0:
        agent = ForesightRemediation(network.topology, rng, targets,
                                     lambda target: target_weight(network, target), foresight * budget)
    else:
        agent = FirewallRemediation(network.topology, rng, targets)

    now = 0.0
    while not agent.done:
        agent.step(now, gateway)
        now += args.tick
    completed = now - args.tick
    moved = gateway.meter.distance(gateway.live, network.initial)
    delay = pipeline.delay_bound(burst)
    # A step that goes through the planned path is foresight of that step's size.
    used = max(foresight * budget, heaviest) if agent.planned else 0.0
    lower = time_lower_bound(moved, budget, used, gateway.least_delay)
    row = {
        "topology": network.name, "failure_depth": args.failure_depth,
        "budget": budget, "foresight": foresight, "burst": burst, "seed": seed,
        "change": round(moved, 6), "heaviest_unit": round(heaviest, 6),
        "completion_time": completed, "lower_bound": round(lower, 3),
        "foresight_used": round(used, 6),
        "least_delay": round(gateway.least_delay, 3), "largest_delay": round(gateway.largest_delay, 3),
        "delay_bound": round(delay, 3),
        "certificates_within_delay_bound": int(gateway.largest_delay <= delay + 1e-9),
        "token_refusals": gateway.token_refusals, "planned_steps": agent.planned,
        "meets_lower_bound": int(completed >= lower - args.tick),
    }
    if foresight == 0 and budget > heaviest:
        upper = batch_and_wait_bound(moved, budget, heaviest, delay)
        row["upper_bound"] = round(upper, 3)
        row["meets_upper_bound"] = "" if gateway.token_refusals else int(completed <= upper + args.tick)
    else:
        row["upper_bound"] = row["meets_upper_bound"] = ""
    return row


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    add_network_arguments(parser)
    add_verifier_arguments(parser, workers=(32,), burst=32)
    parser.add_argument("--budgets", type=float, nargs="+", default=[0.02, 0.05, 0.1, 0.2])
    parser.add_argument("--foresights", type=float, nargs="+", default=[0.0],
                        help="foresight of the agent, as multiples of the budget")
    parser.add_argument("--bursts", type=int, nargs="+", default=None,
                        help="bursts of the token bucket to sweep (default: --burst)")
    parser.add_argument("--change", type=float, default=0.3, help="total weight the agent must block")
    parser.add_argument("--granularity", choices=("slice", "source"), default="slice",
                        help="what one deny rule blocks: one slice, or one service of one source router")
    parser.add_argument("--fastest", type=float, default=0.6,
                        help="shortest stage run, as a fraction of the stage timeout")
    parser.add_argument("--tick", type=float, default=1.0, help="simulated seconds between agent steps")
    add_run_arguments(parser, "results/speed_law.csv")
    args = parser.parse_args()

    tasks = [(budget, foresight, burst, seed, args) for budget in args.budgets
             for foresight in args.foresights for burst in (args.bursts or [args.burst])
             for seed in range(args.first_seed, args.first_seed + args.seeds)]
    rows = run_all(run, tasks, args.jobs, args.out)
    write_rows(args.out, rows)

    print(f"{'budget':>8}{'foresight':>10}{'burst':>6}{'runs':>6}{'median time':>13}{'below lower':>13}"
          f"{'above upper':>13}{'late verdicts':>15}{'token-limited':>15}")
    for budget in args.budgets:
        for foresight in args.foresights:
            for burst in (args.bursts or [args.burst]):
                cell = [r for r in rows if (r["budget"], r["foresight"], r["burst"]) == (budget, foresight, burst)]
                print(f"{budget:>8}{foresight:>10}{burst:>6}{len(cell):>6}"
                      f"{median(r['completion_time'] for r in cell):>13.0f}"
                      f"{sum(not r['meets_lower_bound'] for r in cell):>13}"
                      f"{sum(r['meets_upper_bound'] == 0 for r in cell):>13}"
                      f"{sum(not r['certificates_within_delay_bound'] for r in cell):>15}"
                      f"{sum(bool(r['token_refusals']) for r in cell):>15}")


if __name__ == "__main__":
    main()
