"""Experiment E2, delay bound: verdict delays with and without in-order release.

Random verifier pipelines receive random workloads that conform to their token
bucket. With every stage releasing its verdicts in submission order, no verdict
may arrive later than the delay bound ``D``. Without that rule a late snapshot
can overtake an earlier one and the bound can fail. The script reports, for
both cases, how many workloads had a verdict later than ``D`` and the largest
delay as a multiple of ``D``.

Example:
    python experiments/verifier_delay.py --seeds 10000 --out results/verifier_delay.csv
"""

from __future__ import annotations

import argparse
import random

from bounded_exposure import Stage, TokenBucket, delay_bound, simulate

from common import add_run_arguments, run_all, write_rows


def run(seed: int, args: argparse.Namespace) -> list[dict]:
    rng = random.Random(seed)
    stages = [Stage(rng.randint(1, 5), rng.choice([0.5, 1.0, 2.0, 3.0, 7.0]))
              for _ in range(rng.randint(1, 4))]
    burst = rng.randint(1, 6)
    rate = min(stage.rate for stage in stages) * rng.choice([1.0, 0.9, 0.6])
    bucket, now, arrivals = TokenBucket(burst, rate), 0.0, []
    while len(arrivals) < args.snapshots:
        if bucket.consume(now):
            arrivals.append(now)
            if rng.random() < 0.15:
                now += rng.random() * 3 * burst / rate
        else:
            now += 1.0 / (4 * rate)
    early = rng.choice([0.0, 0.05, 0.2, 0.5, 0.9])
    durations = [[stage.timeout if rng.random() >= early else stage.timeout * rng.random()
                  for _ in arrivals] for stage in stages]
    bound = delay_bound([(stage.workers, stage.timeout) for stage in stages], burst)
    rows = []
    for in_order in (True, False):
        verdicts = simulate(stages, arrivals, durations, in_order=in_order)
        worst = max(v - a for v, a in zip(verdicts, arrivals))
        rows.append({"seed": seed, "stages": len(stages), "burst": burst, "in_order": int(in_order),
                     "delay_bound": round(bound, 6), "worst_delay": round(worst, 6),
                     "exceeded": int(worst > bound + 1e-9)})
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--snapshots", type=int, default=80, help="snapshots per workload")
    add_run_arguments(parser, "results/verifier_delay.csv")
    args = parser.parse_args()

    tasks = [(seed, args) for seed in range(args.first_seed, args.first_seed + args.seeds)]
    rows = run_all(run, tasks, args.jobs, args.out)
    write_rows(args.out, rows)
    for in_order, label in ((1, "with in-order release"), (0, "without in-order release")):
        cell = [r for r in rows if r["in_order"] == in_order]
        print(f"{label:<26}{sum(r['exceeded'] for r in cell):>7} of {len(cell)} workloads above D; "
              f"largest delay {max(r['worst_delay'] / r['delay_bound'] for r in cell):.2f} D")


if __name__ == "__main__":
    main()
