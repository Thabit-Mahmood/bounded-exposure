"""Link load, and the load-aware variant of the behaviour units.

The default units record where a slice goes. In the load-aware variant a slice
also records whether it crosses a link that the model predicts to be
overloaded, which brings congestion inside the exposure bound at a higher
metering cost.
"""

from __future__ import annotations

from collections import defaultdict
from types import MappingProxyType
from typing import Mapping

from .distance import Engine
from .forwarding import NO_FAILURE, Unit, data_plane, recent_planes
from .network import Arc, Configuration, Link, Node, Topology


def _shares(source: Node, arcs: frozenset[Arc], looping: bool) -> dict[Arc, float]:
    """The fraction of a slice's traffic on each arc it uses, split evenly at every router."""
    if looping:
        return {arc: 1.0 for arc in arcs}
    successors: dict[Node, list[Node]] = defaultdict(list)
    indegree: dict[Node, int] = defaultdict(int)
    for u, v in arcs:
        successors[u].append(v)
        indegree[v] += 1
    arriving: dict[Node, float] = defaultdict(float)
    arriving[source] = 1.0
    shares: dict[Arc, float] = {}
    ready = [source]
    while ready:
        u = ready.pop()
        following = successors.get(u, ())
        for v in following:
            shares[(u, v)] = arriving[u] / len(following)
            arriving[v] += shares[(u, v)]
            indegree[v] -= 1
            if indegree[v] == 0:
                ready.append(v)
    return shares


def link_loads(topology: Topology, config: Configuration, failed: frozenset[Link],
               demand: Mapping[Unit, float]) -> dict[Arc, float]:
    """The traffic on every arc when each slice offers ``demand`` at its ingress.

    Traffic follows the forwarding of ``config`` under ``failed`` with an even
    split over equal-cost next hops, and stops where it is delivered, denied or
    dropped. A slice caught in a forwarding loop is charged in full to every
    arc it uses.
    """
    loads = {arc: 0.0 for arc in topology.arcs}
    for unit, behaviour in data_plane(topology, config, failed).items():
        volume = demand.get(unit, 0.0) if unit[0] == "slice" else 0.0
        if volume:
            arcs, outcomes = behaviour[0], behaviour[1]
            looping = any(kind == "loop" for kind, _ in outcomes)
            for arc, share in _shares(unit[1], arcs, looping).items():
                loads[arc] += volume * share
    return loads


def uniform_capacity(topology: Topology, config: Configuration, demand: Mapping[Unit, float],
                     headroom: float = 1.5) -> float:
    """One capacity for every arc: ``headroom`` times the busiest arc with no failure."""
    return headroom * max(link_loads(topology, config, NO_FAILURE, demand).values(), default=0.0)


def load_aware(demand: Mapping[Unit, float], capacity: float | Mapping[Arc, float]) -> Engine:
    """Return a forwarding engine whose slices also record crossing an overloaded arc.

    Pass the result to :class:`Meter` as its ``engine``. An arc is overloaded
    when its load under the scenario exceeds its capacity.
    """
    volumes = dict(demand)

    @recent_planes
    def engine(topology: Topology, config: Configuration,
               failed: frozenset[Link] = NO_FAILURE) -> Mapping[Unit, tuple]:
        loads = link_loads(topology, config, failed, volumes)
        limit = capacity if isinstance(capacity, Mapping) else defaultdict(lambda: capacity)
        hot = {arc for arc, load in loads.items() if load > limit[arc]}
        behaviour = {}
        for unit, value in data_plane(topology, config, failed).items():
            if unit[0] == "slice":
                value = (*value, not hot.isdisjoint(value[0]))
            behaviour[unit] = value
        return MappingProxyType(behaviour)

    return engine
