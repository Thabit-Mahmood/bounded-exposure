"""Download Internet Topology Zoo graphs and check them against known digests.

The graphs come from the repository the Zoo's maintainers publish. Each file
of the default set is checked against the SHA-256 digest recorded here, so
every machine runs the experiments on the same bytes.

Example:
    python experiments/fetch_topologies.py --out topologies
"""

from __future__ import annotations

import argparse
import hashlib
import urllib.request
from pathlib import Path

from bounded_exposure.topologies import from_graphml

SOURCE = "https://raw.githubusercontent.com/sk2/topologyzoo/master/sources/{name}.graphml"
DIGESTS = {
    "Abilene": "cfe93d6f1f07d6f0cc8c3d602172bdd25c0db800faf8ca407735fba54060fff9",
    "Geant2012": "348f548faf7a948b1bc7880079b639d68e518580c7e44033c78532e843439d47",
    "Deltacom": "d18a67533aa58d7287e274bafc8786e514c46682238a7aeb2b3f2f181bc80e94",
    "TataNld": "12fd6eb2cc668fd07b07b79bac30f187bae000bedaaca00e29720e3d0ea3a225",
    "Cogentco": "243a01a3c9280a3ee8fa6453632889f2319d704b923366d17067fdedd11f67bc",
    "Kdl": "43542b619dfa3ecbe25634b1fa634f5b23641e195347aa9767a53ffada3676b6",
}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--names", nargs="+", default=list(DIGESTS), help="graphs to download")
    parser.add_argument("--out", type=Path, default=Path("topologies"))
    args = parser.parse_args()

    args.out.mkdir(parents=True, exist_ok=True)
    for name in args.names:
        path = args.out / f"{name}.graphml"
        if not path.exists():
            with urllib.request.urlopen(SOURCE.format(name=name), timeout=60) as response:
                path.write_bytes(response.read())
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        expected = DIGESTS.get(name)
        if expected is not None and digest != expected:
            raise SystemExit(f"{path}: digest {digest} differs from the recorded {expected}")
        topology = from_graphml(path)
        status = "verified" if expected else f"sha256 {digest}"
        print(f"{name:<12}{len(topology.nodes):>5} routers{len(topology.links):>6} links  {status}")


if __name__ == "__main__":
    main()
