"""Apply the running datastore of the lab model to FRR and nftables.

The applier runs inside a lab router. It reads the ``router`` container from
sysrepo's running datastore a few times a second. When it changes, it renders
the router's FRR configuration and nftables rules and loads them: FRR through
its own reload tool, which applies only the difference, and nftables as one
atomic replacement. A revert by netopeer2 changes the running datastore like
any commit, so the applier needs no notion of pending commits.
"""

from __future__ import annotations

import json
import subprocess
import time
import xml.etree.ElementTree as ElementTree
from pathlib import Path

from bounded_exposure import Configuration, Topology
from bounded_exposure.netconf import LAB, part_from_xml
from bounded_exposure.render import Addressing, frr_config, nft_ruleset

PERIOD = 0.2


def read_part(node: str) -> tuple:
    text = subprocess.run(["sysrepocfg", "-X", "-d", "running", "-m", "bounded-exposure-lab", "-f", "xml"],
                          check=True, capture_output=True, text=True).stdout.strip()
    root = ElementTree.fromstring(text) if text else None
    if root is not None and root.tag != f"{{{LAB}}}router":
        root = root.find(f"{{{LAB}}}router")
    return part_from_xml(root, node)


def apply(topology: Topology, plan: Addressing, node: str, part: tuple) -> None:
    config = Configuration.assemble([part])
    target = Path("/etc/frr/frr.conf.target")
    target.write_text(frr_config(topology, config, node, plan))
    subprocess.run(["/usr/lib/frr/frr-reload.py", "--reload", "--stdout", str(target)],
                   check=True, capture_output=True)
    subprocess.run(["nft", "-f", "-"], input=nft_ruleset(topology, config, node, plan),
                   check=True, text=True)


def main() -> None:
    lab = json.loads(Path("/etc/bel/lab.json").read_text())
    topology = Topology(tuple(lab["nodes"]), tuple(map(tuple, lab["links"])),
                        tuple(map(tuple, lab["neighbours"])), tuple(lab["services"]))
    plan, node = Addressing(topology), lab["node"]
    applied = None
    while True:
        try:
            part = read_part(node)
            if part != applied and part[0]:
                apply(topology, plan, node, part)
                applied = part
                print(f"applied a configuration with {len(part[2])} deny rules", flush=True)
        except subprocess.CalledProcessError as error:
            print(f"apply failed: {error.stderr or error}", flush=True)
        except (KeyError, ValueError) as error:
            print(f"configuration names something outside the lab: {error!r}", flush=True)
        time.sleep(PERIOD)


if __name__ == "__main__":
    main()
