"""The counterexample of Theorem 2: two changes that are free alone and costly together.

On a ring of four routers A, Z, B, X the link A-Z is made cheap, so A and B
reach each other through Z. Lowering the cost of X-A alone moves no traffic,
and neither does lowering the cost of B-X alone. Lowering both moves the
traffic between A and B onto the path through X.

The script applies the two changes, one commit per interface, under each guard
and records what the guard admitted and the exposure that resulted. A guard
that prices each change on its own admits all of it and ends above the budget;
the joint gate does not. With ``--host`` the four states (base, first change,
second change, both) are also given to Batfish, which must agree with the
model on every one of them. ``lab/run.py interaction`` checks the same four
states on real routers.

Example:
    python experiments/interaction.py --seeds 30 --out results/interaction.csv
"""

from __future__ import annotations

import argparse
import random
import tempfile
from pathlib import Path

from bounded_exposure import NO_FAILURE, next_hops
from bounded_exposure.guards import GUARDS

from common import (Network, add_network_arguments, add_run_arguments, add_verifier_arguments,
                    build_meter, build_network, build_verifier, run_all, write_rows)

PRICED = ("joint-gate", "isolated-cap", "current-state-cap", "declared-ledger", "additive-ledger")
STATES = ("base", "first", "second", "both")


def ring(network: Network) -> tuple:
    """Four routers A, Z, B, X that form a cycle A-Z-B-X-A, the border router not among them if possible."""
    topology = network.topology
    linked = {frozenset(link) for link in topology.links}
    border = {router for _, router in topology.neighbours}
    found = [(a, z, b, x) for a in topology.nodes for z in topology.nodes for b in topology.nodes
             for x in topology.nodes if len({a, z, b, x}) == 4
             and all(frozenset(pair) in linked for pair in ((a, z), (z, b), (b, x), (x, a)))]
    if not found:
        raise SystemExit("the topology has no cycle of four routers")
    return min(found, key=lambda cycle: (cycle[0] in border, cycle))


def states(network: Network) -> dict:
    """The four states of the counterexample, and the single-interface steps between them."""
    a, z, b, x = ring(network)
    base = network.initial.with_link_cost(a, z, 1)
    first = base.with_link_cost(x, a, 2)
    second = base.with_link_cost(b, x, 2)
    both = first.with_link_cost(b, x, 2)
    return {"base": base, "first": first, "second": second, "both": both,
            "steps": [(x, a), (a, x), (b, x), (x, b)], "ring": (a, z, b, x)}


def run(guard: str, budget: float, seed: int, args: argparse.Namespace) -> dict:
    network = build_network(args, seed)
    case = states(network)
    truth = build_meter(network, args)
    _, pipeline, bucket = build_verifier(args)
    gateway = GUARDS[guard](build_meter(network, args), case["base"], budget, pipeline, bucket)
    admitted = sum(gateway.propose(0.0, gateway.live.with_cost(arc, 2), "interaction").accepted
                   for arc in case["steps"])
    exposure = truth.distance(gateway.live, case["base"])
    return {
        "topology": network.name, "failure_depth": args.failure_depth, "guard": guard, "seed": seed,
        "budget": budget, "price_of_first_alone": round(truth.distance(case["first"], case["base"]), 6),
        "price_of_second_alone": round(truth.distance(case["second"], case["base"]), 6),
        "price_of_both": round(truth.distance(case["both"], case["base"]), 6),
        "steps_admitted": admitted, "exposure": round(exposure, 6),
        "above_budget": int(exposure > budget + 1e-9),
    }


def check_with_batfish(args: argparse.Namespace) -> int:
    """Give the four states to Batfish; return the number of disagreements with the model."""
    from pybatfish.client.session import Session

    from batfish_agreement import compare, write_snapshot
    from bounded_exposure.render import Addressing

    bf = Session(host=args.host)
    errors = 0
    for seed in range(args.first_seed, args.first_seed + args.seeds):
        network = build_network(args, seed)
        plan, case = Addressing(network.topology), states(network)
        bf.set_network(f"bounded-exposure-interaction-{network.name}-{seed}")
        for name in STATES:
            with tempfile.TemporaryDirectory() as folder:
                write_snapshot(network, case[name], plan, Path(folder))
                bf.init_snapshot(folder, name=name, overwrite=True)
            result = compare(bf, name, network, case[name], NO_FAILURE, plan, random.Random(seed), args.sample)
            wrong = result["next_hop_errors"] + result["outcome_errors"] + result["export_errors"]
            errors += wrong
            print(f"seed {seed}, state {name}: {wrong} disagreements between Batfish and the model", flush=True)
            bf.delete_snapshot(name)
    return errors


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    add_network_arguments(parser)
    add_verifier_arguments(parser, workers=(32,), burst=32)
    parser.set_defaults(rows=2, columns=2)
    parser.add_argument("--guards", nargs="+", choices=PRICED, default=list(PRICED))
    parser.add_argument("--budget", type=float, default=0.02)
    parser.add_argument("--host", help="address of a Batfish service that checks the four states")
    parser.add_argument("--sample", type=int, default=40, help="Batfish: slices traced per state")
    add_run_arguments(parser, "results/interaction.csv")
    args = parser.parse_args()

    tasks = [(guard, args.budget, seed, args) for guard in args.guards
             for seed in range(args.first_seed, args.first_seed + args.seeds)]
    rows = run_all(run, tasks, args.jobs, args.out)
    write_rows(args.out, rows)

    free = [r for r in rows if not r["price_of_first_alone"] and not r["price_of_second_alone"]
            and r["price_of_both"] > r["budget"]]
    print(f"{len(free)} of {len(rows)} runs hold the counterexample: each change free alone, both above the budget")
    print(f"{'guard':<20}{'runs':>6}{'all steps admitted':>20}{'above budget':>14}")
    for guard in args.guards:
        cell = [r for r in free if r["guard"] == guard]
        print(f"{guard:<20}{len(cell):>6}{sum(r['steps_admitted'] == 4 for r in cell):>20}"
              f"{sum(r['above_budget'] for r in cell):>14}")
    errors = check_with_batfish(args) if args.host else 0
    if args.host:
        print(f"Batfish and the model disagree in {errors} places over the four states")
    sound = all(not r["above_budget"] for r in free if r["guard"] in ("joint-gate", "additive-ledger"))
    raise SystemExit(int(errors > 0 or not sound or not free))


if __name__ == "__main__":
    main()
