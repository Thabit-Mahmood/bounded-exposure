"""Array-based meter: the distance of :class:`Meter`, computed with NumPy and SciPy.

The reference engine in :mod:`bounded_exposure.forwarding` builds the behaviour
of every unit as a Python object. This module answers the same questions (which
units differ, how much they weigh, whether a protected outcome differs) from
next-hop tables held as boolean arrays, which makes networks of hundreds of
routers practical. The two agree unit for unit; the test suite checks this on
random configurations.

Two facts carry the method. First, the behaviour of a slice is determined by
the action of each router it reaches (deliver, deny, drop, or forward to a set
of next hops), so a slice differs between two states exactly when it reaches a
router whose action differs. Second, failing a link that no shortest path and
no usable static route uses leaves every next-hop table unchanged, so a failure
scenario that contains such a link repeats a smaller scenario and is skipped.

Requires the ``fast`` extra: ``pip install bounded-exposure[fast]``.
"""

from __future__ import annotations

from collections import OrderedDict, defaultdict
from typing import Iterable, Iterator

import numpy as np
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import dijkstra

from .forwarding import CATCH_ALL, NO_FAILURE, Unit
from .network import Configuration, Link, link
from .units import UnitSpace

DELIVERED, DENIED, DROPPED, LOOP = range(4)


class _Compiled:
    """The scenario-independent arrays of one configuration."""

    __slots__ = ("config", "routing", "cost", "open", "static", "export_denied")

    def __init__(self, meter: "FastMeter", config: Configuration) -> None:
        index, arc_index = meter._index, meter._arc_index
        self.config = config
        self.routing = (config.cost, config.static_routes, config.shutdown)
        costs = config.costs
        self.cost = np.array([costs[arc] for arc in meter._arcs], dtype=float)
        if (self.cost < 1).any():
            raise ValueError("OSPF costs are positive integers")
        shut = config.shutdown
        self.open = np.array([(u, v) not in shut and (v, u) not in shut for u, v in meter._arcs],
                             dtype=bool)
        static: dict[tuple[int, int], list[int]] = defaultdict(list)
        for device, destination, hop in config.static_routes:
            if device != destination and destination in index and (device, hop) in arc_index:
                static[(index[device], index[destination])].append(arc_index[(device, hop)])
        self.static = dict(static)
        self.export_denied = np.zeros((len(meter._neighbours), len(index)), dtype=bool)
        for position, (neighbour, _) in enumerate(meter._neighbours):
            for prefix in index:
                self.export_denied[position, index[prefix]] = (neighbour, prefix) in config.export_denied


class _Plane:
    """The next-hop tables of one routing configuration under one failure scenario."""

    __slots__ = ("packed", "used", "border_reach", "static_columns", "nbytes")

    def __init__(self, hops: np.ndarray, used: np.ndarray, border_reach: np.ndarray,
                 static_columns: frozenset[int]) -> None:
        self.packed = np.packbits(hops, axis=1)
        self.used = used
        self.border_reach = border_reach
        self.static_columns = static_columns
        self.nbytes = self.packed.nbytes + used.nbytes + border_reach.nbytes


class FastMeter:
    """Exact joint meter with the interface of :class:`Meter`, on arrays.

    ``cache_bytes`` bounds the memory spent on remembered next-hop tables.
    """

    def __init__(self, units: UnitSpace, cache_bytes: int = 256 * 2**20) -> None:
        topology = units.topology
        self._nodes = topology.nodes
        self._index = index = {node: i for i, node in enumerate(topology.nodes)}
        size = len(index)
        self._arcs = sorted(topology.arcs, key=lambda arc: (index[arc[0]], index[arc[1]]))
        self._arc_index = {arc: i for i, arc in enumerate(self._arcs)}
        self._src = np.array([index[u] for u, _ in self._arcs], dtype=np.intp)
        self._dst = np.array([index[v] for _, v in self._arcs], dtype=np.intp)
        degree = np.bincount(self._src, minlength=size)
        self._with_arcs = np.flatnonzero(degree)
        self._starts = (np.cumsum(degree) - degree)[self._with_arcs]
        self._from = [np.flatnonzero(self._src == i) for i in range(size)]
        self._link_index = {name: i for i, name in enumerate(topology.links)}
        self._arc_link = np.array([self._link_index[link(u, v)] for u, v in self._arcs], dtype=np.intp)
        self._neighbours = topology.neighbours
        self._services = topology.services
        self._cache_bytes = cache_bytes
        self._compiled: OrderedDict[Configuration, _Compiled] = OrderedDict()
        self._planes: OrderedDict[tuple, _Plane] = OrderedDict()
        self._plane_bytes = 0
        self._denies: OrderedDict[frozenset, tuple] = OrderedDict()
        self._distances: OrderedDict[tuple, float] = OrderedDict()
        self._touched: OrderedDict[tuple, bool] = OrderedDict()
        self._bounds: OrderedDict[tuple, float] = OrderedDict()
        self._install(units)

    def _install(self, units: UnitSpace) -> None:
        index, size = self._index, len(self._index)
        self.units = units
        weights, protected = units.weights, units.protected
        self._slice_weight = {s: np.zeros((size, size)) for s in self._services}
        self._slice_protected = {s: np.zeros((size, size), dtype=bool) for s in self._services}
        self._export_weight = np.zeros((len(self._neighbours), size + 1))
        self._export_protected = np.zeros((len(self._neighbours), size + 1), dtype=bool)
        positions = {name: i for i, (name, _) in enumerate(self._neighbours)}
        for unit, weight in weights.items():
            if unit[0] == "slice":
                _, source, destination, service = unit
                self._slice_weight[service][index[source], index[destination]] = weight
                self._slice_protected[service][index[source], index[destination]] = unit in protected
            else:
                _, neighbour, prefix = unit
                column = size if prefix == CATCH_ALL else index[prefix]
                self._export_weight[positions[neighbour], column] = weight
                self._export_protected[positions[neighbour], column] = unit in protected
        self._distances.clear()
        self._touched.clear()
        self._bounds.clear()

    def install(self, units: UnitSpace) -> None:
        """Adopt the weights and the protected set of a new epoch."""
        if units.topology != self.units.topology or units.failure_depth != self.units.failure_depth:
            raise ValueError("an epoch keeps the topology and the failure depth")
        self._install(units)

    # ------------------------------------------------------------------ queries

    def changed(self, a: Configuration, b: Configuration, failed: frozenset[Link]) -> frozenset[Unit]:
        """The units whose behaviour differs between ``a`` and ``b`` in one scenario."""
        if a == b:
            return frozenset()
        first, second = self._compile(a), self._compile(b)
        slices, exports, _ = self._differ(first, second, self._plane(first, failed),
                                          self._plane(second, failed), False)
        return self._as_units(slices, exports)

    def changed_anywhere(self, a: Configuration, b: Configuration) -> frozenset[Unit]:
        """The units whose behaviour differs in at least one scenario."""
        units: set[Unit] = set()
        if a != b:
            first, second = self._compile(a), self._compile(b)
            for _, plane_a, plane_b in self._scenarios(first, second):
                units |= self._as_units(*self._differ(first, second, plane_a, plane_b, False)[:2])
        return frozenset(units)

    def distance(self, a: Configuration, b: Configuration) -> float:
        """The behavioural distance: the worst scenario's weight of changed units."""
        if a == b:
            return 0.0
        known = self._distances.get((a, b), self._distances.get((b, a)))
        if known is not None:
            return known
        first, second = self._compile(a), self._compile(b)
        worst = max(
            self._weigh(*self._differ(first, second, plane_a, plane_b, False)[:2])
            for _, plane_a, plane_b in self._scenarios(first, second))
        self._distances[(a, b)] = worst
        if len(self._distances) > 65536:
            self._distances.popitem(last=False)
        return worst

    def outcome_changed(self, a: Configuration, b: Configuration, failed: frozenset[Link]) -> frozenset[Unit]:
        """The units whose outcome differs between ``a`` and ``b`` in one scenario."""
        if a == b:
            return frozenset()
        first, second = self._compile(a), self._compile(b)
        outcomes: dict[str, np.ndarray] = {}
        _, exports, _ = self._differ(first, second, self._plane(first, failed),
                                     self._plane(second, failed), False, outcomes)
        return self._as_units(outcomes, exports)

    def outcome_distance(self, a: Configuration, b: Configuration) -> float:
        """The worst scenario's weight of the units whose outcome differs."""
        if a == b:
            return 0.0
        first, second = self._compile(a), self._compile(b)
        worst = 0.0
        for _, plane_a, plane_b in self._scenarios(first, second):
            outcomes: dict[str, np.ndarray] = {}
            _, exports, _ = self._differ(first, second, plane_a, plane_b, False, outcomes)
            worst = max(worst, self._weigh(outcomes, exports))
        return worst

    def distance_to_set(self, a: Configuration, states: Iterable[Configuration]) -> float:
        """The distance from ``a`` to the nearest member of ``states``.

        The weight changed with no link failed is a lower bound on the distance,
        so candidates are tried in the order of that bound and the search stops
        once the bound reaches the best distance found.
        """
        states = list(states)
        if a in states:
            return 0.0
        first = self._compile(a)
        bounds = []
        for position, state in enumerate(states):
            bound = self._bounds.get((a, state))
            if bound is None:
                second = self._compile(state)
                slices, exports, _ = self._differ(first, second, self._plane(first, NO_FAILURE),
                                                  self._plane(second, NO_FAILURE), False)
                bound = self._bounds[(a, state)] = self._weigh(slices, exports)
                if len(self._bounds) > 262144:
                    self._bounds.popitem(last=False)
            bounds.append((bound, position))
        best = float("inf")
        for bound, position in sorted(bounds):
            if bound >= best:
                break
            best = min(best, self.distance(a, states[position]))
        return best

    def touches_protected(self, a: Configuration, b: Configuration) -> bool:
        """Whether the outcome of a protected unit differs in at least one scenario."""
        if a == b:
            return False
        known = self._touched.get((a, b), self._touched.get((b, a)))
        if known is not None:
            return known
        first, second = self._compile(a), self._compile(b)
        local = self._local_difference(first, second)
        if local is not None and not (local[1] & self._export_protected).any() and not any(
                (local[0][s] & self._slice_protected[s]).any() for s in self._services):
            touched = False
        else:
            touched = any(self._differ(first, second, plane_a, plane_b, True)[2]
                          for _, plane_a, plane_b in self._scenarios(first, second))
        self._touched[(a, b)] = touched
        if len(self._touched) > 65536:
            self._touched.popitem(last=False)
        return touched

    def distinct_scenarios(self, a: Configuration, b: Configuration) -> int:
        """How many failure scenarios a comparison of ``a`` and ``b`` has to evaluate."""
        return sum(1 for _ in self._scenarios(self._compile(a), self._compile(b)))

    # ---------------------------------------------------------------- internals

    def _compile(self, config: Configuration) -> _Compiled:
        compiled = self._compiled.get(config)
        if compiled is None:
            compiled = self._compiled[config] = _Compiled(self, config)
            if len(self._compiled) > 4096:
                self._compiled.popitem(last=False)
        return compiled

    def _deny(self, compiled: _Compiled, service: str) -> tuple:
        """Deny rules that apply to ``service``, as arrays.

        Returns the key of the rule set, ``general[u, d]`` (any source denied at
        ``u`` towards ``d``), ``ingress[s, d]`` (the slice denied at its own
        source by a rule naming that source) and, for each source named by a
        rule on another device, ``transit[s][u, d]`` (that source denied at
        ``u`` towards ``d``).
        """
        index, size = self._index, len(self._index)
        key = frozenset((device, source, destination)
                        for device, source, destination, rule_service in compiled.config.deny_rules
                        if rule_service is None or rule_service == service)
        entry = self._denies.get(key)
        if entry is None:
            general = np.zeros((size, size), dtype=bool)
            ingress = np.zeros((size, size), dtype=bool)
            transit: dict[int, np.ndarray] = {}
            for device, source, destination in key:
                if device not in index or (destination is not None and destination not in index):
                    continue
                columns = slice(None) if destination is None else index[destination]
                if source is None:
                    general[index[device], columns] = True
                elif source == device:
                    ingress[index[device], columns] = True
                elif source in index:
                    mask = transit.setdefault(index[source], np.zeros((size, size), dtype=bool))
                    mask[index[device], columns] = True
            for mask in (general, ingress, *transit.values()):
                np.fill_diagonal(mask, False)
            entry = self._denies[key] = (key, general, ingress, transit)
            if len(self._denies) > 1024:
                self._denies.popitem(last=False)
        return entry

    def _plane(self, compiled: _Compiled, failed: frozenset[Link]) -> _Plane:
        key = (compiled.routing, failed)
        plane = self._planes.get(key)
        if plane is not None:
            self._planes.move_to_end(key)
            return plane
        size, src, dst, cost = len(self._index), self._src, self._dst, compiled.cost
        usable = compiled.open.copy()
        for name in failed:
            position = self._link_index.get(name)
            if position is not None:
                usable[self._arc_link == position] = False
        live = np.flatnonzero(usable)
        graph = csr_matrix((cost[live], (dst[live], src[live])), shape=(size, size))
        to = dijkstra(graph, directed=True).T
        hops = np.zeros((len(src), size), dtype=bool)
        hops[live] = ((cost[live, None] + to[dst[live]] == to[src[live]])
                      & np.isfinite(to[src[live]]))
        hops[np.arange(len(src)), src] = False
        used_arcs = hops.any(axis=1)
        static_columns = set()
        for (device, destination), arcs in compiled.static.items():
            chosen = [arc for arc in arcs if usable[arc]]
            if chosen:
                hops[self._from[device], destination] = False
                hops[chosen, destination] = True
                used_arcs[chosen] = True
                static_columns.add(destination)
        used = np.zeros(len(self._link_index), dtype=bool)
        used[self._arc_link[used_arcs]] = True
        border_reach = np.zeros((len(self._neighbours), size), dtype=bool)
        for position, (_, border) in enumerate(self._neighbours):
            at = self._index[border]
            border_reach[position] = hops[self._from[at]].any(axis=0)
            border_reach[position, at] = True
        plane = _Plane(hops, used, border_reach, frozenset(static_columns))
        self._planes[key] = plane
        self._plane_bytes += plane.nbytes
        while self._plane_bytes > self._cache_bytes and len(self._planes) > 1:
            _, dropped = self._planes.popitem(last=False)
            self._plane_bytes -= dropped.nbytes
        return plane

    def _scenarios(self, first: _Compiled, second: _Compiled) -> Iterator[tuple]:
        """Yield each scenario that is not a repeat of a smaller one, with its tables."""
        depth = self.units.failure_depth
        used: dict[frozenset, np.ndarray] = {}
        for failed in self.units.scenarios:
            parent = next((failed - {name} for name in failed
                           if not used[failed - {name}][self._link_index[name]]), None)
            if parent is not None:
                if len(failed) < depth:
                    used[failed] = used[parent]
                continue
            plane_a = self._plane(first, failed)
            plane_b = plane_a if first.routing == second.routing else self._plane(second, failed)
            if len(failed) < depth:
                used[failed] = plane_a.used | plane_b.used
            yield failed, plane_a, plane_b

    def _any_by_source(self, per_arc: np.ndarray) -> np.ndarray:
        """Reduce a per-arc array to per-router: true where any arc leaving it is true."""
        result = np.zeros((len(self._index), per_arc.shape[1]), dtype=bool)
        if len(self._starts):
            result[self._with_arcs] = np.logical_or.reduceat(per_arc, self._starts, axis=0)
        return result

    def _reach(self, seed: np.ndarray, forwarding: np.ndarray) -> np.ndarray:
        """Routers from which forwarding leads to a seeded router, per column."""
        reached = seed
        while True:
            grown = reached | self._any_by_source(forwarding & reached[self._dst])
            if np.array_equal(grown, reached):
                return reached
            reached = grown

    def _unpack(self, plane: _Plane) -> np.ndarray:
        return np.unpackbits(plane.packed, axis=1, count=len(self._index)).view(bool)

    def _kinds(self, hops: np.ndarray, plane: _Plane, general: np.ndarray, ingress: np.ndarray,
               columns: np.ndarray) -> np.ndarray:
        """Outcome kinds of every slice towards ``columns``: ``kinds[kind, source, column]``."""
        size = len(self._index)
        towards = hops[:, columns]
        denied_here = general[:, columns]
        forwarding = towards & ~denied_here[self._src]
        arrival = np.arange(size)[:, None] == columns[None, :]
        stranded = ~denied_here & ~arrival & ~self._any_by_source(towards)
        kinds = np.zeros((4, size, len(columns)), dtype=bool)
        kinds[DELIVERED] = self._reach(arrival, forwarding)
        kinds[DENIED] = self._reach(denied_here, forwarding)
        kinds[DROPPED] = self._reach(stranded, forwarding)
        looping = np.flatnonzero([int(c) in plane.static_columns for c in columns])
        if len(looping):
            part = forwarding[:, looping]
            alive = np.ones((size, len(looping)), dtype=bool)
            while True:
                kept = self._any_by_source(part & alive[self._dst])
                if np.array_equal(kept, alive):
                    break
                alive = kept
            kinds[LOOP][:, looping] = alive
        at_source = denied_here | ingress[:, columns]
        kinds[:, at_source] = False
        kinds[DENIED][at_source] = True
        return kinds

    def _changed(self, hops_a: np.ndarray, stop_a: np.ndarray, entry_a: np.ndarray,
                 stop_b: np.ndarray, entry_b: np.ndarray, hop_change: np.ndarray) -> np.ndarray:
        """The slices that differ, given where each state stops traffic.

        ``stop[u, d]`` says a state denies traffic towards ``d`` at router ``u``;
        ``entry[s, d]`` says it denies the slice at its own source.
        """
        size = len(self._index)
        action_change = (stop_a ^ stop_b) | (~stop_a & hop_change)
        columns = np.flatnonzero(action_change.any(axis=0))
        downstream = np.zeros((size, size), dtype=bool)
        if len(columns):
            forwarding = hops_a[:, columns] & ~stop_a[:, columns][self._src]
            downstream[:, columns] = self._reach(action_change[:, columns], forwarding)
        halted_a, halted_b = stop_a | entry_a, stop_b | entry_b
        changed = np.where(halted_a | halted_b, halted_a ^ halted_b, downstream)
        np.fill_diagonal(changed, False)
        return changed

    def _outcome_change(self, hops_a: np.ndarray, hops_b: np.ndarray, plane_a: _Plane, plane_b: _Plane,
                        routed_a: np.ndarray, routed_b: np.ndarray, stop_a: np.ndarray,
                        entry_a: np.ndarray, stop_b: np.ndarray, entry_b: np.ndarray,
                        doubtful: np.ndarray) -> np.ndarray:
        """The slices among ``doubtful`` whose outcome differs, as ``mask[source, destination]``."""
        if not (stop_a.any() or stop_b.any() or plane_a.static_columns or plane_b.static_columns):
            # Without transit deny rules or static routes a slice is dropped
            # where its source has no route, denied where a rule stops it at
            # its source, and delivered otherwise.
            outcome_a = np.where(routed_a, np.where(entry_a, DENIED, DELIVERED), DROPPED)
            outcome_b = np.where(routed_b, np.where(entry_b, DENIED, DELIVERED), DROPPED)
            return (outcome_a != outcome_b) & doubtful
        columns = np.flatnonzero(doubtful.any(axis=0))
        differ = (self._kinds(hops_a, plane_a, stop_a, entry_a, columns)
                  != self._kinds(hops_b, plane_b, stop_b, entry_b, columns)).any(axis=0)
        changed = np.zeros_like(doubtful)
        changed[:, columns] = differ & doubtful[:, columns]
        return changed

    def _differ(self, first: _Compiled, second: _Compiled, plane_a: _Plane, plane_b: _Plane,
                want_protected: bool, outcomes: dict | None = None) -> tuple[dict, np.ndarray, bool]:
        """Compare two states in one scenario.

        Returns the changed slices per service as ``mask[source, destination]``,
        the changed export units as ``mask[neighbour, prefix]`` with the
        catch-all unit in the last column, and whether a protected outcome
        differs (computed only when ``want_protected``). When ``outcomes`` is
        given, it receives per service the slices whose outcome differs.
        """
        size = len(self._index)
        hops_a = self._unpack(plane_a)
        hops_b = hops_a if plane_b is plane_a else self._unpack(plane_b)
        hop_change = (np.zeros((size, size), dtype=bool) if hops_b is hops_a
                      else self._any_by_source(hops_a ^ hops_b))
        routed_a = self._any_by_source(hops_a)
        routed_b = routed_a if hops_b is hops_a else self._any_by_source(hops_b)
        exports = self._export_difference(first, second, plane_a, plane_b)
        touched = want_protected and bool((exports & self._export_protected).any())
        slices: dict[str, np.ndarray] = {}
        done: dict[tuple, list] = {}
        for service in self._services:
            key_a, general_a, ingress_a, transit_a = self._deny(first, service)
            key_b, general_b, ingress_b, transit_b = self._deny(second, service)
            if (key_a, key_b) not in done:
                # The slices of a source that a transit rule names see that rule
                # as one more general rule, so they are compared separately.
                # A deny rule acts only where the router has a route.
                special = sorted(set(transit_a) | set(transit_b))
                ordinary = np.ones(size, dtype=bool)
                ordinary[special] = False
                parts = []
                for source in [None, *special]:
                    extra_a = transit_a.get(source, False) if source is not None else False
                    extra_b = transit_b.get(source, False) if source is not None else False
                    stop_a, stop_b = (general_a | extra_a) & routed_a, (general_b | extra_b) & routed_b
                    own = ordinary if source is None else np.arange(size) == source
                    parts.append((own, stop_a, ingress_a & routed_a, stop_b, ingress_b & routed_b,
                                  self._changed(hops_a, stop_a, ingress_a & routed_a, stop_b,
                                                ingress_b & routed_b, hop_change)))
                done[(key_a, key_b)] = parts
            parts = done[(key_a, key_b)]
            changed = np.zeros((size, size), dtype=bool)
            for own, *_, part in parts:
                changed[own] = part[own]
            slices[service] = changed
            if outcomes is not None:
                differing = np.zeros((size, size), dtype=bool)
                for own, stop_a, entry_a, stop_b, entry_b, part in parts:
                    doubtful = part & own[:, None]
                    if doubtful.any():
                        differing |= self._outcome_change(hops_a, hops_b, plane_a, plane_b, routed_a, routed_b,
                                                          stop_a, entry_a, stop_b, entry_b, doubtful)
                outcomes[service] = differing
            if not want_protected or touched:
                continue
            for own, stop_a, entry_a, stop_b, entry_b, part in parts:
                doubtful = part & self._slice_protected[service] & own[:, None]
                if doubtful.any() and self._outcome_change(
                        hops_a, hops_b, plane_a, plane_b, routed_a, routed_b,
                        stop_a, entry_a, stop_b, entry_b, doubtful).any():
                    touched = True
                    break
        return slices, exports, touched

    def _export_difference(self, first: _Compiled, second: _Compiled,
                           plane_a: _Plane, plane_b: _Plane) -> np.ndarray:
        size = len(self._index)
        exports = np.zeros((len(self._neighbours), size + 1), dtype=bool)
        if not self._neighbours:
            return exports
        advertised_a = plane_a.border_reach & ~first.export_denied
        advertised_b = plane_b.border_reach & ~second.export_denied
        exports[:, :size] = advertised_a ^ advertised_b
        attributes_a, attributes_b = first.config.attributes, second.config.attributes
        leaked_a, leaked_b = first.config.leaked, second.config.leaked
        for position, (neighbour, _) in enumerate(self._neighbours):
            for (name, prefix) in set(attributes_a) | set(attributes_b):
                if (name == neighbour and prefix in self._index
                        and attributes_a.get((name, prefix)) != attributes_b.get((name, prefix))
                        and advertised_a[position, self._index[prefix]]
                        and advertised_b[position, self._index[prefix]]):
                    exports[position, self._index[prefix]] = True
            exports[position, size] = (
                {p for n, p in leaked_a if n == neighbour} != {p for n, p in leaked_b if n == neighbour})
        return exports

    def _local_difference(self, first: _Compiled, second: _Compiled):
        """Every unit that can differ in some scenario, when that set is small, else ``None``.

        The set is known without routing when the two states route alike,
        advertise alike and differ only in deny rules that stop a slice at its
        own source. A unit outside it differs in no scenario.
        """
        a, b = first.config, second.config
        if (first.routing != second.routing or a.export_denied != b.export_denied
                or a.export_attribute != b.export_attribute):
            return None
        size = len(self._index)
        slices = {}
        for service in self._services:
            _, general_a, ingress_a, transit_a = self._deny(first, service)
            _, general_b, ingress_b, transit_b = self._deny(second, service)
            if transit_a or transit_b or not np.array_equal(general_a, general_b):
                return None
            slices[service] = ~general_a & (ingress_a ^ ingress_b)
        exports = np.zeros((len(self._neighbours), size + 1), dtype=bool)
        for position, (neighbour, _) in enumerate(self._neighbours):
            exports[position, size] = (
                {p for n, p in a.leaked if n == neighbour} != {p for n, p in b.leaked if n == neighbour})
        return slices, exports

    def _weigh(self, slices: dict, exports: np.ndarray) -> float:
        total = float((self._export_weight * exports).sum())
        for service, mask in slices.items():
            total += float(self._slice_weight[service][mask].sum())
        return total

    def _as_units(self, slices: dict, exports: np.ndarray) -> frozenset[Unit]:
        nodes, size = self._nodes, len(self._index)
        units: set[Unit] = set()
        for service, mask in slices.items():
            for s, d in zip(*np.nonzero(mask)):
                units.add(("slice", nodes[s], nodes[d], service))
        for position, column in zip(*np.nonzero(exports)):
            prefix = CATCH_ALL if column == size else nodes[column]
            units.add(("export", self._neighbours[position][0], prefix))
        return frozenset(units)
