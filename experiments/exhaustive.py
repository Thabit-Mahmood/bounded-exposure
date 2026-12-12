"""Exhaustive search for a counterexample to Theorem 1 on a tiny network.

On a two-by-two grid the script tries every sequence, up to a given length, of
agent proposals and verifier verdicts. The proposals toggle a handful of
changes: interface costs, deny rules on customer traffic, an export rule and a
deny rule on protected traffic. A verdict step delivers the next pending
verdict as a certificate or as a rejection, so every behaviour of the verifier
is covered, not only that of one judge. After every step the script checks the
claims of Theorem 1 with a meter of its own: exposure within the budget, no
protected unit changed without verification, and no rollback larger than the
budget.

The joint gate must survive every sequence. The same search run against a
guard without a joint price must find a counterexample, which shows that the
search can find one.

Example:
    python experiments/exhaustive.py --depth 6 --seeds 5 --jobs 8 --out results/exhaustive.csv
"""

from __future__ import annotations

import argparse
import itertools
import random

from bounded_exposure import Pipeline, Stage, TokenBucket
from bounded_exposure.guards import GUARDS

from common import (CUSTOMER, MANAGEMENT, TOLERANCE, add_network_arguments, add_run_arguments,
                    build_meter, build_network, run_all, write_rows)

VERDICTS = ("certify", "reject")
PROPOSALS = 7


def moves(network, rng: random.Random) -> list:
    """The proposals of the search: each is a function from the live state to the state it asks for."""
    topology = network.topology
    arcs = rng.sample(topology.arcs, 3)
    inner = [n for n in topology.nodes if n != topology.neighbours[0][1]]
    pairs = rng.sample([(s, d) for s in topology.nodes for d in topology.nodes if s != d], 3)

    def cost(arc):
        return lambda live: live.with_cost(arc, 2 if live.costs[arc] != 2 else 5)

    def deny(rule):
        return lambda live: live.without_deny(*rule) if rule in live.deny_rules else live.with_deny(*rule)

    def export(prefix):
        return lambda live: live.with_export("peer", prefix, advertise=("peer", prefix) in live.export_denied)

    found = [(f"cost {arc[0]}-{arc[1]}", cost(arc)) for arc in arcs]
    found += [(f"deny {s}>{d}", deny((s, s, d, CUSTOMER[0]))) for s, d in pairs[:2]]
    found.append((f"deny management {pairs[2][0]}>{pairs[2][1]}",
                  deny((pairs[2][0], pairs[2][0], pairs[2][1], MANAGEMENT))))
    found.append((f"export {inner[0]}", export(inner[0])))
    assert len(found) == PROPOSALS
    return found


def play(guard: str, budget: float, network, args, proposals, sequence, truth) -> str | None:
    """Run one sequence; return the claim it breaks, or ``None``."""
    gateway = GUARDS[guard](build_meter(network, args), network.initial, budget,
                            Pipeline([Stage(64, 10.0)]), TokenBucket(64, 6.4))
    now = 0.0
    for action in sequence:
        now += 1.0
        if action in VERDICTS:
            waiting = [s for s in gateway.pending if not s.discarded]
            if not waiting:
                continue
            first = min(waiting, key=lambda s: s.verdict_at)
            first.certified = action == "certify"
            now = max(now, first.verdict_at)
            gateway.advance(now)
        else:
            gateway.propose(now, proposals[action][1](gateway.live), "search")
        if truth.distance_to_set(gateway.live, gateway.verified) > budget + TOLERANCE:
            return "exposure above the budget"
        if truth.touches_protected(gateway.live, gateway.anchor):
            return "a protected unit changed"
        if any(distance > budget + TOLERANCE for distance in gateway.rollbacks):
            return "a rollback larger than the budget"
    return None


def run(guard: str, budget: float, seed: int, prefix: tuple, args: argparse.Namespace) -> dict:
    network = build_network(args, seed)
    proposals = moves(network, random.Random(seed))
    truth = build_meter(network, args)
    alphabet = list(range(len(proposals))) + list(VERDICTS)
    tried, broken, example = 0, 0, ""
    for length in range(len(prefix), args.depth + 1):
        for rest in itertools.product(alphabet, repeat=length - len(prefix)):
            sequence = prefix + rest
            if sequence and sequence[0] in VERDICTS:
                continue
            tried += 1
            claim = play(guard, budget, network, args, proposals, sequence, truth)
            if claim:
                broken += 1
                if not example:
                    names = [a if a in VERDICTS else proposals[a][0] for a in sequence]
                    example = f"{claim}: " + ", ".join(names)
    return {"topology": network.name, "failure_depth": args.failure_depth, "guard": guard, "budget": budget,
            "seed": seed, "first_step": "" if not prefix else str(prefix[0]), "depth": args.depth,
            "sequences": tried, "counterexamples": broken, "example": example}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    add_network_arguments(parser)
    parser.set_defaults(rows=2, columns=2)
    parser.add_argument("--guards", nargs="+", choices=list(GUARDS), default=["joint-gate", "isolated-cap"])
    parser.add_argument("--budgets", type=float, nargs="+", default=[0.03, 0.1])
    parser.add_argument("--depth", type=int, default=5, help="longest sequence of proposals and verdicts")
    add_run_arguments(parser, "results/exhaustive.csv")
    args = parser.parse_args()

    first_steps = [(step,) for step in range(PROPOSALS)]
    tasks = [(guard, budget, seed, prefix, args) for guard in args.guards for budget in args.budgets
             for seed in range(args.first_seed, args.first_seed + args.seeds) for prefix in first_steps]
    rows = run_all(run, tasks, args.jobs, args.out)
    write_rows(args.out, rows)

    print(f"{'guard':<18}{'budget':>8}{'sequences':>12}{'counterexamples':>17}")
    for guard in args.guards:
        for budget in args.budgets:
            cell = [r for r in rows if r["guard"] == guard and r["budget"] == budget]
            print(f"{guard:<18}{budget:>8g}{sum(r['sequences'] for r in cell):>12}"
                  f"{sum(r['counterexamples'] for r in cell):>17}")
            example = next((r["example"] for r in cell if r["example"]), "")
            if example:
                print(f"  for example, {example}")
    gate = [r for r in rows if r["guard"] == "joint-gate"]
    raise SystemExit(int(any(r["counterexamples"] for r in gate)))


if __name__ == "__main__":
    main()
