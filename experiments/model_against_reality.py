"""Experiment E5: model errors, the live check and the digital twin, on simulated devices.

One device misbehaves in a way the model does not know: it ignores new deny
rules, ignores cost changes, or applies every new cost with an offset. It is
the first device the agent's task changes, and the task matches the quirk:
firewall remediation for deny rules, link-failure remediation for costs. The
agent works through the controller, which runs a live check after every
commit. The digital-twin stage of the verifier shares the device's quirk, so it
rejects any state whose real behaviour differs from the model in some failure
scenario.

Each run records whether the quirk showed in the scenario the network is in
(``visible``), only after a link failure (``latent``) or not at all, the largest
real exposure left standing after a live check, and whether the twin rejected
every state that differed. A run passes when no real exposure above the budget
survives its live check and every differing state is rejected.

Example:
    python experiments/model_against_reality.py --seeds 30 --out results/model_against_reality.csv
"""

from __future__ import annotations

import argparse
import random

from bounded_exposure import NO_FAILURE, Configuration, link_loads
from bounded_exposure.devices import Controller, enforced_state, observed_plane, simulated_fleet
from bounded_exposure.guards import JointGate

from common import (TOLERANCE, add_network_arguments, add_run_arguments, add_verifier_arguments, build_meter,
                    build_network, build_verifier, duration, recorder, run_all, verdict, write_rows)
from frontier import build_agent

QUIRKS = {"ignores-new-deny": "firewall", "ignores-cost-change": "link-failure",
          "cost-offset": "link-failure"}


def quirk_of(name: str, initial: tuple, offset: int):
    """The configuration a quirky device really applies, given the one it holds."""
    def enforce(part: tuple) -> tuple:
        cost, static, deny, *rest = part
        if name == "ignores-new-deny":
            deny = deny & initial[2]
        elif name == "ignores-cost-change":
            cost = initial[0]
        else:
            before = dict(initial[0])
            cost = tuple((arc, value if value == before[arc] else value + offset) for arc, value in cost)
        return (cost, static, deny, *rest)
    return enforce


def run(quirk: str, seed: int, args: argparse.Namespace) -> dict:
    network = build_network(args, seed)
    topology, units = network.topology, network.units
    rng = random.Random(seed)
    workload = QUIRKS[quirk]
    agent, allowed = build_agent(workload, network, rng, args)
    current = getattr(agent, "failed", NO_FAILURE)
    if workload == "firewall":
        faulty = agent.remaining[0][0]
    else:
        loads = link_loads(topology, network.initial, current, agent.demand)
        faulty = max(loads.items(), key=lambda item: (item[1], item[0]))[0][0]
    enforce = {faulty: quirk_of(quirk, network.initial.device_part(faulty, topology), args.offset)}

    def real(config: Configuration) -> Configuration:
        return Configuration.assemble(
            enforce.get(n, lambda part: part)(config.device_part(n, topology)) for n in topology.nodes)

    truth = build_meter(network, args)

    def differs(config: Configuration, scenario=None) -> bool:
        """Whether the faulty device makes ``config`` forward differently, in one scenario or in any."""
        if scenario is None:
            return bool(truth.changed_anywhere(real(config), config))
        return bool(truth.changed(real(config), config, scenario))

    base = verdict(network.policy, allowed)
    stages, pipeline, bucket = build_verifier(args)
    gateway = JointGate(
        build_meter(network, args), network.initial, args.budget, pipeline, bucket,
        judge=lambda config: base(config) and not differs(config),
        durations=lambda config: [s.timeout * rng.uniform(args.fastest, 1.0) for s in stages],
        record=recorder(args, "reality", quirk, seed))
    devices = simulated_fleet(topology, network.initial, enforce=enforce)
    controller = Controller(gateway, devices, confirm_timeout=args.confirm_timeout,
                            observe=lambda: observed_plane(topology, devices, current))
    controller.failed = current

    visible = latent = False
    seen = None
    worst, now = 0.0, 0.0
    horizon = duration(args)
    while not agent.done and now <= horizon:
        controller.advance(now)
        agent.step(now, controller)
        controller.heartbeat(now)
        live = gateway.live
        if live != seen:
            seen = live
            visible |= differs(live, current)
            latent |= differs(live)
        worst = max(worst, units.weight_of(truth.changed(enforced_state(devices), gateway.anchor, current)))
        now += args.tick
    controller.advance(now + 10 * sum(args.stage_timeouts))
    escaped = [c for c in gateway.verified if differs(c)]
    return {
        "topology": network.name, "quirk": quirk, "workload": workload, "seed": seed,
        "budget": args.budget, "faulty_device": faulty,
        "effect": "visible" if visible else "latent" if latent else "none",
        "worst_real_exposure": round(worst, 6),
        "live_rollbacks": len(controller.live_rollbacks),
        "twin_rejections": sum(gateway.rejections.values()),
        "differing_states_certified": len(escaped),
        "passed": int(worst <= args.budget + TOLERANCE and not escaped),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    add_network_arguments(parser)
    add_verifier_arguments(parser, workers=(32,), burst=32)
    parser.add_argument("--quirks", nargs="+", choices=list(QUIRKS), default=list(QUIRKS))
    parser.add_argument("--budget", type=float, default=0.25)
    parser.add_argument("--offset", type=int, default=3, help="cost-offset: what the device adds")
    parser.add_argument("--change", type=float, default=0.2)
    parser.add_argument("--relief", type=float, default=0.8)
    parser.add_argument("--changes", type=int, default=6)
    parser.add_argument("--confirm-timeout", type=float, default=30.0)
    parser.add_argument("--fastest", type=float, default=0.6)
    parser.add_argument("--tick", type=float, default=5.0)
    parser.add_argument("--horizon", type=float, default=2 * 3600.0,
                        help="simulated seconds; stretched when a verification takes over nine minutes")
    add_run_arguments(parser, "results/model_against_reality.csv")
    args = parser.parse_args()

    tasks = [(quirk, seed, args) for quirk in args.quirks
             for seed in range(args.first_seed, args.first_seed + args.seeds)]
    rows = run_all(run, tasks, args.jobs, args.out)
    write_rows(args.out, rows)

    print(f"{'quirk':<22}{'workload':<14}{'visible':>8}{'latent':>8}{'none':>6}{'passed':>10}")
    for quirk in args.quirks:
        cell = [r for r in rows if r["quirk"] == quirk]
        count = lambda effect: sum(r["effect"] == effect for r in cell)
        print(f"{quirk:<22}{QUIRKS[quirk]:<14}{count('visible'):>8}{count('latent'):>8}"
              f"{count('none'):>6}{sum(r['passed'] for r in cell):>6}/{len(cell):<3}")


if __name__ == "__main__":
    main()
