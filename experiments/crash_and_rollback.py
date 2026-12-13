"""Experiment E6: failures of the gateway itself, on simulated devices.

An honest agent blocks attack slices through a controller that drives one
device per router. Each run injects one failure:

* ``kill``: the controller and every replica fail at a random moment;
* ``confirm-kill``: the controller fails inside a confirmation step, after
  some devices were confirmed and before the rest were;
* ``cut-off``: one device stops answering while the controller lives.

After a kill, every device must end at its configuration in the revert point,
and the move must stay within the bound of Proposition 5. After a cut-off, the
controller must cancel every pending commit before the silent device reverts
alone. For kills inside the confirmation step the script reports how often the
network ends in a mix of two revert points, with and without a surviving
replica, and it reports the window in which devices revert at different times.

Example:
    python experiments/crash_and_rollback.py --seeds 30 --out results/crash_and_rollback.csv
"""

from __future__ import annotations

import argparse
import random

from bounded_exposure import crash_disruption_bound
from bounded_exposure.agents import FirewallRemediation
from bounded_exposure.devices import Controller, network_state, simulated_fleet
from bounded_exposure.guards import JointGate

from common import (TOLERANCE, add_network_arguments, add_run_arguments, add_verifier_arguments, build_meter,
                    build_network, build_verifier, duration, recorder, run_all, verdict, write_rows)
from speed_law import attack_slices

MODES = ("kill", "confirm-kill", "cut-off")


def run(mode: str, replicas: int, seed: int, args: argparse.Namespace) -> dict:
    network = build_network(args, seed)
    rng = random.Random(seed)
    targets = attack_slices(network, rng, args.change)
    stages, pipeline, bucket = build_verifier(args)
    gateway = JointGate(
        build_meter(network, args), network.initial, args.budget, pipeline, bucket,
        judge=verdict(network.policy, [(s, s, d, c) for s, d, c in targets]),
        confirmation_interval=args.confirmation_interval,
        device_levels={n: rng.choice(args.levels) for n in network.topology.nodes},
        durations=lambda config: [s.timeout * rng.uniform(args.fastest, 1.0) for s in stages],
        record=recorder(args, "crash", mode, replicas, seed))
    devices = simulated_fleet(network.topology, network.initial, gateway.device_levels)
    controller = Controller(gateway, devices, confirm_timeout=args.confirm_timeout,
                            replicas=replicas, rpc_time=args.rpc_time)
    agent = FirewallRemediation(network.topology, rng, targets)
    truth = build_meter(network, args)

    strike = rng.uniform(0.0, args.strike_window)
    if mode == "confirm-kill":
        controller.fail_after_confirms = rng.randint(1, 2)
    row = {"topology": network.name, "mode": mode, "replicas": replicas, "seed": seed,
           "budget": args.budget, "struck": 0}
    now, silent = 0.0, None
    horizon = duration(args)
    while now <= horizon and controller.alive:
        if mode != "confirm-kill" and not row["struck"] and now >= strike:
            row["struck"] = 1
            if mode == "kill":
                controller.kill()
                break
            pending = sorted(n for n, d in devices.items() if d.pending)
            silent = devices[rng.choice(pending or sorted(devices))]
            silent.reachable = False
        controller.advance(now)
        if controller.alive and not agent.done and not controller.abandoned:
            agent.step(now, controller)
        # The controller finds the silent device at its next commit, confirmation step or heartbeat.
        if controller.alive and (controller.abandoned or not controller.heartbeat(now)):
            others = [d for d in devices.values() if d is not silent]
            row["cancelled_before_lone_revert"] = int(
                not any(d.pending for d in others) and now < silent.deadline)
            break
        now += args.tick
    row["struck"] = int(row["struck"] or not controller.alive or controller.takeovers > 0)

    before = network_state(devices, now)
    revert_point = gateway.revert_point
    deadlines = [d.deadline for d in devices.values() if d.pending]
    after = network_state(devices, float("inf"))
    row.update({
        "takeovers": controller.takeovers,
        "pending_devices": len(deadlines),
        "mixed_window": round(max(deadlines) - min(deadlines), 3) if deadlines else 0.0,
        "ends_at_revert_point": int(after == revert_point),
        "ends_verified": int(after in gateway.verified),
        "disruption": round(truth.distance(before, after), 6),
    })
    if mode == "kill":
        least = gateway.least_delay if gateway.least_delay < float("inf") else sum(args.stage_timeouts)
        bound = crash_disruption_bound(args.budget, args.confirmation_interval, least)
        row["bound"] = round(bound, 6)
        row["passed"] = int(row["ends_at_revert_point"] and row["disruption"] <= bound + TOLERANCE)
    elif mode == "cut-off":
        row["passed"] = int(row["ends_at_revert_point"] and row.get("cancelled_before_lone_revert", 1))
    else:
        row["mixed_state"] = int(not row["ends_verified"])
    return row


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    add_network_arguments(parser)
    add_verifier_arguments(parser, workers=(32,), burst=32)
    parser.add_argument("--modes", nargs="+", choices=MODES, default=list(MODES))
    parser.add_argument("--budget", type=float, default=0.1)
    parser.add_argument("--change", type=float, default=0.3, help="total weight of the attack slices")
    parser.add_argument("--levels", type=int, nargs="+", choices=(1, 2), default=[1, 2],
                        help="contract levels the devices are drawn from")
    parser.add_argument("--confirm-timeout", type=float, default=30.0,
                        help="revert timer of a pending commit, in seconds")
    parser.add_argument("--rpc-time", type=float, default=0.1,
                        help="time of one device operation, in seconds")
    parser.add_argument("--confirmation-interval", type=float, default=1800.0)
    parser.add_argument("--strike-window", type=float, default=1500.0,
                        help="the failure strikes at a random time before this many seconds")
    parser.add_argument("--fastest", type=float, default=0.6)
    parser.add_argument("--tick", type=float, default=5.0, help="heartbeat and agent period, in seconds")
    parser.add_argument("--horizon", type=float, default=4 * 3600.0,
                        help="simulated seconds; stretched when a verification takes over nine minutes")
    add_run_arguments(parser, "results/crash_and_rollback.csv")
    args = parser.parse_args()

    tasks = [(mode, replicas, seed, args) for mode in args.modes
             for replicas in ((0, 1) if mode == "confirm-kill" else (0,))
             for seed in range(args.first_seed, args.first_seed + args.seeds)]
    rows = run_all(run, tasks, args.jobs, args.out)
    write_rows(args.out, rows)

    for mode in args.modes:
        for replicas in ((0, 1) if mode == "confirm-kill" else (0,)):
            cell = [r for r in rows if r["mode"] == mode and r["replicas"] == replicas and r["struck"]]
            if mode == "confirm-kill":
                print(f"{mode:<13} replicas {replicas}: {sum(r['mixed_state'] for r in cell)} of "
                      f"{len(cell)} runs end in a mix of two revert points")
            else:
                print(f"{mode:<13} {sum(r['passed'] for r in cell)} of {len(cell)} runs passed; "
                      f"largest disruption {max((r['disruption'] for r in cell), default=0):.4f}")


if __name__ == "__main__":
    main()
