"""Forwarding engine: the behaviour of every unit under one failure scenario.

A behaviour unit is either a traffic slice ``("slice", source, destination,
service)`` or a route export ``("export", neighbour, prefix)``. The catch-all
export unit ``("export", neighbour, "*")`` covers every prefix outside the
epoch's export set.
"""

from __future__ import annotations

from collections import OrderedDict, defaultdict
from functools import wraps
from heapq import heappop, heappush
from threading import Lock
from types import MappingProxyType
from typing import Mapping

from .network import Arc, Configuration, Link, Node, Topology, link

Unit = tuple
Behaviour = tuple
CATCH_ALL = "*"
NO_FAILURE: frozenset[Link] = frozenset()
PLANE_STORE = 1_000_000
"""How many unit behaviours the stored data planes may hold together."""


def outcome(unit: Unit, behaviour: Behaviour) -> object:
    """What happens to a unit, regardless of how.

    For a slice this is the set of outcome kinds (delivered, denied, dropped,
    loop) without the path taken; for an export it is the whole behaviour.
    Protection is defined on outcomes: rerouting a protected slice is metered
    like any other change, but changing whether it is delivered is not allowed
    without prior verification.
    """
    if unit[0] == "slice":
        return frozenset(kind for kind, _ in behaviour[1])
    return behaviour


def next_hops(topology: Topology, config: Configuration,
              failed: frozenset[Link] = NO_FAILURE) -> dict[Node, dict[Node, tuple[Node, ...]]]:
    """Return ``table[destination][router]``: the next hops of ``router``.

    Routers follow shortest OSPF paths with equal-cost multipath. A static route
    whose next hop is reachable over a working link overrides OSPF on its device.
    """
    shut = config.shutdown
    active = [
        (u, v) for u, v in topology.arcs
        if link(u, v) not in failed and (u, v) not in shut and (v, u) not in shut
    ]
    usable = set(active)
    costs = config.costs
    incoming: dict[Node, list[tuple[Node, int]]] = {n: [] for n in topology.nodes}
    outgoing: dict[Node, list[tuple[Node, int]]] = {n: [] for n in topology.nodes}
    for u, v in active:
        incoming[v].append((u, costs[(u, v)]))
        outgoing[u].append((v, costs[(u, v)]))
    static: dict[tuple[Node, Node], list[Node]] = defaultdict(list)
    for device, destination, hop in config.static_routes:
        static[(device, destination)].append(hop)

    table: dict[Node, dict[Node, tuple[Node, ...]]] = {}
    for destination in topology.nodes:
        distance = {destination: 0}
        heap = [(0, destination)]
        while heap:
            d, v = heappop(heap)
            if d > distance[v]:
                continue
            for u, c in incoming[v]:
                if d + c < distance.get(u, float("inf")):
                    distance[u] = d + c
                    heappush(heap, (d + c, u))
        hops: dict[Node, tuple[Node, ...]] = {}
        for u in topology.nodes:
            if u == destination:
                continue
            configured = sorted(h for h in static.get((u, destination), ()) if (u, h) in usable)
            if configured:
                hops[u] = tuple(configured)
            elif u in distance:
                hops[u] = tuple(sorted(
                    v for v, c in outgoing[u] if v in distance and c + distance[v] == distance[u]
                ))
        table[destination] = hops
    return table


def _has_cycle(arcs: set[Arc]) -> bool:
    indegree: dict[Node, int] = defaultdict(int)
    successors: dict[Node, list[Node]] = defaultdict(list)
    nodes = set()
    for u, v in arcs:
        indegree[v] += 1
        successors[u].append(v)
        nodes.update((u, v))
    ready = [n for n in nodes if indegree[n] == 0]
    removed = 0
    while ready:
        n = ready.pop()
        removed += 1
        for m in successors[n]:
            indegree[m] -= 1
            if indegree[m] == 0:
                ready.append(m)
    return removed != len(nodes)


def trace(source: Node, destination: Node, service: str,
           hops: Mapping[Node, tuple[Node, ...]], rules: Mapping[Node, list]) -> Behaviour:
    """Follow a slice from its ingress and record every arc and every outcome.

    A router looks up its route before it filters, as real routers do: with no
    route it drops the traffic whatever its deny rules say, and a deny rule
    acts only on traffic the router would otherwise forward.
    """
    arcs: set[Arc] = set()
    outcomes: set[tuple[str, Node]] = set()
    seen = {source}
    stack = [source]
    while stack:
        u = stack.pop()
        if u == destination:
            outcomes.add(("delivered", u))
            continue
        following = hops.get(u, ())
        if not following:
            outcomes.add(("dropped", u))
            continue
        if any((s is None or s == source) and (d is None or d == destination)
               and (c is None or c == service) for s, d, c in rules.get(u, ())):
            outcomes.add(("denied", u))
            continue
        for v in following:
            arcs.add((u, v))
            if v not in seen:
                seen.add(v)
                stack.append(v)
    if _has_cycle(arcs):
        outcomes.add(("loop", source))
    return (frozenset(arcs), frozenset(outcomes))


def _rules(config: Configuration) -> dict[Node, list]:
    rules: dict[Node, list] = defaultdict(list)
    for device, source, destination, service in config.deny_rules:
        rules[device].append((source, destination, service))
    return rules


def recent_planes(function):
    """Store the data planes that ``function`` returned most recently.

    The data plane of a network with a hundred routers takes tens of megabytes,
    so the store is bounded by the number of unit behaviours it holds
    (``PLANE_STORE``) and not by a number of planes. The latest plane is always
    kept.
    """
    planes: OrderedDict = OrderedDict()
    lock = Lock()
    held = 0

    @wraps(function)
    def stored(topology: Topology, config: Configuration,
               failed: frozenset[Link] = NO_FAILURE) -> Mapping[Unit, tuple]:
        nonlocal held
        key = (topology, config, failed)
        with lock:
            if key in planes:
                planes.move_to_end(key)
                return planes[key]
        plane = function(topology, config, failed)
        with lock:
            if key not in planes:
                planes[key] = plane
                held += len(plane)
                while held > PLANE_STORE and len(planes) > 1:
                    held -= len(planes.popitem(last=False)[1])
        return plane

    return stored


def slice_behaviours(topology: Topology, config: Configuration, failed: frozenset[Link],
                     slices) -> dict[Unit, Behaviour]:
    """Return the behaviour of the given slices only.

    The result equals the entries of :func:`data_plane` for those slices, and
    costs one routing computation instead of a trace of every slice.
    """
    table = next_hops(topology, config, failed)
    rules = _rules(config)
    return {unit: trace(unit[1], unit[2], unit[3], table[unit[2]], rules) for unit in slices}


@recent_planes
def data_plane(topology: Topology, config: Configuration,
               failed: frozenset[Link] = NO_FAILURE) -> Mapping[Unit, Behaviour]:
    """Return the behaviour of every unit of ``config`` when ``failed`` links are down."""
    table = next_hops(topology, config, failed)
    rules = _rules(config)

    behaviour: dict[Unit, Behaviour] = {}
    for source in topology.nodes:
        for destination in topology.nodes:
            if source == destination:
                continue
            for service in topology.services:
                behaviour[("slice", source, destination, service)] = trace(
                    source, destination, service, table[destination], rules)

    attributes = config.attributes
    for neighbour, border in topology.neighbours:
        for prefix in topology.nodes:
            reachable = prefix == border or bool(table[prefix].get(border))
            if reachable and (neighbour, prefix) not in config.export_denied:
                behaviour[("export", neighbour, prefix)] = ("advertised", attributes.get((neighbour, prefix)))
            else:
                behaviour[("export", neighbour, prefix)] = ("withdrawn",)
        behaviour[("export", neighbour, CATCH_ALL)] = tuple(sorted(
            prefix for n, prefix in config.leaked if n == neighbour))
    return MappingProxyType(behaviour)
