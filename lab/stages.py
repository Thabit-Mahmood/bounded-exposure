"""The verifier stages on real tools, each timed on its own.

The simulations draw the run time of every verifier stage from a timeout. This
module runs the stages for real, so that those timeouts can be measured:

* ``invariants``: Batfish loads the candidate state and traces the protected
  slices with no link failed;
* ``failures``: Batfish repeats the check with each single link failed;
* ``differential``: Batfish lists the flows whose fate differs between the
  reference state and the candidate;
* ``twin``: a second lab applies the change as a pending commit, its routing
  settles, and the forwarding tables are compared with the model.

A stage reports how long the tool took and whether its result agrees with the
model. The comparison with the model is not part of the stage, so its time is
not counted. One Batfish service runs the three Batfish checks of a state back to back, so
the pipeline that really exists has two stages with one worker each: Batfish,
then the twin. The summary gives the timeouts in both forms.

Example:
    python lab/stages.py results/stage_timings.csv
"""

from __future__ import annotations

import random
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "experiments"))

from bounded_exposure import NO_FAILURE, Configuration, data_plane, next_hops, outcome, slice_behaviours
from bounded_exposure.render import Addressing  # noqa: E402

from batfish_agreement import traced_outcome, write_snapshot  # noqa: E402

STAGES = ("invariants", "failures", "differential", "twin")


def candidate(network, rng: random.Random) -> Configuration:
    """One change of the kind the workloads make: a deny rule or a new link cost."""
    topology, config = network.topology, network.initial
    if rng.random() < 0.5:
        source, destination = rng.sample(topology.nodes, 2)
        return config.with_deny(source, source, destination, rng.choice(topology.services))
    return config.with_cost(rng.choice(topology.arcs), rng.randint(6, 20))


def protected_slices(network, rng: random.Random, sample: int) -> list:
    slices = sorted(u for u in network.units.protected if u[0] == "slice")
    return rng.sample(slices, k=min(sample, len(slices)))


class BatfishStages:
    """The three Batfish stages for one network."""

    def __init__(self, network, host: str) -> None:
        from pybatfish.client.session import Session

        self.network, self.plan = network, Addressing(network.topology)
        self.bf = Session(host=host)
        self.bf.set_network(f"bounded-exposure-stages-{network.name}")
        self._load(network.initial, "reference")

    def _load(self, config: Configuration, name: str) -> None:
        with tempfile.TemporaryDirectory() as folder:
            write_snapshot(self.network, config, self.plan, Path(folder))
            self.bf.init_snapshot(folder, name=name, overwrite=True)

    def _traced(self, snapshot: str, slices) -> dict:
        return {unit: traced_outcome(self.bf, snapshot, self.plan, unit) for unit in slices}

    def _agrees(self, traced: dict, config: Configuration, failed) -> bool:
        model = slice_behaviours(self.network.topology, config, failed, traced)
        return all(kinds == set(outcome(unit, model[unit])) for unit, kinds in traced.items())

    def invariants(self, config: Configuration, slices) -> tuple[float, bool]:
        started = time.perf_counter()
        self._load(config, "candidate")
        traced = self._traced("candidate", slices)
        seconds = time.perf_counter() - started
        return seconds, self._agrees(traced, config, NO_FAILURE)

    def failures(self, config: Configuration, slices) -> tuple[float, bool]:
        """Needs the candidate snapshot that ``invariants`` loaded."""
        from pybatfish.datamodel import Interface

        seconds, agrees = 0.0, True
        for u, v in self.network.topology.links:
            down = [Interface(hostname=node, interface=self.plan.interface(node, peer, "ios"))
                    for node, peer in ((u, v), (v, u))]
            started = time.perf_counter()
            self.bf.fork_snapshot("candidate", "candidate-failure", deactivate_interfaces=down, overwrite=True)
            traced = self._traced("candidate-failure", slices)
            self.bf.delete_snapshot("candidate-failure")
            seconds += time.perf_counter() - started
            agrees &= self._agrees(traced, config, frozenset({tuple(sorted((u, v)))}))
        return seconds, agrees

    def differential(self, config: Configuration) -> tuple[float, bool]:
        """Needs the candidate snapshot; agrees when Batfish and the model see a difference alike."""
        started = time.perf_counter()
        frame = self.bf.q.differentialReachability().answer(
            snapshot="candidate", reference_snapshot="reference").frame()
        seconds = time.perf_counter() - started
        topology = self.network.topology
        before = data_plane(topology, self.network.initial, NO_FAILURE)
        after = data_plane(topology, config, NO_FAILURE)
        model_differs = any(u[0] == "slice" and outcome(u, before[u]) != outcome(u, after[u]) for u in before)
        return seconds, (len(frame) > 0) == model_differs


def twin(network, devices, read_hops, config: Configuration, apply_wait: float, settle: float,
         confirm_timeout: float = 300.0, read_rules=None, after_commit=None) -> tuple[float, bool]:
    """Apply ``config`` on the twin lab, wait for its routing, compare, and take the change out.

    ``read_hops()`` returns the next hops the twin's routers installed. The
    time runs from the first commit until the forwarding tables equal the
    model's, or until ``settle`` seconds have passed without that. With
    ``read_rules``, which returns the deny rules in the routers' filter tables,
    those must equal the model's as well. ``after_commit`` runs once the commits
    have been applied; the fault experiment uses it to make a twin router
    misbehave as its counterpart does.
    """
    topology = network.topology
    changed = [n for n in topology.nodes
               if config.device_part(n, topology) != network.initial.device_part(n, topology)]
    expected = next_hops(topology, config, NO_FAILURE)

    def matches(table) -> bool:
        return (all(table[d].get(r, ()) == expected[d].get(r, ())
                    for d in topology.nodes for r in topology.nodes if r != d)
                and (read_rules is None or read_rules() == set(config.deny_rules)))

    started = time.perf_counter()
    for node in changed:
        devices[node].commit(0, config.device_part(node, topology), confirm_timeout)
    time.sleep(apply_wait)
    if after_commit is not None:
        after_commit()
    agrees = matches(read_hops())
    while not agrees and time.perf_counter() - started < settle:
        time.sleep(1.0)
        agrees = matches(read_hops())
    seconds = time.perf_counter() - started
    for node in changed:
        devices[node].cancel(0)
    original = next_hops(topology, network.initial, NO_FAILURE)
    deadline = time.perf_counter() + settle
    time.sleep(apply_wait)
    while time.perf_counter() < deadline:
        table = read_hops()
        if all(table[d].get(r, ()) == original[d].get(r, ())
               for d in topology.nodes for r in topology.nodes if r != d):
            break
        time.sleep(1.0)
    return seconds, agrees


def summary(rows: list[dict]) -> list[str]:
    """Median, 99th percentile and the timeout of each stage, and the least total delay."""
    lines = [f"{'stage':<14}{'runs':>6}{'agree':>7}{'median s':>10}{'p99 s':>9}{'timeout s':>11}"]
    timeouts = []
    for stage in STAGES:
        times = sorted(r["seconds"] for r in rows if r["stage"] == stage)
        if not times:
            continue
        p99 = times[min(len(times) - 1, int(0.99 * len(times)))]
        timeouts.append(1.2 * p99)
        agree = sum(r["agrees"] for r in rows if r["stage"] == stage)
        lines.append(f"{stage:<14}{len(times):>6}{agree:>7}{times[len(times) // 2]:>10.2f}{p99:>9.2f}"
                     f"{1.2 * p99:>11.2f}")
    totals: dict = {}
    for r in rows:
        totals.setdefault(r["run"], []).append(r["seconds"])
    whole = [sum(v) for v in totals.values() if len(v) == len(timeouts)]
    if whole:
        lines.append(f"least total delay over {len(whole)} runs: {min(whole):.2f} s")
    lines.append("one worker per stage:            --stage-timeouts " + " ".join(f"{t:.1f}" for t in timeouts))
    batfish = [sum(r["seconds"] for r in rows if r["run"] == run and r["stage"] != "twin") for run in totals]
    twins = sorted(r["seconds"] for r in rows if r["stage"] == "twin")
    if any(batfish):
        batfish.sort()
        combined = 1.2 * batfish[min(len(batfish) - 1, int(0.99 * len(batfish)))]
        if twins:
            lines.append(f"one Batfish service and one twin: --stage-timeouts {combined:.1f} "
                         f"{1.2 * twins[min(len(twins) - 1, int(0.99 * len(twins)))]:.1f}")
        else:
            lines.append(f"one Batfish service, no twin timed: {combined:.1f} s for the Batfish stage")
    return lines


def main() -> None:
    """Print the summary of a file written by ``run.py timings``."""
    import csv

    with open(sys.argv[1], newline="") as handle:
        rows = [{**row, "run": int(row["run"]), "seconds": float(row["seconds"]), "agrees": int(row["agrees"])}
                for row in csv.DictReader(handle)]
    print("\n".join(summary(rows)))


if __name__ == "__main__":
    main()
