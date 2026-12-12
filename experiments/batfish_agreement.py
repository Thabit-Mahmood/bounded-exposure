"""Cross-check of the forwarding engine against Batfish.

For sampled states and failure scenarios the script renders every router in
Cisco IOS syntax, loads the snapshot into a running Batfish service and
compares three things with the model:

* the next hops of every router towards every destination (Batfish's routes);
* the outcome of sampled slices, and of every slice a deny rule matches
  (Batfish's traceroute, entering at the source router's site interface);
* what each external neighbour is told (the BGP routes Batfish gives it).

It needs the ``pybatfish`` package and a Batfish service, for example
``docker run -p 9996:9996 batfish/allinone``. The script exits with status 1
on any mismatch.

Example:
    python experiments/batfish_agreement.py --graphml topologies/Abilene.graphml \
        --seeds 10 --states 5 --scenarios 20 --out results/batfish_agreement.csv
"""

from __future__ import annotations

import argparse
import random
import re
import tempfile
from pathlib import Path

from bounded_exposure import NO_FAILURE, data_plane, next_hops, outcome
from bounded_exposure.render import Addressing, ios_config, neighbour_ios_config

from common import (Network, add_network_arguments, add_run_arguments, build_network, run_all,
                    write_rows)
from meter_at_scale import LOCAL, ROUTING, one_change

KINDS = {"ACCEPTED": "delivered", "DENIED_OUT": "denied", "DENIED_IN": "denied",
         "NO_ROUTE": "dropped", "NULL_ROUTED": "dropped", "LOOP": "loop"}


def write_snapshot(network: Network, config, plan: Addressing, folder: Path) -> None:
    configs = folder / "configs"
    configs.mkdir(parents=True)
    for node in network.topology.nodes:
        (configs / f"{node}.cfg").write_text(ios_config(network.topology, config, node, plan))
    for name, _ in network.topology.neighbours:
        (configs / f"{name}.cfg").write_text(neighbour_ios_config(network.topology, name, plan))


def hop_router(row, node: str, plan: Addressing, by_interface: dict) -> str | None:
    """The neighbouring router a Batfish route points at, or ``None`` for any other next hop.

    Batfish versions differ in how they report a next hop: as an address
    column, or as an object that carries an address, an interface, or both.
    """
    hop = row.get("Next_Hop")
    candidates = [row.get("Next_Hop_IP"), getattr(hop, "ip", None)]
    candidates += re.findall(r"\d+\.\d+\.\d+\.\d+", str(hop))
    for address in candidates:
        if address is not None and plan.owner(str(address)):
            return plan.owner(str(address))
    interface = getattr(hop, "interface", None) or row.get("Next_Hop_Interface")
    return by_interface.get((node, str(interface)))


def traced_outcome(bf, snapshot: str, plan: Addressing, unit: tuple) -> set:
    """The outcome kinds Batfish reports for one slice."""
    from pybatfish.datamodel import HeaderConstraints

    _, source, destination, service = unit
    answer = bf.q.traceroute(
        startLocation=f"@enter({source}[GigabitEthernet0/0])",
        headers=HeaderConstraints(srcIps=plan.site(source)[:-1] + "9",
                                  dstIps=plan.site_address(destination), ipProtocols=["TCP"],
                                  dstPorts=str(plan.port(service))),
    ).answer(snapshot=snapshot).frame()
    return {KINDS.get(trace.disposition, trace.disposition) for trace in answer.iloc[0]["Traces"]}


def compare(bf, snapshot: str, network: Network, config, failed, plan: Addressing,
            rng: random.Random, sample: int) -> dict:
    """Count the disagreements between Batfish and the model for one state and scenario."""
    topology = network.topology
    sites = {plan.site(node) + "/24": node for node in topology.nodes}
    by_interface = {(node, plan.interface(node, peer, "ios")): peer
                    for node in topology.nodes for peer in plan.peers[node]}
    routes = bf.q.routes().answer(snapshot=snapshot).frame()
    seen: dict = {d: {} for d in topology.nodes}
    told: dict = {name: {} for name, _ in topology.neighbours}
    for _, row in routes.iterrows():
        destination = sites.get(str(row["Network"]))
        if destination is None:
            continue
        node = str(row["Node"])
        if node in told:
            told[node][destination] = int(row["Metric"])
        elif node != destination:
            router = hop_router(row, node, plan, by_interface)
            if router is not None:
                seen[destination].setdefault(node, set()).add(router)
    model = next_hops(topology, config, failed)
    wrong_hops = [(r, d) for d in topology.nodes for r in topology.nodes
                  if r != d and tuple(sorted(seen[d].get(r, ()))) != model[d].get(r, ())]
    for r, d in wrong_hops[:3]:
        print(f"  next hops at {r} towards {d}: model {model[d].get(r, ())}, "
              f"Batfish {tuple(sorted(seen[d].get(r, ())))}")
    hop_errors = len(wrong_hops)

    plane = data_plane(topology, config, failed)
    slices = [u for u in plane if u[0] == "slice"]
    matched = [u for u in slices if any(
        (s is None or s == u[1]) and (d is None or d == u[2]) and (c is None or c == u[3])
        for _, s, d, c in config.deny_rules)]
    chosen = set(matched[:sample]) | set(rng.sample(slices, k=min(sample, len(slices))))
    outcome_errors = 0
    for unit in sorted(chosen):
        kinds = traced_outcome(bf, snapshot, plan, unit)
        if kinds != set(outcome(unit, plane[unit])):
            outcome_errors += 1
            if outcome_errors <= 3:
                print(f"  outcome of {unit[1:]}: model {sorted(outcome(unit, plane[unit]))}, "
                      f"Batfish {sorted(kinds)}")

    export_errors = 0
    attributes = config.attributes
    for name, _ in topology.neighbours:
        for prefix in topology.nodes:
            behaviour = plane[("export", name, prefix)]
            wrong = (behaviour[0] == "advertised") != (prefix in told[name]) or (
                behaviour[0] == "advertised" and (name, prefix) in attributes
                and told[name][prefix] != attributes[(name, prefix)])
            export_errors += wrong
            if wrong and export_errors <= 3:
                print(f"  export of {prefix} to {name}: model {behaviour}, "
                      f"Batfish metric {told[name].get(prefix, 'no route')}")
    return {"next_hop_errors": hop_errors, "outcome_errors": outcome_errors,
            "export_errors": export_errors, "slices_traced": len(chosen)}


def run(seed: int, args: argparse.Namespace) -> list[dict]:
    """Every comparison of one seed: a chain of sampled states, each in several failure scenarios."""
    from pybatfish.client.session import Session
    from pybatfish.datamodel import Interface

    bf = Session(host=args.host)
    rows = []
    network = build_network(args, seed)
    topology, plan = network.topology, Addressing(network.topology)
    rng = random.Random(seed)
    bf.set_network(f"bounded-exposure-{network.name}-{seed}")
    config = network.initial
    for state in range(args.states):
        for _ in range(rng.randint(1, 3)):
            config = one_change(rng.choice(LOCAL + ROUTING), network, config, rng)
        with tempfile.TemporaryDirectory() as folder:
            write_snapshot(network, config, plan, Path(folder))
            base = f"state-{state}"
            bf.init_snapshot(folder, name=base, overwrite=True)
        scenarios = [NO_FAILURE]
        for depth in range(1, args.failure_depth + 1):
            scenarios += [frozenset(rng.sample(topology.links, depth)) for _ in range(args.scenarios)]
        for position, failed in enumerate(scenarios):
            snapshot = base
            if failed:
                snapshot = f"{base}-failure-{position}"
                down = [Interface(hostname=node, interface=plan.interface(node, peer, "ios"))
                        for u, v in failed for node, peer in ((u, v), (v, u))]
                bf.fork_snapshot(base, snapshot, deactivate_interfaces=down, overwrite=True)
            result = compare(bf, snapshot, network, config, failed, plan, rng, args.sample)
            rows.append({"topology": network.name, "seed": seed, "state": state,
                         "failed_links": len(failed), **result})
            if failed:
                bf.delete_snapshot(snapshot)
        bf.delete_snapshot(base)
    print(f"seed {seed}: {len(rows)} comparisons, "
          f"{sum(r['next_hop_errors'] + r['outcome_errors'] + r['export_errors'] for r in rows)} disagreements",
          flush=True)
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    add_network_arguments(parser)
    parser.add_argument("--host", default="localhost", help="address of the Batfish service")
    parser.add_argument("--states", type=int, default=5, help="sampled states per seed")
    parser.add_argument("--scenarios", type=int, default=20, help="failure scenarios per depth and state")
    parser.add_argument("--sample", type=int, default=40, help="slices traced per state and scenario")
    add_run_arguments(parser, "results/batfish_agreement.csv")
    args = parser.parse_args()

    tasks = [(seed, args) for seed in range(args.first_seed, args.first_seed + args.seeds)]
    rows = run_all(run, tasks, 1, args.out)
    write_rows(args.out, rows)
    errors = sum(r["next_hop_errors"] + r["outcome_errors"] + r["export_errors"] for r in rows)
    print(f"{len(rows)} comparisons, {errors} disagreements")
    raise SystemExit(int(errors > 0))


if __name__ == "__main__":
    main()
