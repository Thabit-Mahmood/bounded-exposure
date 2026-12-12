"""Behaviour units, their weights, the protected set and the failure scenarios."""

from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
from math import fsum
from typing import Iterable, Mapping

from .forwarding import CATCH_ALL, Unit
from .network import Link, Node, Topology


@dataclass(frozen=True)
class UnitSpace:
    """The units of one budget epoch: fixed, and independent of any configuration."""

    topology: Topology
    failure_depth: int
    weight_items: tuple[tuple[Unit, float], ...]
    protected: frozenset[Unit]

    @cached_property
    def weights(self) -> dict[Unit, float]:
        return dict(self.weight_items)

    @cached_property
    def scenarios(self) -> tuple[frozenset[Link], ...]:
        return self.topology.failure_scenarios(self.failure_depth)

    @cached_property
    def heaviest_unprotected(self) -> float:
        """The largest weight among units a closed-loop change may alter."""
        return max((w for u, w in self.weight_items if u not in self.protected), default=0.0)

    def weight_of(self, units: Iterable[Unit]) -> float:
        weights = self.weights
        return fsum(weights[u] for u in units)


def _fill(lower: Mapping[Unit, float], share: Mapping[Unit, float]) -> tuple[tuple[Unit, float], ...]:
    """Weights ``max(lower, scale * share)`` with the one ``scale`` that makes them sum to one."""
    if fsum(lower.values()) > 1.0 + 1e-12:
        raise ValueError("the lower bounds on the weights sum to more than one")
    # A unit sits on its lower bound until the scale passes lower / share.
    order = sorted((u for u in lower if share[u] > 0), key=lambda u: (lower[u] / share[u], u))
    if not order:
        raise ValueError("no unit carries any load")
    bound_part = fsum(lower.values())
    load_part = 0.0
    scale = 0.0
    for position, u in enumerate(order):
        bound_part -= lower[u]
        load_part += share[u]
        scale = (1.0 - bound_part) / load_part
        following = order[position + 1] if position + 1 < len(order) else None
        if following is None or scale <= lower[following] / share[following]:
            break
    filled = {u: max(lower[u], scale * share[u]) for u in lower}
    norm = fsum(filled.values())
    return tuple(sorted((u, w / norm) for u, w in filled.items()))


def gravity_units(topology: Topology, failure_depth: int = 1, *,
                  mass: Mapping[Node, float] | None = None,
                  service_share: Mapping[str, float] | None = None,
                  management_service: str | None = None,
                  isolated: Iterable[tuple[frozenset[Node], frozenset[Node]]] = (),
                  export_share: float = 0.1,
                  minimum_floor: float = 0.1,
                  criticality_floor: float = 0.02) -> UnitSpace:
    """Build a unit space with gravity-model weights and floors.

    A slice ``(s, d, service)`` weighs in proportion to ``mass[s] * mass[d]`` times
    the share of its service; the default mass of a router is its degree. Export
    units share ``export_share`` of the total in proportion to the mass of their
    prefix. Every unit weighs at least ``minimum_floor`` spread evenly over all
    units, and every slice of the management service at least
    ``criticality_floor`` spread evenly over them. Above these floors a weight is
    proportional to the gravity share, and the weights sum to one.

    Protected units are the slices of the management service, the slices between
    each pair of node groups in ``isolated``, and the catch-all export units.
    """
    nodes = topology.nodes
    if mass is None:
        degree = {n: 0 for n in nodes}
        for u, v in topology.links:
            degree[u] += 1
            degree[v] += 1
        mass = {n: float(max(degree[n], 1)) for n in nodes}
    services = topology.services
    if service_share is None:
        service_share = {s: 1.0 / len(services) for s in services}
    has_exports = bool(topology.neighbours)
    slice_total = 1.0 - export_share if has_exports else 1.0

    pair_mass = fsum(mass[s] * mass[d] for s in nodes for d in nodes if s != d)
    raw: dict[Unit, float] = {}
    for s in nodes:
        for d in nodes:
            if s == d:
                continue
            for service in services:
                raw[("slice", s, d, service)] = (
                    slice_total * service_share[service] * mass[s] * mass[d] / pair_mass)
    prefix_mass = fsum(mass[n] for n in nodes)
    for neighbour, _ in topology.neighbours:
        for prefix in nodes:
            raw[("export", neighbour, prefix)] = (
                export_share * mass[prefix] / prefix_mass / len(topology.neighbours))
        raw[("export", neighbour, CATCH_ALL)] = 0.0

    management = [u for u in raw if u[0] == "slice" and u[3] == management_service]
    lower = {u: minimum_floor / len(raw) for u in raw}
    for u in management:
        lower[u] = max(lower[u], criticality_floor / len(management))
    weights = _fill(lower, raw)

    protected = set(management)
    for group_a, group_b in isolated:
        for a in group_a:
            for b in group_b:
                for service in services:
                    protected.add(("slice", a, b, service))
                    protected.add(("slice", b, a, service))
    protected.update(("export", neighbour, CATCH_ALL) for neighbour, _ in topology.neighbours)
    return UnitSpace(topology, failure_depth, weights, frozenset(protected))


def reweighted(units: UnitSpace, load: Mapping[Unit, float], *,
               largest_decrease: float = 0.5,
               minimum_floor: float = 0.1,
               criticality_floor: float = 0.02,
               critical: Iterable[Unit] | None = None) -> UnitSpace:
    """Build the weight table of the next epoch from measured load.

    ``load`` gives each unit's share of offered load, measured at ingress
    counters (for an export unit, the inbound traffic its route carries). A
    unit's new weight never falls below ``1 - largest_decrease`` times its old
    weight, below ``minimum_floor`` spread evenly over all units, or, for the
    ``critical`` units (by default the protected slices), below
    ``criticality_floor`` spread evenly over them. Above these lower bounds a
    weight is proportional to the unit's load, and the weights sum to one.

    The unit set, the protected set and the failure depth carry over unchanged.
    """
    if not 0.0 <= largest_decrease <= 1.0:
        raise ValueError("largest_decrease is a fraction between 0 and 1")
    old = units.weights
    if critical is None:
        critical = [u for u in old if u[0] == "slice" and u in units.protected]
    critical = set(critical)
    lower = {u: max((1.0 - largest_decrease) * w, minimum_floor / len(old)) for u, w in old.items()}
    for u in critical:
        lower[u] = max(lower[u], criticality_floor / len(critical))
    total = fsum(max(load.get(u, 0.0), 0.0) for u in old)
    share = {u: (max(load.get(u, 0.0), 0.0) / total if total > 0 else old[u]) for u in old}

    weights = _fill(lower, share)
    return UnitSpace(units.topology, units.failure_depth, weights, units.protected)
