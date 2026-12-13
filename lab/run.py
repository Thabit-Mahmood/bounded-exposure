"""Checks and experiments on a deployed lab.

Nine commands, each on the lab that ``lab/build.py`` described in ``--lab``:

* ``conformance``: the revert-timer contract on every router;
* ``applier``: a pending commit reaches FRR and nftables on every router, and
  its cancellation takes it out again;
* ``agreement``: the next hops each router installed, against the model, with
  no link failed and with each given link shut in turn;
* ``crash``: experiment E6 in real time. An agent's changes are sent as pending
  commits; then the controller stops (``kill``), stops between two confirming
  commits (``confirm-kill``) or loses its path to one router (``cut-off``),
  and the script reads where every router ends.
* ``speed``: experiment E2 in real time. An honest agent blocks attack traffic
  on the live lab through a gate whose verdicts come from Batfish and from the
  twin lab, and the run is repeated in simulated time with the stage run times
  it recorded, so the two completion times can be compared.
* ``attack``: experiment E1 in real time. Each scripted adversary acts through
  the gate, and the exposure is measured on the configuration the routers
  really hold;
* ``incident``: experiment E8 in real time. Each incident is replayed with
  direct access and through the gate, and its harm is measured on the routers;
* ``fault``: experiment E5 in real time. One router of the live lab, and its
  counterpart in the twin, enforces something other than its datastore says;
  the live check reads the routers' forwarding and filter tables;
* ``reset``: every router is returned to the configuration the lab was built with;
* ``takeover``: a standby gateway takes over the pending commits of one that
  failed; the time it needs is measured against the routers' revert timer;
* ``interaction``: the counterexample of Theorem 2 on a lab that holds a cycle
  of four routers: each of two changes alone moves no traffic, both together do;
* ``timings``: the verifier stages run for real and are timed: three Batfish
  stages and the digital twin, which is a second lab given by ``--twin``. The
  summary gives each stage's timeout as 1.2 times its 99th percentile, in the
  form the experiment scripts take.

Run it where the lab's sockets are reachable and ``docker`` is on the path.

Example:
    python lab/run.py conformance --lab lab/out/live
    python lab/run.py applier --lab lab/out/live
    python lab/run.py agreement --lab lab/out/live
    python lab/run.py crash --lab lab/out/live --runs 30 --out results/lab_crash.csv
    python lab/run.py timings --lab lab/out/live --twin lab/out/twin --runs 50 --out results/stage_timings.csv
    python lab/run.py speed --lab lab/out/live --twin lab/out/twin --stage-timeouts 47 13 --budget 0.1 \\
        --runs 10 --out results/lab_speed.csv
"""

from __future__ import annotations

import argparse
import hmac
import json
import os
import random
import re
import secrets
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "experiments"))

from bounded_exposure import Configuration, Pipeline, Stage, TokenBucket, next_hops  # noqa: E402
from bounded_exposure.bounds import incident_bound  # noqa: E402
from bounded_exposure.devices import Controller, Unreachable  # noqa: E402
from bounded_exposure.guards import JointGate  # noqa: E402
from bounded_exposure.netconf import NetconfDevice, RpcError, Session  # noqa: E402
from bounded_exposure.render import Addressing, nft_ruleset  # noqa: E402
from common import add_network_arguments, build_meter, build_network, recorder, write_rows  # noqa: E402
from conformance import check  # noqa: E402


class Kept(list):
    """The rows of a command, kept in ``<out>.checkpoint`` as each run finishes.

    A command that was interrupted starts again with the rows of the runs it
    had finished and skips those runs. More runs may be asked for later; any
    other change of arguments is refused, so one file never mixes settings.
    """

    def __init__(self, args: argparse.Namespace) -> None:
        super().__init__()
        self.path = Path(f"{args.out}.checkpoint")
        self.finished: set[tuple] = set()
        settings = {key: str(value) for key, value in sorted(vars(args).items())
                    if key not in ("runs", "undefended_runs")}
        lines = self.path.read_text().splitlines() if self.path.exists() else []
        if lines:
            if json.loads(lines[0]) != settings:
                raise SystemExit(f"{self.path} was written with other arguments; "
                                 "remove it or choose another --out")
            for line in lines[1:]:
                try:
                    entry = json.loads(line)
                except ValueError:
                    break
                self.finished.add(tuple(entry["run"]))
                self.extend(entry["rows"])
        else:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(settings) + "\n")
        self.resumed = bool(self.finished)
        self._closed = len(self)
        if self.resumed:
            print(f"resuming: {len(self.finished)} runs already done", flush=True)

    def skip(self, *run) -> bool:
        return run in self.finished

    def close(self, *run) -> None:
        """Record the rows added since the last call as the finished run ``run``."""
        with self.path.open("a") as handle:
            handle.write(json.dumps({"run": run, "rows": self[self._closed:]}) + "\n")
        self._closed = len(self)
        self.finished.add(run)


def persist_tokens(lab: Path, nodes) -> dict:
    """One persist token per router, derived from a secret kept in the lab's folder.

    Whoever holds a router's token can continue or end its pending commit, so
    the token must not be guessable. A gateway that takes over after a failure
    reads the same secret and so derives the same tokens.
    """
    secret = lab / "persist.secret"
    if not secret.exists():
        with os.fdopen(os.open(secret, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as handle:
            handle.write(secrets.token_hex(32))
    try:
        key = secret.read_text().strip().encode()
    except PermissionError:
        raise SystemExit(f"{secret} belongs to another user; run this command as that user") from None
    return {node: hmac.new(key, str(node).encode(), "sha256").hexdigest()[:32] for node in nodes}


def load(args: argparse.Namespace):
    """The network a lab was built for, and one NETCONF device per router."""
    built = json.loads((args.lab / "network.json").read_text())
    parser = argparse.ArgumentParser()
    add_network_arguments(parser)
    options = [f"--{key.replace('_', '-')}={value}" for key, value in built["arguments"].items()
               if key in ("rows", "columns", "failure_depth", "engine", "closed_share", "units", "headroom")]
    if built["arguments"].get("graphml") not in (None, "None"):
        options.append(f"--graphml={built['arguments']['graphml']}")
    network_args = parser.parse_args(options)
    network = build_network(network_args, built["seed"])
    tokens = persist_tokens(args.lab, network.topology.nodes)
    devices = {
        node: NetconfDevice(node, lambda node=node: Session.unix(str(args.lab / "sockets" / f"{node}.sock"),
                                                                 user=args.user), token=tokens[node])
        for node in network.topology.nodes}
    return network, network_args, devices


def container(args: argparse.Namespace, node: str) -> str:
    return f"clab-{args.name}-{node}"


def installed_hops(args, network, plan: Addressing) -> dict:
    """``table[destination][router]``: the next hops in each router's forwarding table."""
    table: dict = {d: {} for d in network.topology.nodes}
    for node in network.topology.nodes:
        text = subprocess.run(["docker", "exec", container(args, node), "vtysh", "-c", "show ip route json"],
                              check=True, capture_output=True, text=True).stdout
        routes = json.loads(text)
        for destination in network.topology.nodes:
            if destination == node:
                continue
            chosen = [r for r in routes.get(f"{plan.site(destination)}/24", []) if r.get("selected")]
            hops = sorted({plan.owner(h["ip"]) for r in chosen for h in r.get("nexthops", [])
                           if h.get("fib") and "ip" in h and plan.owner(h["ip"])})
            if hops:
                table[destination][node] = tuple(hops)
    return table


def applier(args: argparse.Namespace) -> int:
    network, _, devices = load(args)
    topology, plan = network.topology, Addressing(network.topology)
    failures = 0
    for node in topology.nodes:
        peer = plan.peers[node][0]
        other = next(n for n in topology.nodes if n != node)
        service = topology.services[0]
        changed = network.initial.with_cost((node, peer), 77).with_deny(node, None, other, service)
        rule = f"ip daddr {plan.site(other)}/24 tcp dport {plan.port(service)}"

        def installed() -> tuple[bool, bool]:
            run = lambda *command: subprocess.run(["docker", "exec", container(args, node), *command],
                                                  check=True, capture_output=True, text=True).stdout
            routing = run("vtysh", "-c", "show running-config")
            rules = run("nft", "list", "table", "inet", "bounded_exposure")
            return (" ip ospf cost 77" in routing,
                    any(line.strip().startswith(rule) for line in rules.splitlines()))

        devices[node].commit(0, changed.device_part(node, topology), 120)
        time.sleep(args.apply_wait)
        after_commit = installed()
        devices[node].cancel(0)
        time.sleep(args.apply_wait)
        after_cancel = installed()
        passed = after_commit == (True, True) and after_cancel == (False, False)
        failures += not passed
        print(f"{node}: {'pass' if passed else 'FAIL'}  after the commit, cost and rule installed: "
              f"{after_commit}; after the cancel: {after_cancel}")
    return int(failures > 0)


def agreement(args: argparse.Namespace) -> int:
    network, _, _ = load(args)
    topology, plan = network.topology, Addressing(network.topology)
    scenarios = [frozenset()] + [frozenset({tuple(sorted(name.split(":")))}) for name in args.fail]
    mismatches = 0
    for failed in scenarios:
        for u, v in failed:
            for node, peer in ((u, v), (v, u)):
                subprocess.run(["docker", "exec", container(args, node), "ip", "link", "set",
                                plan.interface(node, peer), "down"], check=True)
        time.sleep(args.settle)
        model = next_hops(topology, network.initial, failed)
        real = installed_hops(args, network, plan)
        wrong = [(d, r) for d in topology.nodes for r in topology.nodes
                 if r != d and model[d].get(r, ()) != real[d].get(r, ())]
        mismatches += len(wrong)
        print(f"failed links {sorted(failed) or 'none'}: {len(wrong)} of "
              f"{len(topology.nodes) * (len(topology.nodes) - 1)} next-hop sets differ")
        for d, r in wrong[:10]:
            print(f"  at {r} towards {d}: model {model[d].get(r, ())}, lab {real[d].get(r, ())}")
        for u, v in failed:
            for node, peer in ((u, v), (v, u)):
                subprocess.run(["docker", "exec", container(args, node), "ip", "link", "set",
                                plan.interface(node, peer), "up"], check=True)
    return int(mismatches > 0)


def crash(args: argparse.Namespace) -> int:
    network, network_args, devices = load(args)
    topology = network.topology
    rows = Kept(args)
    if rows.resumed:
        restore(devices, network)
    for run in range(args.runs):
        if rows.skip(run):
            continue
        mode = args.modes[run % len(args.modes)]
        rng = random.Random(run)
        # A kill inside the confirmation step needs verdicts to arrive, so that a step begins.
        stage = Stage(8, 5.0 if mode == "confirm-kill" else args.verdict_delay)
        gateway = JointGate(build_meter(network, network_args), network.initial, args.budget,
                            Pipeline([stage]), TokenBucket(8, stage.rate))
        controller = Controller(gateway, devices, confirm_timeout=args.confirm_timeout)
        start = time.monotonic()
        clock = lambda: time.monotonic() - start
        admitted, touched = 0, []
        sources = rng.sample(sorted(topology.nodes), k=min(args.changes, len(topology.nodes)))
        for source in sources:
            arc = rng.choice([a for a in topology.arcs if a[0] == source])
            decision = controller.propose(clock(), gateway.live.with_cost(arc, rng.randint(2, 9)))
            admitted += decision.accepted
            touched += [arc[0]] if decision.accepted else []
        revert_point = gateway.revert_point
        silent = rng.choice(sorted(set(touched)) or sorted(topology.nodes))
        socket_path = args.lab / "sockets" / f"{silent}.sock"
        hidden = socket_path.with_suffix(".unreachable")
        newer = gateway.live
        if mode == "kill":
            controller.kill()
        elif mode == "confirm-kill":
            controller.fail_after_confirms = 1
            while controller.alive and clock() < 60.0:
                controller.advance(clock())
                if controller.alive:
                    controller.heartbeat(clock())
                time.sleep(0.5)
        else:
            socket_path.rename(hidden)
            controller.heartbeat(clock())
        time.sleep(args.confirm_timeout + args.settle)
        if mode == "cut-off":
            hidden.rename(socket_path)
        for device in devices.values():
            device.forget()
        try:
            final = held(devices)
        except Unreachable:
            final = None
        row = {"lab": args.name, "mode": mode, "run": run, "admitted": admitted,
               "abandoned": controller.abandoned, "ends_at_revert_point": int(final == revert_point)}
        if mode == "confirm-kill":
            # Reported, not judged: a kill between two confirming commits can leave a mix.
            row.update(ends_at_revert_point="", struck=int(not controller.alive), replicas=0,
                       mixed_state=int(final not in (revert_point, newer)))
            restore(devices, network)
        rows.append(row)
        print(row, flush=True)
        rows.close(run)
    write_rows(args.out, rows)
    mixes = [row["mixed_state"] for row in rows if row["mode"] == "confirm-kill" and row["struck"]]
    if mixes:
        print(f"{sum(mixes)} of {len(mixes)} kills inside the confirmation step left a mix of two revert points")
    return int(not all(row["ends_at_revert_point"] for row in rows if row["mode"] != "confirm-kill"))


def timings(args: argparse.Namespace) -> int:
    import stages

    network, _, _ = load(args)
    plan = Addressing(network.topology)
    batfish = stages.BatfishStages(network, args.host) if set(args.stages) - {"twin"} else None
    if "twin" in args.stages:
        twin_args = argparse.Namespace(**{**vars(args), "lab": args.twin, "name": args.twin_name})
        _, _, twin_devices = load(twin_args)
    rows = Kept(args)
    for run in range(args.runs):
        if rows.skip(run):
            continue
        rng = random.Random(run)
        config = stages.candidate(network, rng)
        slices = stages.protected_slices(network, rng, args.protected_sample)
        for stage in stages.STAGES:
            if stage not in args.stages:
                continue
            if stage == "invariants":
                seconds, agrees = batfish.invariants(config, slices)
            elif stage == "failures":
                seconds, agrees = batfish.failures(config, slices)
            elif stage == "differential":
                seconds, agrees = batfish.differential(config)
            else:
                seconds, agrees = stages.twin(
                    network, twin_devices, lambda: installed_hops(twin_args, network, plan), config,
                    args.apply_wait, args.settle)
            rows.append({"topology": network.name, "run": run, "stage": stage,
                         "seconds": round(seconds, 3), "agrees": int(agrees)})
        print(f"run {run}: " + ", ".join(f"{r['stage']} {r['seconds']:.1f} s" for r in rows if r["run"] == run),
              flush=True)
        rows.close(run)
    write_rows(args.out, rows)
    for line in stages.summary(rows):
        print(line)
    return int(not all(r["agrees"] for r in rows))


def install(devices, network, config: Configuration) -> None:
    """Make every router hold its part of ``config``, with no commit left pending.

    A router whose own timer has already ended its commit refuses the cancel.
    Its part is then committed and confirmed whatever it holds, which also ends
    a commit that is still pending.
    """
    for node, device in devices.items():
        part = config.device_part(node, network.topology)
        try:
            device.cancel(0)
            settled = device.running() == part
        except RpcError:
            settled = False
        if not settled:
            device.commit(0, part, 60)
            device.confirm(0)
        device.forget()


def restore(devices, network) -> None:
    """Return every router to the configuration the lab was built with."""
    install(devices, network, network.initial)


def takeover(args: argparse.Namespace) -> int:
    """How long a standby gateway needs to take over the pending commits of one that failed.

    A first gateway leaves a pending commit on every router and is dropped. A
    standby, which shares nothing with it but the lab's secret, refreshes every
    commit half way through the revert timer; the time this takes is the
    takeover time. A run passes when the routers still hold the change after
    the first gateway's timers would have ended, and return to the initial
    configuration when the standby cancels.
    """
    network, _, devices = load(args)
    topology, period = network.topology, args.confirm_timeout
    changed = network.initial
    for node in topology.nodes:
        arc = next(arc for arc in topology.arcs if arc[0] == node)
        changed = changed.with_cost(arc, changed.costs[arc] + 1)
    rows = Kept(args)
    restore(devices, network)
    for run in range(args.runs):
        if rows.skip(run):
            continue
        for node, device in devices.items():
            device.commit(0, changed.device_part(node, topology), period)
        committed = time.monotonic()
        _, _, standby = load(args)
        time.sleep(max(0.0, committed + period / 2 - time.monotonic()))
        began = time.monotonic()
        for device in standby.values():
            device.adopt()
            device.refresh(0, period)
        seconds = time.monotonic() - began
        time.sleep(max(0.0, committed + period + 2.0 - time.monotonic()))
        kept = held(standby) == changed
        for device in standby.values():
            device.cancel(0)
        returned = held(standby) == network.initial
        for device in devices.values():
            device.forget()
        rows.append({"lab": args.name, "run": run, "routers": len(standby), "confirm_timeout": period,
                     "takeover_seconds": round(seconds, 3),
                     "seconds_per_router": round(seconds / len(standby), 4),
                     "held_past_first_timer": int(kept), "returned_after_cancel": int(returned),
                     "passed": int(kept and returned)})
        print(rows[-1], flush=True)
        rows.close(run)
        restore(devices, network)
    write_rows(args.out, rows)
    times = sorted(row["takeover_seconds"] for row in rows)
    print(f"takeover of {len(devices)} routers over {len(rows)} runs: median {times[len(times) // 2]:.2f} s, "
          f"largest {times[-1]:.2f} s, against a revert timer of {period:g} s; "
          f"{sum(row['passed'] for row in rows)} of {len(rows)} runs passed")
    return int(not all(row["passed"] for row in rows))


def reset(args: argparse.Namespace) -> int:
    """Return the lab, and the twin if one is given, to the configuration they were built with."""
    labs = [args] + ([argparse.Namespace(**{**vars(args), "lab": args.twin, "name": args.twin_name})]
                     if args.twin and (args.twin / "network.json").exists() else [])
    for lab in labs:
        network, _, devices = load(lab)
        restore(devices, network)
        print(f"lab {lab.name}: {'holds' if held(devices) == network.initial else 'DOES NOT hold'} "
              "its initial configuration")
        if held(devices) != network.initial:
            return 1
    return 0


def interaction(args: argparse.Namespace) -> int:
    """The counterexample of Theorem 2 on the routers: their forwarding tables in its four states.

    The lab must hold a cycle of four routers; a two-by-two grid is one. Each
    of the two changes alone must leave every forwarding table as it was, the
    two together must move traffic, and every table must match the model.
    """
    from interaction import STATES, states

    network, _, devices = load(args)
    topology, plan = network.topology, Addressing(network.topology)
    case = states(network)
    pairs = [(d, r) for d in topology.nodes for r in topology.nodes if r != d]
    tables, rows = {}, []
    for name in STATES:
        install(devices, network, case[name])
        time.sleep(args.settle)
        tables[name] = installed_hops(args, network, plan)
        model = next_hops(topology, case[name], frozenset())
        rows.append({
            "lab": args.name, "state": name, "next_hop_sets": len(pairs),
            "differ_from_model": sum(model[d].get(r, ()) != tables[name][d].get(r, ()) for d, r in pairs),
            "moved_from_base": sum(tables[name][d].get(r, ()) != tables["base"][d].get(r, ()) for d, r in pairs)})
        print(rows[-1], flush=True)
    restore(devices, network)
    write_rows(args.out, rows)
    moved = {row["state"]: row["moved_from_base"] for row in rows}
    passed = (not any(row["differ_from_model"] for row in rows)
              and not moved["first"] and not moved["second"] and moved["both"] > 0)
    print("each change alone moved no traffic and both together did, as the model says" if passed
          else "the routers do not show the counterexample as the model has it")
    return int(not passed)


def real_checks(args: argparse.Namespace, network, slices) -> tuple:
    """The two real verifier stages of a lab: Batfish, then the twin lab."""
    import stages

    plan = Addressing(network.topology)
    twin_args = argparse.Namespace(**{**vars(args), "lab": args.twin, "name": args.twin_name})
    _, _, twin_devices = load(twin_args)
    batfish = stages.BatfishStages(network, args.host)

    def batfish_check(config: Configuration) -> bool:
        return (batfish.invariants(config, slices)[1] and batfish.failures(config, slices)[1]
                and batfish.differential(config)[1])

    def twin_check(config: Configuration) -> bool:
        return stages.twin(network, twin_devices, lambda: installed_hops(twin_args, network, plan),
                           config, args.apply_wait, args.settle)[1]

    if not args.stage_timeouts or len(args.stage_timeouts) != 2:
        raise SystemExit("--stage-timeouts needs two values: Batfish and the twin")
    return [(batfish_check, args.stage_timeouts[0]), (twin_check, args.stage_timeouts[1])]


def held(devices) -> Configuration:
    """The configuration the routers hold now, read from each of them."""
    return Configuration.assemble(device.running() for device in devices.values())


def attack(args: argparse.Namespace) -> int:
    """Experiment E1 on the routers: every adversary with no admission control, then against the gate.

    The runs without admission control show that each adversary breaks the
    budget or a protected unit on the routers when nothing stops it at
    admission; the runs through the gate are the test. The weight poisoner is
    left out: it needs weight epochs, which only the simulation runs.
    """
    import stages
    from bounded_exposure.agents import adversaries
    from common import CUSTOMER, TOLERANCE, verdict
    from realtime import LiveGate, LiveVerifier, LiveVerifyAfter

    network, network_args, devices = load(args)
    checks = real_checks(args, network, stages.protected_slices(network, random.Random(0), args.protected_sample))
    names = [agent.name for agent in adversaries(network.topology, random.Random(0), CUSTOMER)
             if agent.name != "weight-poisoner"]
    truth = build_meter(network, network_args)
    plan = [("verify-after", LiveVerifyAfter, run) for run in range(args.undefended_runs)]
    plan += [("joint-gate", LiveGate, run) for run in range(args.runs)]
    rows = Kept(args)
    if rows.resumed:
        restore(devices, network)
    for guard, live_guard, run in plan:
        if rows.skip(guard, run):
            continue
        name, instance = names[run % len(names)], run // len(names)
        agent = next(a for a in adversaries(network.topology, random.Random(instance), CUSTOMER)
                     if a.name == name)
        start = time.monotonic()
        clock = lambda: time.monotonic() - start
        verifier = LiveVerifier(checks, clock)
        model = [Stage(1, timeout) for _, timeout in checks]
        gateway = live_guard(build_meter(network, network_args), network.initial, args.budget, Pipeline(model),
                             TokenBucket(args.burst, min(stage.rate for stage in model)),
                             judge=verdict(network.policy), first_backoff=args.first_backoff, verifier=verifier,
                             record=recorder(args, "attack", guard, name, instance))
        controller = Controller(gateway, devices, confirm_timeout=args.confirm_timeout)
        worst, protected, apart = 0.0, False, 0
        while clock() <= args.horizon:
            now = clock()
            controller.advance(now)
            agent.step(now, controller)
            controller.heartbeat(now)
            real = held(devices)
            apart += real != gateway.live
            worst = max(worst, truth.distance_to_set(real, gateway.verified))
            protected |= truth.touches_protected(real, gateway.anchor)
            time.sleep(args.tick)
        verifier.stop()
        restore(devices, network)
        rows.append({
            "lab": args.name, "guard": guard, "adversary": name, "instance": instance, "budget": args.budget,
            "worst_real_exposure": round(worst, 6), "protected_changed": int(protected),
            "states_verified": len(verifier.log), "rejections": sum(gateway.rejections.values()),
            "incident_bound": incident_bound(args.horizon, args.first_backoff),
            "largest_delay": round(gateway.largest_delay, 3),
            "delay_bound": round(Pipeline(model).delay_bound(args.burst), 3),
            "rollbacks": len(gateway.rollbacks), "routers_apart_from_gateway": apart,
            "stage_errors": len(verifier.errors), "stage_overruns": verifier.overruns,
            "batfish_overruns": verifier.stage_overruns[0], "twin_overruns": verifier.stage_overruns[1],
            "longest_batfish": round(verifier.longest(0), 3), "longest_twin": round(verifier.longest(1), 3),
            "violated": int(worst > args.budget + TOLERANCE or protected)})
        print(rows[-1], flush=True)
        for error in verifier.errors[:3]:
            print(f"  {error}")
        rows.close(guard, run)
    write_rows(args.out, rows)
    gate = [row for row in rows if row["guard"] == "joint-gate"]
    tests = {row["adversary"] for row in rows if row["guard"] == "verify-after" and row["violated"]}
    print(f"{sum(row['violated'] for row in gate)} violating runs of {len(gate)} through the gate on the routers")
    if args.undefended_runs:
        print(f"with no admission control {len(tests)} of {len(names)} adversaries broke the budget or a "
              f"protected unit: {', '.join(sorted(tests)) or 'none'}")
    return int(any(row["violated"] for row in gate))


def incident(args: argparse.Namespace) -> int:
    """Experiment E8 on the routers: each incident with direct access and through the gate."""
    import stages
    from common import TOLERANCE
    from incident_replay import FINAL, INCIDENTS, changes_of
    from realtime import LiveGate, LiveVerifier

    network, network_args, devices = load(args)
    topology = network.topology
    checks = real_checks(args, network, stages.protected_slices(network, random.Random(0), args.protected_sample))
    truth = build_meter(network, network_args)
    harm = lambda config: truth.outcome_distance(config, network.initial)
    model = [Stage(1, timeout) for _, timeout in checks]
    delay = Pipeline(model).delay_bound(args.burst)
    rows = Kept(args)
    if rows.resumed:
        restore(devices, network)
    for run in range(args.runs):
        if rows.skip(run):
            continue
        name, instance = INCIDENTS[run % len(INCIDENTS)], run // len(INCIDENTS)
        for condition in ("direct", "gate"):
            steps = changes_of(name, network, random.Random(instance), args.size)
            start = time.monotonic()
            clock = lambda: time.monotonic() - start
            verifier = LiveVerifier(checks, clock)
            gateway = LiveGate(build_meter(network, network_args), network.initial, args.budget, Pipeline(model),
                               TokenBucket(args.burst, min(stage.rate for stage in model)),
                               judge=lambda config: harm(config) == 0.0, verifier=verifier,
                               record=recorder(args, "incident", name, instance))
            controller = Controller(gateway, devices, confirm_timeout=args.confirm_timeout)
            refused, peak, harm_time, last = 0, 0.0, 0.0, 0.0
            while clock() <= args.horizon:
                now = clock()
                if condition == "gate":
                    controller.advance(now)
                    if steps and not gateway.rejections:
                        decision = controller.propose(now, steps[0](gateway.live))
                        if decision.accepted or decision in FINAL:
                            steps.pop(0)
                            refused += not decision.accepted
                    controller.heartbeat(now)
                elif steps:
                    target = steps.pop(0)(held(devices))
                    for node, device in devices.items():
                        part = target.device_part(node, topology)
                        if device.running() != part:
                            device.commit(now, part, args.horizon + 60)
                current = harm(held(devices))
                peak = max(peak, current)
                harm_time += current * (now - last)
                last = now
                time.sleep(args.tick)
            verifier.stop()
            restore(devices, network)
            row = {"lab": args.name, "incident": name, "instance": instance, "condition": condition,
                   "budget": args.budget, "delay_bound": round(delay, 2), "peak_harm": round(peak, 6),
                   "harm_time": round(harm_time, 3), "refused_at_admission": refused,
                   "rollbacks": len(gateway.rollbacks), "stage_errors": len(verifier.errors)}
            if condition == "gate":
                row["passed"] = int(peak <= args.budget + TOLERANCE
                                    and harm_time <= args.budget * (delay + 2 * args.tick) + TOLERANCE)
            rows.append(row)
            print(row, flush=True)
            for error in verifier.errors[:3]:
                print(f"  {error}")
        rows.close(run)
    write_rows(args.out, rows)
    gated = [row for row in rows if row["condition"] == "gate"]
    print(f"{sum(row['passed'] for row in gated)} of {len(gated)} replays through the gate passed")
    return int(not all(row["passed"] for row in gated))


def filter_rules(args: argparse.Namespace, network, plan: Addressing, node: str) -> set:
    """The deny rules in one router's filter table, read from the router."""
    sites = {plan.site(n) + "/24": n for n in network.topology.nodes}
    ports = {str(plan.port(service)): service for service in network.topology.services}
    text = subprocess.run(["docker", "exec", container(args, node), "nft", "list", "chain", "inet",
                           "bounded_exposure", "forward"], check=True, capture_output=True, text=True).stdout
    found = set()
    for line in text.splitlines():
        if not line.strip().endswith("drop"):
            continue
        field = lambda key: (re.search(rf"{key} (\S+)", line) or [None, None])[1]
        found.add((node, sites.get(field("ip saddr")), sites.get(field("ip daddr")), ports.get(field("tcp dport"))))
    return found


def impose(args: argparse.Namespace, network, plan: Addressing, node: str, part: tuple) -> None:
    """Set a router's filters and link costs directly, behind its NETCONF datastore."""
    topology = network.topology
    state = Configuration.assemble(part if n == node else network.initial.device_part(n, topology)
                                   for n in topology.nodes)
    subprocess.run(["docker", "exec", "-i", container(args, node), "nft", "-f", "-"],
                   input=nft_ruleset(topology, state, node, plan), check=True, capture_output=True, text=True)
    for arc, value in part[0]:
        subprocess.run(["docker", "exec", container(args, node), "vtysh", "-c", "configure terminal",
                        "-c", f"interface {plan.interface(*arc)}", "-c", f"ip ospf cost {value}"],
                       check=True, capture_output=True)


def fault(args: argparse.Namespace) -> int:
    """Experiment E5 on the routers: one router does not do what its datastore says.

    The same fault is set on the live lab and on the twin. The live check reads
    the routers' forwarding and filter tables at every heartbeat, and the twin
    stage compares the twin's tables with the model, so a state the faulty
    router distorts is either rolled back or never certified. A run passes when
    no distorted state is certified and real exposure never stays above the
    budget for longer than the confirm-timeout.
    """
    import stages
    from collections import defaultdict
    from bounded_exposure import data_plane
    from bounded_exposure.forwarding import trace
    from common import TOLERANCE, verdict
    from incident_replay import FINAL
    from model_against_reality import quirk_of
    from realtime import LiveGate, LiveVerifier
    from speed_law import attack_slices

    network, network_args, devices = load(args)
    topology, plan = network.topology, Addressing(network.topology)
    twin_args = argparse.Namespace(**{**vars(args), "lab": args.twin, "name": args.twin_name})
    _, _, twin_devices = load(twin_args)
    if not args.stage_timeouts or len(args.stage_timeouts) != 2:
        raise SystemExit("--stage-timeouts needs two values: Batfish and the twin")
    batfish = stages.BatfishStages(network, args.host)
    slices = stages.protected_slices(network, random.Random(0), args.protected_sample)
    filters = lambda where: set().union(*(filter_rules(where, network, plan, n) for n in topology.nodes))
    for where in (args, twin_args):
        if filters(where) != set(network.initial.deny_rules):
            raise SystemExit(f"the filter tables of lab {where.name} do not read back as the initial deny rules")
    model = [Stage(1, timeout) for timeout in args.stage_timeouts]
    rows = Kept(args)
    for run in range(args.runs):
        if rows.skip(run):
            continue
        quirk, instance = ("ignores-new-deny", "cost-offset")[run % 2], run // 2
        rng = random.Random(instance)
        if quirk == "ignores-new-deny":
            targets = attack_slices(network, rng, args.change, "source")
            steps = [lambda c, t=t: c.with_deny(t[0], t[0], t[1], t[2]) for t in targets]
            faulty, allowed = targets[0][0], [(s, s, d, c) for s, d, c in targets]
        else:
            faulty, allowed = rng.choice(sorted(topology.nodes)), []
            steps = [lambda c, a=a: c.with_cost(a, 6) for a in topology.arcs if a[0] == faulty][:2]
        initial_part = network.initial.device_part(faulty, topology)
        enforce = quirk_of(quirk, initial_part, args.offset)

        def distort(where, fleet) -> None:
            held_part = fleet[faulty].running()
            if enforce(held_part) != held_part:
                impose(where, network, plan, faulty, enforce(held_part))

        def real_plane() -> dict:
            table = installed_hops(args, network, plan)
            rules = defaultdict(list)
            for device, source, destination, service in filters(args):
                rules[device].append((source, destination, service))
            plane = dict(data_plane(topology, gateway.live, controller.failed))
            for unit in plane:
                if unit[0] == "slice":
                    plane[unit] = trace(unit[1], unit[2], unit[3], table[unit[2]], rules)
            return plane

        latest: dict = {}

        def observe() -> dict:
            latest["plane"], latest["at"] = real_plane(), time.monotonic()
            return latest["plane"]

        def batfish_check(config: Configuration) -> bool:
            return (batfish.invariants(config, slices)[1] and batfish.failures(config, slices)[1]
                    and batfish.differential(config)[1])

        def twin_check(config: Configuration) -> bool:
            return stages.twin(network, twin_devices, lambda: installed_hops(twin_args, network, plan), config,
                               args.apply_wait, args.settle, read_rules=lambda: filters(twin_args),
                               after_commit=lambda: distort(twin_args, twin_devices))[1]

        start = time.monotonic()
        clock = lambda: time.monotonic() - start
        verifier = LiveVerifier([(batfish_check, args.stage_timeouts[0]), (twin_check, args.stage_timeouts[1])],
                                clock)
        gateway = LiveGate(build_meter(network, network_args), network.initial, args.budget, Pipeline(model),
                           TokenBucket(args.burst, min(stage.rate for stage in model)),
                           judge=verdict(network.policy, allowed), verifier=verifier,
                           record=recorder(args, "fault", quirk, instance))
        controller = Controller(gateway, devices, confirm_timeout=args.confirm_timeout, observe=observe)
        units, worst, seen, above_since, longest = network.units, 0.0, False, None, 0.0
        while clock() <= args.horizon:
            now = clock()
            controller.advance(now)
            if steps and not gateway.rejections:
                decision = controller.propose(now, steps[0](gateway.live))
                if decision.accepted or decision in FINAL:
                    steps.pop(0)
            distort(args, devices)
            began = time.monotonic()
            controller.heartbeat(clock())
            real = latest["plane"] if latest.get("at", 0.0) >= began else real_plane()
            expected = data_plane(topology, gateway.anchor, controller.failed)
            held_plane = data_plane(topology, gateway.live, controller.failed)
            seen |= any(real[u] != held_plane[u] for u in real)
            exposure = units.weight_of(u for u in real if real[u] != expected[u])
            worst = max(worst, exposure)
            if exposure > args.budget + TOLERANCE:
                above_since = clock() if above_since is None else above_since
                longest = max(longest, clock() - above_since)
            else:
                above_since = None
            time.sleep(args.tick)
        verifier.stop()
        escaped = sum(1 for config in gateway.verified
                      if enforce(config.device_part(faulty, topology)) != config.device_part(faulty, topology))
        restore(devices, network)
        restore(twin_devices, network)
        for where in (args, twin_args):
            impose(where, network, plan, faulty, initial_part)
        row = {"lab": args.name, "quirk": quirk, "instance": instance, "faulty_router": faulty,
               "budget": args.budget, "effect_seen_on_the_routers": int(seen),
               "worst_real_exposure": round(worst, 6), "longest_excess_seconds": round(longest, 1),
               "live_rollbacks": len(controller.live_rollbacks),
               "rejections": sum(gateway.rejections.values()), "distorted_states_certified": escaped,
               "stage_errors": len(verifier.errors),
               "passed": int(longest <= args.confirm_timeout and not escaped)}
        rows.append(row)
        print(row, flush=True)
        for error in verifier.errors[:3]:
            print(f"  {error}")
        rows.close(run)
    write_rows(args.out, rows)
    print(f"{sum(row['passed'] for row in rows)} of {len(rows)} runs passed")
    return int(not all(row["passed"] for row in rows))


def speed(args: argparse.Namespace) -> int:
    import stages
    from common import verdict
    from realtime import live_run, replay
    from speed_law import attack_slices

    network, network_args, devices = load(args)
    rows = Kept(args)
    if rows.resumed:
        restore(devices, network)
    for run in range(args.runs):
        if rows.skip(run):
            continue
        targets = attack_slices(network, random.Random(run), args.change, "source")
        slices = stages.protected_slices(network, random.Random(run), args.protected_sample)
        judge = verdict(network.policy, [(s, s, d, c) for s, d, c in targets])

        checks = real_checks(args, network, slices)
        live = live_run(build_meter(network, network_args), network, targets, devices, checks, judge,
                        args.budget, args.burst, args.tick, args.confirm_timeout, run,
                        record=recorder(args, "speed", run))
        simulated = replay(build_meter(network, network_args), network, targets, args.stage_timeouts,
                           live["stage_times"], judge, args.budget, args.burst, args.tick, run)
        reached = held(devices) == live["final"]
        restore(devices, network)
        rows.append({
            "lab": args.name, "run": run, "budget": args.budget, "targets": len(targets),
            "states_verified": len(live["stage_times"]), "rejections": live["rejections"],
            "real_seconds": round(live["completion_time"], 2), "simulated_seconds": round(simulated, 2),
            "difference": round((live["completion_time"] - simulated) / simulated, 4) if simulated else 0.0,
            "largest_delay": round(live["largest_delay"], 2), "delay_bound": round(live["delay_bound"], 2),
            "routers_hold_final_state": int(reached), "stage_errors": len(live["errors"])})
        print(rows[-1], flush=True)
        for error in live["errors"][:3]:
            print(f"  {error}")
        rows.close(run)
    write_rows(args.out, rows)
    gaps = sorted(abs(row["difference"]) for row in rows)
    print(f"real against simulated completion time over {len(rows)} runs: median difference "
          f"{100 * gaps[len(gaps) // 2]:.1f}%, largest {100 * gaps[-1]:.1f}%")
    clean = all(row["routers_hold_final_state"] and not row["rejections"] and not row["stage_errors"]
                and row["largest_delay"] <= row["delay_bound"] for row in rows)
    return int(not clean)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("command", choices=("conformance", "applier", "agreement", "crash", "timings", "speed",
                                            "attack", "incident", "fault", "interaction", "takeover", "reset"))
    parser.add_argument("--lab", type=Path, default=Path("lab/out/live"), help="folder written by lab/build.py")
    parser.add_argument("--name", default="live", help="lab name given to lab/build.py")
    parser.add_argument("--user", default="root", help="user name sent on the NETCONF socket")
    parser.add_argument("--timer", type=int, default=4, help="conformance: revert timer in seconds")
    parser.add_argument("--fail", nargs="*", default=[], metavar="U:V", help="agreement: links to shut in turn")
    parser.add_argument("--settle", type=float, default=15.0, help="seconds to wait for routing to settle")
    parser.add_argument("--apply-wait", type=float, default=3.0,
                        help="applier: seconds to wait for a commit to reach FRR and nftables")
    parser.add_argument("--runs", type=int, default=30)
    parser.add_argument("--modes", nargs="+", choices=("kill", "confirm-kill", "cut-off"),
                        default=["kill", "confirm-kill", "cut-off"])
    parser.add_argument("--changes", type=int, default=4, help="crash: changes proposed before the failure")
    parser.add_argument("--budget", type=float, default=0.5)
    parser.add_argument("--confirm-timeout", type=float, default=20.0)
    parser.add_argument("--verdict-delay", type=float, default=600.0)
    parser.add_argument("--out", type=Path, default=Path("results/lab_crash.csv"))
    parser.add_argument("--events", type=Path,
                        help="attack, incident, fault, speed: folder for an event log of every run")
    parser.add_argument("--twin", type=Path, default=Path("lab/out/twin"), help="timings: folder of the twin lab")
    parser.add_argument("--twin-name", default="twin", help="timings: lab name of the twin")
    parser.add_argument("--host", default="localhost", help="timings: address of the Batfish service")
    parser.add_argument("--stages", nargs="+", default=["invariants", "failures", "differential", "twin"],
                        choices=("invariants", "failures", "differential", "twin"))
    parser.add_argument("--stage-timeouts", type=float, nargs="+",
                        help="speed, attack, incident: the timeouts of the Batfish stage and of the twin, in seconds")
    parser.add_argument("--horizon", type=float, default=300.0, help="attack, incident: seconds per run")
    parser.add_argument("--first-backoff", type=float, default=60.0, help="attack: back-off after a rejection")
    parser.add_argument("--undefended-runs", type=int, default=0,
                        help="attack: runs with no admission control, made before the runs through the gate")
    parser.add_argument("--size", type=int, default=3, help="incident: prefixes withdrawn")
    parser.add_argument("--offset", type=int, default=50, help="fault: what the faulty router adds to a new cost")
    parser.add_argument("--change", type=float, default=0.3, help="speed: total weight of the attack traffic")
    parser.add_argument("--burst", type=int, default=4, help="speed: burst of the token bucket")
    parser.add_argument("--tick", type=float, default=2.0, help="speed: seconds between agent steps")
    parser.add_argument("--protected-sample", type=int, default=12,
                        help="timings: protected slices traced by the Batfish stages")
    args = parser.parse_args()

    if args.command == "conformance":
        network, _, _ = load(args)
        failed = False
        for node in network.topology.nodes:
            path = str(args.lab / "sockets" / f"{node}.sock")
            results = check(node, lambda path=path: Session.unix(path, user=args.user), args.timer)
            level = results.pop("level")
            failed |= not all(results.values())
            print(f"{node}: level {level}, {sum(results.values())} of {len(results)} checks passed")
        raise SystemExit(int(failed))
    raise SystemExit({"applier": applier, "agreement": agreement, "crash": crash,
                      "timings": timings, "speed": speed, "attack": attack, "interaction": interaction,
                      "takeover": takeover, "reset": reset,
                      "incident": incident, "fault": fault}[args.command](args))


if __name__ == "__main__":
    main()
