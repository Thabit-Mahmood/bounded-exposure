"""Shared set-up for the experiment scripts: network, policy, verifier, runs and output."""

from __future__ import annotations

import argparse
import csv
import json
import random
import time
from dataclasses import dataclass
from multiprocessing import Pool
from pathlib import Path
from typing import Callable, Iterable, Sequence

from bounded_exposure import (Configuration, Meter, Pipeline, Stage, TokenBucket, Topology,
                              UnitSpace, gravity_units, load_aware, uniform_capacity)
from bounded_exposure.topologies import from_graphml, grid

CUSTOMER = ("best-effort", "business")
MANAGEMENT = "management"
SERVICES = CUSTOMER + (MANAGEMENT,)
TOLERANCE = 1e-9


@dataclass(frozen=True)
class Network:
    """One experiment instance: a topology, its units, and its verified initial state.

    ``policy`` holds the deny rules the operator requires: the isolation of two
    security zones and a few customer slices that are closed on purpose.
    """

    name: str
    topology: Topology
    units: UnitSpace
    initial: Configuration
    policy: frozenset


def add_network_arguments(parser: argparse.ArgumentParser) -> None:
    group = parser.add_argument_group("network")
    group.add_argument("--rows", type=int, default=3, help="rows of the grid topology")
    group.add_argument("--columns", type=int, default=3, help="columns of the grid topology")
    group.add_argument("--graphml", type=Path, help="a GraphML topology instead of a grid")
    group.add_argument("--failure-depth", type=int, default=1,
                       help="largest number of failed links in a scenario")
    group.add_argument("--engine", choices=("reference", "fast"), default="reference",
                       help="the meter: pure Python, or arrays (needs the 'fast' extra)")
    group.add_argument("--closed-share", type=float, default=0.02,
                       help="share of customer slices that policy keeps closed")
    group.add_argument("--units", choices=("default", "load-aware"), default="default",
                       help="load-aware units also record crossing an overloaded arc (reference engine)")
    group.add_argument("--headroom", type=float, default=1.5,
                       help="load-aware units: arc capacity, relative to the busiest arc with no failure")


def build_network(args: argparse.Namespace, seed: int) -> Network:
    """The network of one seed: the zones and the closed slices are drawn from it."""
    if args.graphml:
        topology = from_graphml(args.graphml, services=SERVICES)
        topology = Topology(topology.nodes, topology.links, (("peer", topology.nodes[0]),), SERVICES)
        name = Path(args.graphml).stem
    else:
        topology = grid(args.rows, args.columns, neighbours=(("peer", "r0_0"),), services=SERVICES)
        name = f"grid-{args.rows}x{args.columns}"
    rng = random.Random(f"network:{seed}")
    inner = [n for n in topology.nodes if n != topology.neighbours[0][1]]
    zone_a, zone_b = rng.sample(inner, 2)
    units = gravity_units(topology, args.failure_depth, management_service=MANAGEMENT,
                          isolated=[(frozenset({zone_a}), frozenset({zone_b}))])
    policy = {(zone_a, zone_a, zone_b, None), (zone_b, zone_b, zone_a, None)}
    open_slices = [(s, s, d, service) for s in topology.nodes for d in topology.nodes
                   for service in CUSTOMER if s != d and {s, d} != {zone_a, zone_b}]
    policy.update(rng.sample(open_slices, k=round(args.closed_share * len(open_slices))))
    initial = Configuration.uniform(topology, 5)
    for rule in sorted(policy, key=repr):
        initial = initial.with_deny(*rule)
    return Network(name, topology, units, initial, frozenset(policy))


def build_meter(network: Network, args: argparse.Namespace):
    """The meter the arguments ask for, on the units of ``network``."""
    if args.units == "load-aware":
        if args.engine != "reference":
            raise SystemExit("load-aware units need --engine reference")
        demand = {u: w for u, w in network.units.weights.items() if u[0] == "slice"}
        capacity = uniform_capacity(network.topology, network.initial, demand, args.headroom)
        return Meter(network.units, engine=load_aware(demand, capacity))
    if args.engine == "fast":
        from bounded_exposure.fast import FastMeter
        return FastMeter(network.units)
    return Meter(network.units)


def verdict(policy: frozenset, allowed: Iterable[tuple] = ()) -> Callable[[Configuration], bool]:
    """The slow verdict on a state: its deny rules are the policy plus, at most, ``allowed``."""
    ceiling = policy | frozenset(allowed)
    return lambda config: policy <= config.deny_rules <= ceiling


def add_verifier_arguments(parser: argparse.ArgumentParser, workers: Sequence[int], burst: int) -> None:
    group = parser.add_argument_group("verifier")
    group.add_argument("--stage-timeouts", type=float, nargs="+", default=[120.0, 420.0],
                       help="timeout of each pipeline stage, in seconds")
    group.add_argument("--workers", type=int, nargs="+", default=list(workers),
                       help="workers of each stage (one value applies to all)")
    group.add_argument("--burst", type=int, default=burst, help="burst of the token bucket")


def build_verifier(args: argparse.Namespace) -> tuple[list[Stage], Pipeline, TokenBucket]:
    workers = list(args.workers)
    if len(workers) == 1:
        workers *= len(args.stage_timeouts)
    if len(workers) != len(args.stage_timeouts):
        raise SystemExit("--workers needs one value, or one per stage")
    stages = [Stage(w, t) for w, t in zip(workers, args.stage_timeouts)]
    return stages, Pipeline(stages), TokenBucket(args.burst, min(s.rate for s in stages))


DESIGN_DELAY = 540.0
"""Seconds one verification takes with the default stage timeouts."""


def duration(args: argparse.Namespace) -> float:
    """How long a run lasts, in simulated seconds.

    ``--horizon`` was chosen for a verifier that needs nine minutes for a
    state. With slower stages the run is stretched in proportion, so that it
    spans as many verifications as it was designed to; with faster stages it
    keeps its length.
    """
    return args.horizon * max(1.0, sum(args.stage_timeouts) / DESIGN_DELAY)


def add_run_arguments(parser: argparse.ArgumentParser, out: str) -> None:
    group = parser.add_argument_group("runs")
    group.add_argument("--seeds", type=int, default=30, help="number of seeds")
    group.add_argument("--first-seed", type=int, default=0,
                       help="first seed, to split the seeds over several machines")
    group.add_argument("--jobs", type=int, default=1, help="worker processes")
    group.add_argument("--out", type=Path, default=Path(out))
    group.add_argument("--events", type=Path,
                       help="folder for an event log of every run: each proposal, certificate and rollback")


def recorder(args: argparse.Namespace, *key):
    """The event log of the run named by ``key``, or ``None`` without ``--events``."""
    folder = getattr(args, "events", None)
    if folder is None:
        return None
    from bounded_exposure import EventLog
    return EventLog(Path(folder) / ("-".join(str(part) for part in key) + ".jsonl"))


def _call(item: tuple) -> tuple:
    function, index, task = item
    result = function(*task)
    return index, result if isinstance(result, list) else [result]


def run_all(function: Callable[..., dict | list[dict]], tasks: Sequence[tuple], jobs: int,
            out: Path | None = None) -> list[dict]:
    """Run ``function(*task)`` for every task and return the rows in task order.

    The last element of a task is the argument namespace. With ``out``, the
    rows of every finished task are appended to ``<out>.checkpoint``. A later
    call with the same arguments skips the tasks found there, so an interrupted
    sweep resumes where it stopped, a finished sweep is not repeated, and a
    sweep started again with more seeds runs only the new ones.
    """
    done: dict[int, list[dict]] = {}
    checkpoint = None
    if out is not None:
        settings = {k: repr(v) for k, v in sorted(vars(tasks[0][-1]).items())
                    if k not in ("out", "jobs", "seeds", "first_seed")} if tasks else {}
        keys = [repr(task[:-1]) for task in tasks]
        checkpoint = out.with_name(out.name + ".checkpoint")
        if checkpoint.exists():
            text = checkpoint.read_text()
            lines = text.splitlines()
            if json.loads(lines[0]) != settings:
                raise SystemExit(f"{checkpoint} was written with other arguments; "
                                 "delete it or choose another --out")
            position = {key: index for index, key in enumerate(keys)}
            for line in lines[1:]:
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue            # a line cut short when the run was stopped
                if record["task"] in position:
                    done[position[record["task"]]] = record["rows"]
            if not text.endswith("\n"):
                with checkpoint.open("a") as handle:
                    handle.write("\n")
            print(f"resuming: {len(done)} of {len(tasks)} tasks already done")
        else:
            checkpoint.parent.mkdir(parents=True, exist_ok=True)
            checkpoint.write_text(json.dumps(settings) + "\n")
    remaining = [(function, index, task) for index, task in enumerate(tasks) if index not in done]
    pool = Pool(jobs) if jobs > 1 else None
    started = reported = time.monotonic()
    already = len(done)
    try:
        results = pool.imap_unordered(_call, remaining) if pool else map(_call, remaining)
        for index, rows in results:
            done[index] = rows
            if checkpoint is not None:
                with checkpoint.open("a") as handle:
                    handle.write(json.dumps({"task": keys[index], "rows": rows}) + "\n")
            now = time.monotonic()
            if now - reported >= 30.0 and len(done) < len(tasks):
                reported = now
                rate = (len(done) - already) / (now - started)
                print(f"{len(done)} of {len(tasks)} tasks done, about "
                      f"{(len(tasks) - len(done)) / rate / 60:.0f} minutes left", flush=True)
    finally:
        if pool:
            pool.terminate()
    return [row for index in range(len(tasks)) for row in done[index]]


def write_rows(path: Path, rows: Sequence[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = list(dict.fromkeys(key for row in rows for key in row))
    with path.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, restval="")
        writer.writeheader()
        writer.writerows(rows)
    print(f"written to {path}")


def median(values: Iterable[float]) -> float:
    ordered = sorted(values)
    middle = len(ordered) // 2
    return ordered[middle] if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) / 2
