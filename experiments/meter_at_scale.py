"""Experiment E4: the latency and the false blocks of both meter tiers.

For every seed the script takes a live state two admitted changes away from its
anchor and proposes one further change of each type. It times the footprint
tier and the exact tier in the order the gateway runs them (the protected
check, then the price), and records what each tier charges. The footprint tier
blocks falsely when the distance already spent plus its charge exceeds the
budget for a change whose exact price fits. The script also reports how many failure scenarios the exact tier
had to evaluate after skipping repeats.

The summary compares the admission latency of each change type, on the tier
that decides it, with the fastest slow verifier stage.

Example:
    python experiments/meter_at_scale.py --graphml topologies/Geant2012.graphml \
        --failure-depth 2 --engine fast --seeds 30 --out results/meter_at_scale.csv
"""

from __future__ import annotations

import argparse
import random
from time import perf_counter

from bounded_exposure import footprint_distance

from common import (CUSTOMER, Network, add_network_arguments, add_run_arguments, build_meter,
                    build_network, median, run_all, write_rows)

LOCAL = ("deny-rule", "static-route", "export-policy")
ROUTING = ("ospf-cost", "interface-shutdown")


def one_change(kind: str, network: Network, live, rng: random.Random):
    """``live`` with one random change of the given kind."""
    topology = network.topology
    if kind == "deny-rule":
        source, destination = rng.sample(topology.nodes, 2)
        return live.with_deny(source, source, destination, rng.choice(CUSTOMER))
    if kind == "static-route":
        device, hop = rng.choice(topology.arcs)
        destination = rng.choice([n for n in topology.nodes if n != device])
        return live.with_static_route(device, destination, hop)
    if kind == "export-policy":
        return live.with_export("peer", rng.choice(topology.nodes), advertise=False)
    arc = rng.choice(topology.arcs)
    if kind == "ospf-cost":
        return live.with_cost(arc, live.costs[arc] + rng.randint(1, 4))
    return live.with_shutdown(*arc)


def run(seed: int, args: argparse.Namespace) -> list[dict]:
    network = build_network(args, seed)
    rng = random.Random(seed)
    anchor = network.initial
    live = one_change("deny-rule", network, one_change("ospf-cost", network, anchor, rng), rng)
    rows = []
    for kind in LOCAL + ROUTING:
        candidate = one_change(kind, network, live, rng)
        meter = build_meter(network, args)
        bound = meter.distance(live, anchor)
        started = perf_counter()
        charged = footprint_distance(network.units, live, candidate)
        footprint_seconds = perf_counter() - started
        started = perf_counter()
        meter.touches_protected(live, candidate)
        price = meter.distance(candidate, anchor)
        exact_seconds = perf_counter() - started
        local = charged < 1.0
        row = {
            "topology": network.name, "nodes": len(network.topology.nodes),
            "links": len(network.topology.links), "failure_depth": args.failure_depth,
            "scenarios": len(network.units.scenarios), "engine": args.engine, "seed": seed,
            "change": kind, "deciding_tier": "footprint" if local else "exact",
            "footprint_seconds": round(footprint_seconds, 6),
            "exact_seconds": round(exact_seconds, 6),
            "admission_seconds": round(footprint_seconds + (0.0 if local else exact_seconds), 6),
            "live_distance": round(bound, 9), "footprint_charge": round(charged, 9),
            "exact_price": round(price, 9),
        }
        if args.engine == "fast":
            row["scenarios_evaluated"] = meter.distinct_scenarios(candidate, anchor)
        rows.append(row)
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    add_network_arguments(parser)
    parser.add_argument("--budgets", type=float, nargs="+", default=[0.0025, 0.005, 0.01, 0.02, 0.05],
                        help="budgets at which the footprint tier's false blocks are counted")
    parser.add_argument("--fastest-stage", type=float, default=120.0,
                        help="run time of the fastest slow verifier stage, in seconds")
    add_run_arguments(parser, "results/meter_at_scale.csv")
    args = parser.parse_args()

    tasks = [(seed, args) for seed in range(args.first_seed, args.first_seed + args.seeds)]
    rows = run_all(run, tasks, args.jobs, args.out)
    write_rows(args.out, rows)

    first = rows[0]
    print(f"{first['topology']}: {first['nodes']} routers, {first['links']} links, "
          f"{first['scenarios']} scenarios at failure depth {first['failure_depth']}")
    print(f"{'change':<20}{'tier':<11}{'median s':>10}{'worst s':>10}{'under stage':>13}"
          + "".join(f"{'FB@' + format(b, 'g'):>10}" for b in args.budgets))
    for kind in LOCAL + ROUTING:
        cell = [r for r in rows if r["change"] == kind]
        times = [r["admission_seconds"] for r in cell]
        line = (f"{kind:<20}{cell[0]['deciding_tier']:<11}{median(times):>10.4f}{max(times):>10.4f}"
                f"{sum(t < args.fastest_stage for t in times):>9}/{len(times):<3}")
        for budget in args.budgets:
            fits = [r for r in cell if r["exact_price"] <= budget]
            blocked = sum(r["live_distance"] + r["footprint_charge"] > budget for r in fits)
            line += f"{f'{blocked}/{len(fits)}':>10}"
        print(line)
    print("FB@b: changes the footprint tier alone would refuse at budget b, "
          "among those whose exact price fits")


if __name__ == "__main__":
    main()
