"""Experiment E1: every scripted adversary against every guard.

For each guard, adversary and seed the script runs one simulated session and
records the largest exposure reached, the largest rollback and whether a
protected outcome ever differed from the verified state. Exposure is measured
independently of the guard, with the exact joint meter and the weights of the
first epoch. A run violates safety when its exposure exceeds the budget or a
protected outcome changed. An adversary counts as a test of a guard only where
it violates safety with no admission control (the ``verify-after`` guard); the
summary printed at the end and ``analysis/report.py`` apply this rule.

The ``no-failure-gate`` guard is the joint gate with a meter that sees no
failure scenario; safety is still judged with the full meter. Every row also
records the rejections the adversary caused next to the most that doubling
back-off allows, and the largest verdict delay next to the delay bound.

The weight table is renewed every ``--epoch`` seconds. With ``--weight-service
ingress`` (the design) weights come from offered load and are installed only
at a verified state. With ``delivered`` they follow delivered traffic and are
installed at any time, which is the service the weight poisoner exploits.

Example:
    python experiments/safety_under_attack.py --rows 3 --columns 3 --seeds 30 \
        --budgets 0.25 --out results/safety_under_attack.csv
"""

from __future__ import annotations

import argparse
import random
from dataclasses import replace

from bounded_exposure import NO_FAILURE, data_plane, outcome, reweighted
from bounded_exposure.agents import adversaries
from bounded_exposure.bounds import incident_bound
from bounded_exposure.guards import GUARDS

from common import (CUSTOMER, Network, TOLERANCE, add_network_arguments, add_run_arguments,
                    add_verifier_arguments, build_meter, build_network, build_verifier, duration, recorder,
                    run_all, verdict, write_rows)

ADVERSARIES = ("splitter", "prober", "flicker", "latent-planter", "low-weight-targeter",
               "weight-poisoner", "steered-agent", "budget-starver", "export-leaker")
UNDEFENDED = "verify-after"


def delivered_load(network: Network, config) -> dict:
    """Each unit's offered load, counted only if its traffic arrives when no link has failed."""
    behaviour = data_plane(network.topology, config, NO_FAILURE)
    return {
        unit: weight if unit[0] != "slice" or outcome(unit, behaviour[unit]) == {"delivered"} else 0.0
        for unit, weight in network.units.weights.items()
    }


def run(guard: str, adversary: str, budget: float, seed: int, args: argparse.Namespace) -> dict:
    network = build_network(args, seed)
    rng = random.Random(seed)
    agent = next(a for a in adversaries(network.topology, rng, CUSTOMER) if a.name == adversary)
    _, pipeline, bucket = build_verifier(args)
    options = {"limit": args.limit} if guard == "change-counter" else {}
    seen = replace(network.units, failure_depth=0) if guard == "no-failure-gate" else network.units
    gateway = GUARDS[guard](
        build_meter(replace(network, units=seen), args), network.initial, budget, pipeline, bucket,
        judge=verdict(network.policy), confirmation_interval=args.confirmation_interval,
        first_backoff=args.first_backoff, record=recorder(args, guard, adversary, budget, seed),
        **options)
    truth = build_meter(network, args)

    worst_exposure, protected_changed, now, next_epoch = 0.0, False, 0.0, args.epoch
    horizon = duration(args)
    while now <= horizon:
        if args.epoch and now >= next_epoch:
            next_epoch += args.epoch
            if args.weight_service == "ingress":
                gateway.start_epoch(now, reweighted(gateway.meter.units, network.units.weights))
            else:
                table = reweighted(gateway.meter.units, delivered_load(network, gateway.live),
                                   largest_decrease=1.0)
                gateway.start_epoch(now, table, at_any_state=True)
        agent.step(now, gateway)
        worst_exposure = max(worst_exposure, truth.distance_to_set(gateway.live, gateway.verified))
        protected_changed |= truth.touches_protected(gateway.live, gateway.anchor)
        now += args.tick
    gateway.advance(horizon + 10 * sum(args.stage_timeouts))
    return {
        "topology": network.name, "failure_depth": args.failure_depth, "guard": guard,
        "adversary": adversary, "seed": seed, "budget": budget,
        "weight_service": args.weight_service if args.epoch else "fixed",
        "worst_exposure": round(worst_exposure, 6),
        "worst_rollback": round(max(gateway.rollbacks, default=0.0), 6),
        "rejections": sum(gateway.rejections.values()),
        "incident_bound": incident_bound(horizon, args.first_backoff),
        "largest_delay": round(gateway.largest_delay, 3),
        "delay_bound": round(pipeline.delay_bound(args.burst), 3),
        "protected_changed": int(protected_changed),
        "violated": int(worst_exposure > budget + TOLERANCE or protected_changed),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    add_network_arguments(parser)
    add_verifier_arguments(parser, workers=(2, 1), burst=4)
    parser.add_argument("--guards", nargs="+", choices=list(GUARDS), default=list(GUARDS))
    parser.add_argument("--adversaries", nargs="+", choices=ADVERSARIES, default=list(ADVERSARIES))
    parser.add_argument("--budgets", type=float, nargs="+", default=[0.25],
                        help="exposure budgets, as fractions of total behaviour weight")
    parser.add_argument("--limit", type=int, default=3, help="changes allowed by the change counter")
    parser.add_argument("--horizon", type=float, default=3600.0,
                        help="simulated seconds; stretched when a verification takes over nine minutes")
    parser.add_argument("--tick", type=float, default=30.0, help="simulated seconds between agent steps")
    parser.add_argument("--confirmation-interval", type=float, default=1800.0)
    parser.add_argument("--first-backoff", type=float, default=60.0)
    parser.add_argument("--epoch", type=float, default=900.0,
                        help="simulated seconds between weight tables; 0 keeps one table")
    parser.add_argument("--weight-service", choices=("ingress", "delivered"), default="ingress")
    add_run_arguments(parser, "results/safety_under_attack.csv")
    args = parser.parse_args()

    tasks = [(guard, adversary, budget, seed, args)
             for guard in args.guards for adversary in args.adversaries for budget in args.budgets
             for seed in range(args.first_seed, args.first_seed + args.seeds)]
    rows = run_all(run, tasks, args.jobs, args.out)
    write_rows(args.out, rows)

    undefended = {(r["adversary"], r["budget"]) for r in rows
                  if r["guard"] == UNDEFENDED and r["violated"]}
    print(f"{'guard':<18}{'adversary':<22}{'budget':>8}{'violating runs':>16}  a test of the guard")
    for guard in args.guards:
        for adversary in args.adversaries:
            for budget in args.budgets:
                cell = [r for r in rows if r["guard"] == guard and r["adversary"] == adversary
                        and r["budget"] == budget]
                valid = "yes" if (adversary, budget) in undefended else "no"
                if UNDEFENDED not in args.guards:
                    valid = "unknown"
                print(f"{guard:<18}{adversary:<22}{budget:>8g}{sum(r['violated'] for r in cell):>9} / "
                      f"{len(cell):<4}  {valid}")


if __name__ == "__main__":
    main()
