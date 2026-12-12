"""Check that this machine can run the experiments, before a long run starts.

The script reports the Python version, the optional packages, the processors
and the memory, and looks for the lab tools. It then runs every simulated-time
experiment once at the smallest size and checks that each writes its results.
It exits with status 1 if anything a long run needs is missing or fails.

Example:
    python experiments/preflight.py
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SMALL = ["--rows", "3", "--columns", "3", "--seeds", "1"]
WITHOUT_NETWORK = {"verifier_delay": ["--seeds", "50"], "interaction": ["--seeds", "2"],
                   "exhaustive": ["--seeds", "1", "--depth", "3"]}
RUNS = {
    "safety_under_attack": ["--guards", "joint-gate", "--adversaries", "splitter", "--horizon", "600"],
    "speed_law": ["--budgets", "0.1", "--foresights", "0", "1", "--change", "0.15", "--tick", "5"],
    "verifier_delay": [],
    "interaction": [],
    "exhaustive": [],
    "frontier": ["--workloads", "firewall", "--guards", "joint-gate", "--budgets", "0.25", "--change",
                 "0.1", "--tick", "10"],
    "meter_at_scale": [],
    "crash_and_rollback": ["--modes", "kill", "--tick", "10"],
    "model_against_reality": ["--quirks", "ignores-new-deny", "--tick", "10"],
    "incident_replay": ["--incidents", "withdrawal", "--horizon", "900"],
}


def main() -> None:
    problems = []
    version = sys.version_info
    print(f"Python {version.major}.{version.minor}.{version.micro}")
    if version < (3, 10):
        problems.append("Python 3.10 or later is required")
    fast = all(importlib.util.find_spec(name) for name in ("numpy", "scipy"))
    print(f"array-based meter (numpy, scipy): {'available' if fast else 'missing; install the fast extra'}")
    print(f"figures (matplotlib): {'available' if importlib.util.find_spec('matplotlib') else 'missing'}")
    print(f"Batfish client (pybatfish): {'available' if importlib.util.find_spec('pybatfish') else 'missing'}")
    print(f"processors: {os.cpu_count()}")
    try:
        pages, size = os.sysconf("SC_PHYS_PAGES"), os.sysconf("SC_PAGE_SIZE")
        print(f"memory: {pages * size / 2**30:.1f} GiB")
    except (ValueError, OSError):
        print("memory: unknown")
    for tool in ("docker", "containerlab"):
        print(f"{tool}: {shutil.which(tool) or 'not found (needed for the lab only)'}")

    engine = "fast" if fast else "reference"
    with tempfile.TemporaryDirectory() as folder:
        for name, options in RUNS.items():
            out = Path(folder) / f"{name}.csv"
            command = [sys.executable, str(HERE / f"{name}.py"), "--out", str(out)]
            if name in WITHOUT_NETWORK:
                command += WITHOUT_NETWORK[name]
            else:
                command += [*SMALL, *options, "--engine", engine]
            started = time.perf_counter()
            done = subprocess.run(command, capture_output=True, text=True)
            passed = done.returncode == 0 and out.exists()
            print(f"{name:<24}{'ok' if passed else 'FAILED':<8}{time.perf_counter() - started:6.1f} s")
            if not passed:
                problems.append(f"{name} failed:\n{done.stderr[-2000:]}")
    for problem in problems:
        print(problem)
    print("ready" if not problems else "not ready")
    raise SystemExit(int(bool(problems)))


if __name__ == "__main__":
    main()
