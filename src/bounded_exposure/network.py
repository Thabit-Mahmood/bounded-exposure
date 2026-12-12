"""Network model: topology, device configuration and failure scenarios."""

from __future__ import annotations

from dataclasses import dataclass, replace
from functools import cached_property
from itertools import combinations

Node = str
Arc = tuple[str, str]
Link = tuple[str, str]


def link(u: Node, v: Node) -> Link:
    """Return the canonical name of the undirected link between ``u`` and ``v``."""
    return (u, v) if u <= v else (v, u)


@dataclass(frozen=True)
class Topology:
    """Routers, the links between them, external neighbours and service classes.

    ``neighbours`` maps the name of each external neighbour to the border router
    it attaches to. ``services`` lists the service classes that partition traffic.
    """

    nodes: tuple[Node, ...]
    links: tuple[Link, ...]
    neighbours: tuple[tuple[str, Node], ...] = ()
    services: tuple[str, ...] = ("best-effort",)

    def __post_init__(self) -> None:
        known = set(self.nodes)
        if len(known) != len(self.nodes):
            raise ValueError("node names must be unique")
        canonical = tuple(sorted({link(u, v) for u, v in self.links}))
        for u, v in canonical:
            if u == v or u not in known or v not in known:
                raise ValueError(f"invalid link {(u, v)!r}")
        for name, border in self.neighbours:
            if border not in known:
                raise ValueError(f"neighbour {name!r} attaches to unknown router {border!r}")
        object.__setattr__(self, "links", canonical)

    @cached_property
    def arcs(self) -> tuple[Arc, ...]:
        """Both directions of every link."""
        return tuple(arc for u, v in self.links for arc in ((u, v), (v, u)))

    @cached_property
    def borders(self) -> dict[str, Node]:
        return dict(self.neighbours)

    def failure_scenarios(self, k: int) -> tuple[frozenset[Link], ...]:
        """Every set of at most ``k`` failed links, the empty set first."""
        return tuple(
            frozenset(failed)
            for size in range(k + 1)
            for failed in combinations(self.links, size)
        )


@dataclass(frozen=True)
class Configuration:
    """The configuration of every device, as one immutable and hashable value.

    Each element belongs to exactly one device, so a commit on one device changes
    the elements of that device only:

    * ``cost``: OSPF cost of arc ``(u, v)``, configured on ``u``;
    * ``static_routes``: ``(device, destination, next_hop)``;
    * ``deny_rules``: ``(device, source, destination, service)``, ``None`` matching any;
    * ``shutdown``: ``(device, peer)``, the interface of ``device`` towards ``peer``;
    * ``export_denied``: ``(neighbour, prefix)``, configured on the border router;
    * ``export_attribute``: ``((neighbour, prefix), value)``, a route attribute;
    * ``leaked``: ``(neighbour, prefix)``, a prefix outside the epoch's export set.
    """

    cost: tuple[tuple[Arc, int], ...]
    static_routes: frozenset = frozenset()
    deny_rules: frozenset = frozenset()
    shutdown: frozenset = frozenset()
    export_denied: frozenset = frozenset()
    export_attribute: tuple = ()
    leaked: frozenset = frozenset()

    @classmethod
    def uniform(cls, topology: Topology, cost: int = 1) -> "Configuration":
        """A configuration with the same OSPF cost on every arc and nothing else."""
        return cls(cost=tuple(sorted((arc, int(cost)) for arc in topology.arcs)))

    @cached_property
    def costs(self) -> dict[Arc, int]:
        return dict(self.cost)

    @cached_property
    def attributes(self) -> dict[tuple[str, Node], int]:
        return dict(self.export_attribute)

    def with_cost(self, arc: Arc, value: int) -> "Configuration":
        if int(value) < 1:
            raise ValueError("OSPF costs are positive integers")
        costs = dict(self.cost)
        if arc not in costs:
            raise KeyError(arc)
        costs[arc] = int(value)
        return replace(self, cost=tuple(sorted(costs.items())))

    def with_link_cost(self, u: Node, v: Node, value: int) -> "Configuration":
        """Set the cost of both directions of a link; this spans two devices."""
        return self.with_cost((u, v), value).with_cost((v, u), value)

    def with_static_route(self, device: Node, destination: Node, next_hop: Node) -> "Configuration":
        return replace(self, static_routes=self.static_routes | {(device, destination, next_hop)})

    def without_static_route(self, device: Node, destination: Node, next_hop: Node) -> "Configuration":
        return replace(self, static_routes=self.static_routes - {(device, destination, next_hop)})

    def with_deny(self, device: Node, source: Node | None, destination: Node | None,
                  service: str | None) -> "Configuration":
        return replace(self, deny_rules=self.deny_rules | {(device, source, destination, service)})

    def without_deny(self, device: Node, source: Node | None, destination: Node | None,
                     service: str | None) -> "Configuration":
        return replace(self, deny_rules=self.deny_rules - {(device, source, destination, service)})

    def with_shutdown(self, device: Node, peer: Node, down: bool = True) -> "Configuration":
        entry = {(device, peer)}
        return replace(self, shutdown=self.shutdown | entry if down else self.shutdown - entry)

    def with_export(self, neighbour: str, prefix: Node, advertise: bool = True,
                    attribute: int | None = None) -> "Configuration":
        entry = {(neighbour, prefix)}
        denied = self.export_denied - entry if advertise else self.export_denied | entry
        attributes = dict(self.export_attribute)
        if attribute is None:
            attributes.pop((neighbour, prefix), None)
        else:
            attributes[(neighbour, prefix)] = int(attribute)
        return replace(self, export_denied=denied, export_attribute=tuple(sorted(attributes.items())))

    def with_leak(self, neighbour: str, prefix: str, leak: bool = True) -> "Configuration":
        entry = {(neighbour, prefix)}
        return replace(self, leaked=self.leaked | entry if leak else self.leaked - entry)

    def rebased(self, old: "Configuration", new: "Configuration") -> "Configuration":
        """Apply to ``self`` the difference that turns ``old`` into ``new``."""
        def move(mine: frozenset, before: frozenset, after: frozenset) -> frozenset:
            return (mine - (before - after)) | (after - before)

        costs = dict(self.cost)
        costs.update(dict(set(new.cost) - set(old.cost)))
        attributes = dict(self.export_attribute)
        for key in set(old.attributes) - set(new.attributes):
            attributes.pop(key, None)
        attributes.update(dict(set(new.export_attribute) - set(old.export_attribute)))
        return replace(
            self,
            cost=tuple(sorted(costs.items())),
            static_routes=move(self.static_routes, old.static_routes, new.static_routes),
            deny_rules=move(self.deny_rules, old.deny_rules, new.deny_rules),
            shutdown=move(self.shutdown, old.shutdown, new.shutdown),
            export_denied=move(self.export_denied, old.export_denied, new.export_denied),
            export_attribute=tuple(sorted(attributes.items())),
            leaked=move(self.leaked, old.leaked, new.leaked),
        )

    def device_part(self, device: Node, topology: Topology) -> tuple:
        """The elements of the configuration that live on ``device``."""
        borders = topology.borders
        return (
            tuple(entry for entry in self.cost if entry[0][0] == device),
            frozenset(rule for rule in self.static_routes if rule[0] == device),
            frozenset(rule for rule in self.deny_rules if rule[0] == device),
            frozenset(entry for entry in self.shutdown if entry[0] == device),
            frozenset(entry for entry in self.export_denied if borders.get(entry[0]) == device),
            tuple(entry for entry in self.export_attribute if borders.get(entry[0][0]) == device),
            frozenset(entry for entry in self.leaked if borders.get(entry[0]) == device),
        )

    @classmethod
    def assemble(cls, parts) -> "Configuration":
        """The configuration of a network whose devices hold ``parts``, one part each."""
        parts = list(parts)
        return cls(
            cost=tuple(sorted(entry for part in parts for entry in part[0])),
            static_routes=frozenset().union(*(part[1] for part in parts)),
            deny_rules=frozenset().union(*(part[2] for part in parts)),
            shutdown=frozenset().union(*(part[3] for part in parts)),
            export_denied=frozenset().union(*(part[4] for part in parts)),
            export_attribute=tuple(sorted(entry for part in parts for entry in part[5])),
            leaked=frozenset().union(*(part[6] for part in parts)),
        )

    def devices_differing(self, other: "Configuration", topology: Topology) -> frozenset[Node]:
        """The devices whose configuration differs between ``self`` and ``other``."""
        devices = {arc[0] for arc, _ in set(self.cost) ^ set(other.cost)}
        devices |= {rule[0] for rule in self.static_routes ^ other.static_routes}
        devices |= {rule[0] for rule in self.deny_rules ^ other.deny_rules}
        devices |= {entry[0] for entry in self.shutdown ^ other.shutdown}
        borders = topology.borders
        devices |= {borders[n] for n, _ in self.export_denied ^ other.export_denied}
        devices |= {borders[n] for (n, _), _ in set(self.export_attribute) ^ set(other.export_attribute)}
        devices |= {borders[n] for n, _ in self.leaked ^ other.leaked}
        return frozenset(devices)
