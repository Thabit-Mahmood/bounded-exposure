import ipaddress

from bounded_exposure import Configuration
from bounded_exposure.netconf import part_from_xml, part_to_xml
from bounded_exposure.render import Addressing, frr_config, ios_config, nft_ruleset
from bounded_exposure.topologies import grid

import xml.etree.ElementTree as ElementTree


def test_every_address_is_unique_and_each_link_is_one_subnet():
    topology = grid(6, 6, neighbours=(("peer", "r0_0"),))
    plan = Addressing(topology)
    seen = set()
    for u, v in topology.links:
        a, b = ipaddress.ip_address(plan.link_address(u, v)), ipaddress.ip_address(plan.link_address(v, u))
        assert int(b) - int(a) == 1 and int(a) % 2 == 0
        assert plan.owner(str(a)) == u and plan.owner(str(b)) == v
        seen |= {a, b}
    assert len(seen) == 2 * len(topology.links)
    assert len({plan.site(n) for n in topology.nodes}) == len(topology.nodes)


def test_configurations_carry_every_element_of_the_state(topology):
    plan = Addressing(topology)
    config = (Configuration.uniform(topology, 5).with_cost(("a", "b"), 9).with_shutdown("a", "f")
              .with_static_route("a", "d", "b").with_deny("a", "c", "e", "data")
              .with_deny("a", None, None, "management")
              .with_export("peer", "c", advertise=False).with_export("peer", "d", attribute=7)
              .with_leak("peer", "198.51.100.0/24"))
    frr, ios, nft = (render(topology, config, "a", plan) for render in (frr_config, ios_config, nft_ruleset))
    assert " ip ospf cost 9" in frr and " ip ospf cost 9" in ios
    assert frr.count(" shutdown") == 1 and " shutdown\n" in ios
    assert f"ip route {plan.site('d')}/24 {plan.link_address('b', 'a')}" in frr
    assert f"ip route {plan.site('d')} 255.255.255.0 {plan.link_address('b', 'a')}" in ios
    assert f"ip saddr {plan.site('c')}/24 ip daddr {plan.site('e')}/24 tcp dport 1000" in nft
    assert f" deny tcp {plan.site('c')} 0.0.0.255 {plan.site('e')} 0.0.0.255 eq 1000" in ios
    assert " deny tcp any any eq 1001" in ios and 'tcp dport 1001 oifname "eth*" drop' in nft
    for text in (frr, ios):
        assert f"permit {plan.site('c')}/24" in text and " set metric 7" in text
        assert "route-map EXPORT-peer deny 10" in text and "198.51.100.0" in text
    assert "router bgp" not in frr_config(topology, config, "c", plan)


def test_a_device_part_survives_the_round_trip_through_xml(topology):
    config = (Configuration.uniform(topology, 5).with_cost(("a", "b"), 9).with_shutdown("a", "f")
              .with_static_route("a", "d", "b").with_deny("a", None, "e", None)
              .with_deny("a", "a", "c", "data").with_export("peer", "c", advertise=False)
              .with_export("peer", "d", attribute=7).with_leak("peer", "198.51.100.0/24"))
    for node in topology.nodes:
        part = config.device_part(node, topology)
        assert part_from_xml(ElementTree.fromstring(part_to_xml(part)), node) == part
