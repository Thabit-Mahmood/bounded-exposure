"""Write the files of a containerlab lab for one experiment network.

The lab has one router per node of the topology, each running the image built
from ``lab/Dockerfile``, and one plain FRR router per external neighbour. The
routers' NETCONF sockets appear in ``<out>/sockets``.

Example:
    python lab/build.py --rows 2 --columns 3 --out lab/out/live
    sudo containerlab deploy -t lab/out/live/topology.clab.yml
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "experiments"))

from bounded_exposure.netconf import part_to_xml  # noqa: E402
from bounded_exposure.render import LOCAL_AS, Addressing, frr_config  # noqa: E402
from common import add_network_arguments, build_network  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    add_network_arguments(parser)
    parser.add_argument("--seed", type=int, default=0, help="seed of the experiment network")
    parser.add_argument("--name", default="live", help="lab name; use another for the twin")
    parser.add_argument("--image", default="bounded-exposure-lab")
    parser.add_argument("--out", type=Path, default=Path("lab/out/live"))
    args = parser.parse_args()

    network = build_network(args, args.seed)
    topology, plan = network.topology, Addressing(network.topology)
    (args.out / "sockets").mkdir(parents=True, exist_ok=True)
    description = {"nodes": topology.nodes, "links": topology.links,
                   "neighbours": topology.neighbours, "services": topology.services}
    lines = [f"name: {args.name}", "topology:", "  defaults:", "    kind: linux",
             f"    image: {args.image}", "  nodes:"]
    for node in topology.nodes:
        folder = args.out / node
        folder.mkdir(exist_ok=True)
        (folder / "frr.conf").write_text(frr_config(topology, network.initial, node, plan))
        (folder / "router.xml").write_text(part_to_xml(network.initial.device_part(node, topology)))
        (folder / "lab.json").write_text(json.dumps({**description, "node": node}))
        lines += [f"    {node}:", f"      env: {{NODE: {node}}}", "      binds:",
                  f"        - {node}/frr.conf:/etc/frr/frr.conf",
                  f"        - {node}/router.xml:/etc/bel/router.xml",
                  f"        - {node}/lab.json:/etc/bel/lab.json", "        - sockets:/run/bel"]
    for position, (name, border) in enumerate(topology.neighbours):
        mine, theirs = plan.neighbour_addresses(name)
        folder = args.out / name
        folder.mkdir(exist_ok=True)
        (folder / "frr.conf").write_text("\n".join([
            f"hostname {name}", "interface eth1", f" ip address {theirs}/31", "!",
            f"router bgp {plan.neighbour_as(name)}", " no bgp ebgp-requires-policy",
            f" neighbor {mine} remote-as {LOCAL_AS}", "!"]) + "\n")
        lines += [f"    {name}:", "      image: quay.io/frrouting/frr:10.2.1", "      binds:",
                  f"        - {name}/frr.conf:/etc/frr/frr.conf"]
    lines.append("  links:")
    for u, v in topology.links:
        lines.append(f'    - endpoints: ["{u}:{plan.interface(u, v)}", "{v}:{plan.interface(v, u)}"]')
    for position, (name, border) in enumerate(topology.neighbours):
        lines.append(f'    - endpoints: ["{border}:ext{position}", "{name}:eth1"]')
    (args.out / "topology.clab.yml").write_text("\n".join(lines) + "\n")
    (args.out / "network.json").write_text(json.dumps(
        {"seed": args.seed, "arguments": {k: str(v) for k, v in vars(args).items()}}))
    print(f"{len(topology.nodes)} routers and {len(topology.links)} links written to {args.out}")


if __name__ == "__main__":
    main()
