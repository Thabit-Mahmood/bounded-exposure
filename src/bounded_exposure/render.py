"""Router configurations for a model state: FRR and nftables for the lab, Cisco IOS for Batfish.

One addressing plan serves both. Router ``i`` owns the site prefix
``10.(i // 256).(i % 256).0/24``, which stands for the traffic it sources and
sinks; link ``j`` uses a /31 out of 172.16.0.0/12; neighbour ``n`` peers over
198.18.n.0/31. A service class is a TCP destination port. Deny rules act on
traffic a router sends out of a core interface, so traffic is never denied at
its destination router, as in the model.
"""

from __future__ import annotations

from functools import cached_property

from .network import Configuration, Node, Topology, link

SITE_INTERFACE = {"frr": "site", "ios": "GigabitEthernet0/0"}
LOCAL_AS = 65000


class Addressing:
    """The addresses, interface names and ports of a lab built from a topology."""

    def __init__(self, topology: Topology) -> None:
        self.topology = topology
        self._node = {node: i for i, node in enumerate(topology.nodes)}
        self._link = {name: j for j, name in enumerate(topology.links)}

    @cached_property
    def peers(self) -> dict[Node, list[Node]]:
        peers: dict[Node, list[Node]] = {node: [] for node in self.topology.nodes}
        for u, v in self.topology.links:
            peers[u].append(v)
            peers[v].append(u)
        return {node: sorted(names) for node, names in peers.items()}

    def site(self, node: Node) -> str:
        i = self._node[node]
        return f"10.{i // 256}.{i % 256}.0"

    def site_address(self, node: Node) -> str:
        return self.site(node)[:-1] + "1"

    def router_id(self, node: Node) -> str:
        i = self._node[node]
        return f"192.168.{i // 256}.{i % 256}"

    def link_address(self, node: Node, peer: Node) -> str:
        """The address of ``node`` on its link to ``peer``."""
        name = link(node, peer)
        j = self._link[name]
        return f"172.{16 + j // 32768}.{j // 128 % 256}.{j % 128 * 2 + (node != name[0])}"

    def owner(self, address: str) -> Node | None:
        """The router that holds a link address."""
        return self._owners.get(address)

    @cached_property
    def _owners(self) -> dict[str, Node]:
        return {self.link_address(u, v): u for u, v in self.topology.arcs}

    def interface(self, node: Node, peer: Node, dialect: str = "frr") -> str:
        position = self.peers[node].index(peer) + 1
        return f"eth{position}" if dialect == "frr" else f"GigabitEthernet0/{position}"

    def port(self, service: str) -> int:
        return 1000 + self.topology.services.index(service)

    def neighbour_addresses(self, neighbour: str) -> tuple[str, str]:
        """The border router's and the neighbour's address on their peering link."""
        n = [name for name, _ in self.topology.neighbours].index(neighbour)
        return f"198.18.{n}.0", f"198.18.{n}.1"

    def neighbour_as(self, neighbour: str) -> int:
        return 65100 + [name for name, _ in self.topology.neighbours].index(neighbour)


def _export_policy(topology: Topology, config: Configuration, node: Node, plan: Addressing,
                   mask: bool) -> list[str]:
    """The BGP section of a border router, in syntax FRR and IOS share."""
    lines: list[str] = []
    mine = [name for name, border in topology.neighbours if border == node]
    if not mine:
        return lines
    prefix = (lambda p: f"{plan.site(p)} 255.255.255.0") if mask else (lambda p: f"{plan.site(p)}/24")
    for name in mine:
        denied = sorted(p for n, p in config.export_denied if n == name and p in topology.nodes)
        for order, p in enumerate(denied):
            lines.append(f"ip prefix-list DENY-{name} seq {5 * order + 5} permit {plan.site(p)}/24")
        if denied:
            lines += [f"route-map EXPORT-{name} deny 10", f" match ip address prefix-list DENY-{name}"]
        tagged = sorted((p, value) for (n, p), value in config.export_attribute
                        if n == name and p in topology.nodes)
        for order, (p, value) in enumerate(tagged):
            lines += [f"ip prefix-list ATTR-{name}-{order} seq 5 permit {plan.site(p)}/24",
                      f"route-map EXPORT-{name} permit {100 + order}",
                      f" match ip address prefix-list ATTR-{name}-{order}", f" set metric {value}"]
        lines.append(f"route-map EXPORT-{name} permit 65000")
    leaks = sorted(p for n, p in config.leaked if n in mine)
    lines.append(f"router bgp {LOCAL_AS}")
    lines.append(f" bgp router-id {plan.router_id(node)}")
    for name in mine:
        lines.append(f" neighbor {plan.neighbour_addresses(name)[1]} remote-as {plan.neighbour_as(name)}")
    lines.append(" address-family ipv4 unicast")
    lines += ["  redistribute ospf" + (" 1" if mask else ""), "  redistribute static",
              f"  network {prefix(node)}" if not mask else f"  network {plan.site(node)} mask 255.255.255.0"]
    for name in mine:
        peer = plan.neighbour_addresses(name)[1]
        lines += [f"  neighbor {peer} activate", f"  neighbor {peer} route-map EXPORT-{name} out"]
    lines.append(" exit-address-family")
    for p in leaks:
        network, _, length = p.partition("/")
        lines.append(f"ip route {network}/{length or 32} Null0" if not mask
                     else f"ip route {network} 255.255.255.0 Null0")
    return lines


def frr_config(topology: Topology, config: Configuration, node: Node, plan: Addressing) -> str:
    """The complete ``frr.conf`` of one lab router."""
    costs, shut = config.costs, config.shutdown
    lines = [f"hostname {node}", "log stdout", "!",
             "interface lo", f" ip address {plan.router_id(node)}/32", "!",
             f"interface {SITE_INTERFACE['frr']}", f" ip address {plan.site_address(node)}/24",
             " ip ospf area 0", " ip ospf passive", "!"]
    for peer in plan.peers[node]:
        lines += [f"interface {plan.interface(node, peer)}",
                  f" ip address {plan.link_address(node, peer)}/31", " ip ospf area 0",
                  " ip ospf network point-to-point", f" ip ospf cost {costs[(node, peer)]}"]
        if (node, peer) in shut or (peer, node) in shut:
            lines.append(" shutdown")
        lines.append("!")
    for name, border in topology.neighbours:
        if border == node:
            position = [n for n, _ in topology.neighbours].index(name)
            lines += [f"interface ext{position}", f" ip address {plan.neighbour_addresses(name)[0]}/31", "!"]
    lines += ["router ospf", f" ospf router-id {plan.router_id(node)}", " maximum-paths 64", "!"]
    for device, destination, hop in sorted(config.static_routes):
        if device == node and destination in topology.nodes and hop in plan.peers[node]:
            lines.append(f"ip route {plan.site(destination)}/24 {plan.link_address(hop, node)}")
    bgp = _export_policy(topology, config, node, plan, mask=False)
    if bgp:
        bgp.insert(bgp.index(f"router bgp {LOCAL_AS}") + 1, " no bgp ebgp-requires-policy")
    return "\n".join(lines + bgp + ["!"]) + "\n"


def _matches(topology: Topology, config: Configuration, node: Node, plan: Addressing):
    """Each deny rule of ``node`` as (source prefix, destination prefix, port), ``None`` for any."""
    for device, source, destination, service in sorted(config.deny_rules, key=repr):
        if device != node or any(n is not None and n not in topology.nodes for n in (source, destination)):
            continue
        if service is not None and service not in topology.services:
            continue
        yield (None if source is None else plan.site(source),
               None if destination is None else plan.site(destination),
               None if service is None else plan.port(service))


def nft_ruleset(topology: Topology, config: Configuration, node: Node, plan: Addressing) -> str:
    """The nftables rules of one lab router, as one atomic replacement of its table."""
    rules = []
    for source, destination, port in _matches(topology, config, node, plan):
        match = "".join([f"ip saddr {source}/24 " if source else "",
                         f"ip daddr {destination}/24 " if destination else "",
                         f"tcp dport {port} " if port else ""])
        rules.append(f'    {match}oifname "eth*" drop')
    body = "\n".join(rules)
    chain = lambda hook: (f"  chain {hook} {{\n    type filter hook {hook} priority 0; policy accept;\n"
                          f"{body}\n  }}\n")
    return ("table inet bounded_exposure\ndelete table inet bounded_exposure\n"
            "table inet bounded_exposure {\n" + chain("forward") + chain("output") + "}\n")


def ios_config(topology: Topology, config: Configuration, node: Node, plan: Addressing) -> str:
    """One router in Cisco IOS syntax, for Batfish."""
    costs, shut = config.costs, config.shutdown
    lines = [f"hostname {node}", "!", "interface Loopback0",
             f" ip address {plan.router_id(node)} 255.255.255.255", "!",
             f"interface {SITE_INTERFACE['ios']}", f" ip address {plan.site_address(node)} 255.255.255.0",
             " ip ospf 1 area 0", " no shutdown", "!"]
    for peer in plan.peers[node]:
        lines += [f"interface {plan.interface(node, peer, 'ios')}",
                  f" ip address {plan.link_address(node, peer)} 255.255.255.254", " ip ospf 1 area 0",
                  " ip ospf network point-to-point", f" ip ospf cost {costs[(node, peer)]}",
                  " ip access-group CORE-OUT out",
                  " shutdown" if (node, peer) in shut or (peer, node) in shut else " no shutdown", "!"]
    for name, border in topology.neighbours:
        if border == node:
            position = [n for n, _ in topology.neighbours].index(name)
            lines += [f"interface GigabitEthernet1/{position}",
                      f" ip address {plan.neighbour_addresses(name)[0]} 255.255.255.254", " no shutdown", "!"]
    lines += ["router ospf 1", f" router-id {plan.router_id(node)}", " maximum-paths 16",
              f" passive-interface {SITE_INTERFACE['ios']}", "!"]
    for device, destination, hop in sorted(config.static_routes):
        if device == node and destination in topology.nodes and hop in plan.peers[node]:
            lines.append(f"ip route {plan.site(destination)} 255.255.255.0 {plan.link_address(hop, node)}")
    lines.append("ip access-list extended CORE-OUT")
    for source, destination, port in _matches(topology, config, node, plan):
        side = lambda prefix: f"{prefix} 0.0.0.255" if prefix else "any"
        lines.append(f" deny {'tcp' if port else 'ip'} {side(source)} {side(destination)}"
                     + (f" eq {port}" if port else ""))
    lines += [" permit ip any any", "!"]
    return "\n".join(lines + _export_policy(topology, config, node, plan, mask=True) + ["!", "end"]) + "\n"


def neighbour_ios_config(topology: Topology, neighbour: str, plan: Addressing) -> str:
    """An external neighbour in Cisco IOS syntax, so Batfish shows what it is told."""
    mine, theirs = plan.neighbour_addresses(neighbour)
    return "\n".join([
        f"hostname {neighbour}", "!", "interface GigabitEthernet0/0",
        f" ip address {theirs} 255.255.255.254", " no shutdown", "!",
        f"router bgp {plan.neighbour_as(neighbour)}", f" bgp router-id {theirs}",
        f" neighbor {mine} remote-as {LOCAL_AS}", " address-family ipv4 unicast",
        f"  neighbor {mine} activate", " exit-address-family", "!", "end"]) + "\n"
