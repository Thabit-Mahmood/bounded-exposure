"""Behavioural distance between two network states, and its sound meters.

The distance between configurations ``a`` and ``b`` is the largest, over all
failure scenarios with at most ``k`` failed links, of the total weight of the
units whose behaviour differs. It is a pseudometric: non-negative, symmetric,
zero between equal states, and it obeys the triangle inequality.
"""

from __future__ import annotations

from typing import Callable, Iterable, Mapping

from .forwarding import CATCH_ALL, Behaviour, Unit, data_plane, outcome
from .network import Configuration, Link, Topology
from .units import UnitSpace

Engine = Callable[[Topology, Configuration, frozenset], Mapping[Unit, Behaviour]]


class Meter:
    """Exact joint meter: compares whole states, never individual changes."""

    def __init__(self, units: UnitSpace, engine: Engine = data_plane) -> None:
        self.units = units
        self._engine = engine

    def install(self, units: UnitSpace) -> None:
        """Adopt the weights and the protected set of a new epoch."""
        if units.topology != self.units.topology or units.failure_depth != self.units.failure_depth:
            raise ValueError("an epoch keeps the topology and the failure depth")
        self.units = units

    def behaviour(self, config: Configuration, failed: frozenset[Link]) -> Mapping[Unit, Behaviour]:
        return self._engine(self.units.topology, config, failed)

    def changed(self, a: Configuration, b: Configuration, failed: frozenset[Link]) -> frozenset[Unit]:
        """The units whose behaviour differs between ``a`` and ``b`` in one scenario."""
        if a == b:
            return frozenset()
        before, after = self.behaviour(a, failed), self.behaviour(b, failed)
        return frozenset(u for u, value in before.items() if after[u] != value)

    def changed_anywhere(self, a: Configuration, b: Configuration) -> frozenset[Unit]:
        """The units whose behaviour differs in at least one scenario."""
        units: set[Unit] = set()
        for failed in self.units.scenarios:
            units |= self.changed(a, b, failed)
        return frozenset(units)

    def distance(self, a: Configuration, b: Configuration) -> float:
        """The behavioural distance: the worst scenario's weight of changed units."""
        if a == b:
            return 0.0
        return max(self.units.weight_of(self.changed(a, b, failed)) for failed in self.units.scenarios)

    def distance_to_set(self, a: Configuration, states: Iterable[Configuration]) -> float:
        """The distance from ``a`` to the nearest member of ``states``."""
        return min(self.distance(a, state) for state in states)

    def outcome_changed(self, a: Configuration, b: Configuration, failed: frozenset[Link]) -> frozenset[Unit]:
        """The units whose outcome differs between ``a`` and ``b`` in one scenario."""
        if a == b:
            return frozenset()
        before, after = self.behaviour(a, failed), self.behaviour(b, failed)
        return frozenset(u for u, value in before.items() if outcome(u, after[u]) != outcome(u, value))

    def outcome_distance(self, a: Configuration, b: Configuration) -> float:
        """The worst scenario's weight of the units whose outcome differs.

        A slice that is only rerouted keeps its outcome, so this is never more
        than the behavioural distance. It measures harm: traffic that is
        delivered, denied, dropped or looping where it was not before.
        """
        if a == b:
            return 0.0
        return max(self.units.weight_of(self.outcome_changed(a, b, failed)) for failed in self.units.scenarios)

    def touches_protected(self, a: Configuration, b: Configuration) -> bool:
        """Whether the outcome of a protected unit differs in at least one scenario."""
        if a == b:
            return False
        for failed in self.units.scenarios:
            before, after = self.behaviour(a, failed), self.behaviour(b, failed)
            if any(outcome(u, before[u]) != outcome(u, after[u]) for u in self.units.protected):
                return True
        return False


def footprint(units: UnitSpace, a: Configuration, b: Configuration) -> frozenset[Unit]:
    """A sound over-estimate of the changed units, computed without routing.

    Local differences have local footprints, whatever links fail: a deny rule
    can change only the slices it matches; a static route only the slices and
    the exports of its destination; an export policy entry only its own export
    unit; a leaked prefix only the catch-all unit of its neighbour. A
    difference in OSPF costs or interface state is charged the whole unit
    space, which sends the decision to the exact meter.
    """
    if a.cost != b.cost or a.shutdown != b.shutdown:
        return frozenset(units.weights)
    rules = a.deny_rules ^ b.deny_rules
    destinations = {destination for _, destination, _ in a.static_routes ^ b.static_routes}
    exports = a.export_denied ^ b.export_denied
    exports |= {key for key, _ in set(a.export_attribute) ^ set(b.export_attribute)}
    leaking = {neighbour for neighbour, _ in a.leaked ^ b.leaked}

    def affected(u: Unit) -> bool:
        if u[0] == "slice":
            return u[2] in destinations or any(
                (s is None or s == u[1]) and (d is None or d == u[2]) and (c is None or c == u[3])
                for _, s, d, c in rules)
        if u[2] == CATCH_ALL:
            return u[1] in leaking
        return u[2] in destinations or (u[1], u[2]) in exports

    return frozenset(u for u in units.weights if affected(u))


def footprint_distance(units: UnitSpace, a: Configuration, b: Configuration) -> float:
    """The weight of the footprint: never less than the exact distance."""
    return min(1.0, units.weight_of(footprint(units, a, b)))
