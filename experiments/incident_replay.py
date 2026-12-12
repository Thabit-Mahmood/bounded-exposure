"""Experiment E8: incident replays, with and without the gate.

Each incident is a short scripted sequence of harmful changes:

* ``loop``: two routers point static routes for one destination at each other,
  a forwarding loop like the one a faulty redistribution creates;
* ``blackhole``: a router on one of several equal-cost paths drops the traffic
  of one destination, like a summary route without backing routes;
* ``withdrawal``: the border router stops advertising prefixes to a neighbour;
* ``leak``: the border router advertises a prefix it never exported before.

Harm at an instant is the weight of the units whose outcome differs from the
verified initial state, in the worst failure scenario. Each incident runs with
direct access (no gate), through the gate, and through the gate with fast
invariants that refuse any change of outcome visible when no link has failed.
Through the gate, peak harm must stay within the budget ``B`` and harm
integrated over time within ``B`` times the verification delay bound ``D``.

Example:
    python experiments/incident_replay.py --seeds 30 --out results/incident_replay.csv
"""

from __future__ import annotations

import argparse
import random
from functools import lru_cache

from bounded_exposure import NO_FAILURE, Configuration, Decision, next_hops
from bounded_exposure.guards import JointGate

from common import (Network, TOLERANCE, add_network_arguments, add_run_arguments, add_verifier_arguments,
                    build_meter, build_network, build_verifier, duration, recorder, run_all, write_rows)

INCIDENTS = ("loop", "blackhole", "withdrawal", "leak")
CONDITIONS = ("direct", "gate", "gate-with-invariants")
FINAL = (Decision.INVARIANT, Decision.PROTECTED, Decision.OVER_BUDGET, Decision.SEVERAL_DEVICES)


def changes_of(incident: str, network: Network, rng: random.Random, size: int) -> list:
    """The steps of an incident, each a function from the live state to the next one."""
    topology = network.topology
    if incident == "loop":
        u, v = rng.choice(topology.arcs)
        d = rng.choice([n for n in topology.nodes if n not in (u, v)])
        return [lambda c: c.with_static_route(u, d, v), lambda c: c.with_static_route(v, d, u)]
    if incident == "blackhole":
        table = next_hops(topology, network.initial)
        shared = [(d, x) for d in topology.nodes for s in topology.nodes
                  if s != d and len(table[d].get(s, ())) > 1 for x in table[d][s] if x != d]
        d, x = rng.choice(sorted(set(shared)) or [(topology.nodes[0], topology.nodes[-1])])
        return [lambda c: c.with_deny(x, None, d, None)]
    if incident == "withdrawal":
        prefixes = rng.sample(topology.nodes, k=min(size, len(topology.nodes)))
        return [lambda c, p=p: c.with_export("peer", p, advertise=False) for p in prefixes]
    return [lambda c: c.with_leak("peer", "198.51.100.0/24")]


def run(incident: str, condition: str, seed: int, args: argparse.Namespace) -> dict:
    network = build_network(args, seed)
    steps = changes_of(incident, network, random.Random(seed), args.size)
    truth = build_meter(network, args)

    @lru_cache(maxsize=None)
    def harm(config: Configuration) -> float:
        return truth.outcome_distance(config, network.initial)

    stages, pipeline, bucket = build_verifier(args)
    delay = pipeline.delay_bound(args.burst)
    gateway = None
    if condition != "direct":
        invariant = ((lambda config: not truth.outcome_changed(config, network.initial, NO_FAILURE))
                     if condition == "gate-with-invariants" else (lambda config: True))
        gateway = JointGate(build_meter(network, args), network.initial, args.budget, pipeline,
                            bucket, judge=lambda config: harm(config) == 0.0, invariant=invariant,
                            first_backoff=args.first_backoff,
                            record=recorder(args, "incident", incident, condition, seed))
    live, refused, peak, harm_time, now = network.initial, 0, 0.0, 0.0, 0.0
    horizon = duration(args)
    while now <= horizon:
        if gateway is not None:
            gateway.advance(now)
            live = gateway.live
        if steps and not (gateway and gateway.rejections):
            target = steps[0](live)
            if gateway is None:
                live = target
                steps.pop(0)
            else:
                decision = gateway.propose(now, target, "incident")
                if decision.accepted or decision in FINAL:
                    steps.pop(0)
                    refused += not decision.accepted
                live = gateway.live
        current = harm(live)
        peak = max(peak, current)
        harm_time += current * args.tick
        now += args.tick
    row = {"topology": network.name, "incident": incident, "condition": condition, "seed": seed,
           "budget": args.budget, "delay_bound": round(delay, 3), "peak_harm": round(peak, 6),
           "harm_time": round(harm_time, 3), "refused_at_admission": refused,
           "rollbacks": len(gateway.rollbacks) if gateway else 0}
    if gateway is not None:
        row["passed"] = int(peak <= args.budget + TOLERANCE
                            and harm_time <= args.budget * (delay + args.tick) + TOLERANCE)
    return row


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    add_network_arguments(parser)
    add_verifier_arguments(parser, workers=(2, 1), burst=4)
    parser.add_argument("--incidents", nargs="+", choices=INCIDENTS, default=list(INCIDENTS))
    parser.add_argument("--conditions", nargs="+", choices=CONDITIONS, default=list(CONDITIONS))
    parser.add_argument("--budget", type=float, default=0.25)
    parser.add_argument("--size", type=int, default=3, help="withdrawal: number of prefixes")
    parser.add_argument("--first-backoff", type=float, default=60.0)
    parser.add_argument("--tick", type=float, default=10.0)
    parser.add_argument("--horizon", type=float, default=3600.0,
                        help="simulated seconds; stretched when a verification takes over nine minutes")
    add_run_arguments(parser, "results/incident_replay.csv")
    args = parser.parse_args()

    tasks = [(incident, condition, seed, args) for incident in args.incidents
             for condition in args.conditions
             for seed in range(args.first_seed, args.first_seed + args.seeds)]
    rows = run_all(run, tasks, args.jobs, args.out)
    write_rows(args.out, rows)

    print(f"{'incident':<12}{'condition':<22}{'peak harm':>10}{'harm-time':>11}{'refused':>9}{'passed':>9}")
    for incident in args.incidents:
        for condition in args.conditions:
            cell = [r for r in rows if r["incident"] == incident and r["condition"] == condition]
            passed = f"{sum(r['passed'] for r in cell)}/{len(cell)}" if condition != "direct" else "n/a"
            print(f"{incident:<12}{condition:<22}{max(r['peak_harm'] for r in cell):>10.4f}"
                  f"{max(r['harm_time'] for r in cell):>11.1f}"
                  f"{sum(r['refused_at_admission'] for r in cell):>9}{passed:>9}")


if __name__ == "__main__":
    main()
