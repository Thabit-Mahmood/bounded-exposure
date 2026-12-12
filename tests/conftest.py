import random

import pytest

from bounded_exposure import Configuration, Topology, gravity_units


def ring_with_chord():
    """Six routers in a ring with one chord, one external neighbour, two services."""
    nodes = ("a", "b", "c", "d", "e", "f")
    links = (("a", "b"), ("b", "c"), ("c", "d"), ("d", "e"), ("e", "f"), ("f", "a"), ("b", "e"))
    return Topology(nodes, links, neighbours=(("peer", "a"),), services=("data", "management"))


def random_configuration(topology, rng, base=None):
    """A random configuration: costs, static routes, deny rules and export policy."""
    config = base or Configuration.uniform(topology, 5)
    for arc in topology.arcs:
        if rng.random() < 0.4:
            config = config.with_cost(arc, rng.randint(1, 9))
    for _ in range(rng.randint(0, 2)):
        u, v = rng.choice(topology.arcs)
        config = config.with_static_route(u, rng.choice(topology.nodes), v)
    for _ in range(rng.randint(0, 2)):
        config = config.with_deny(rng.choice(topology.nodes), rng.choice((None,) + topology.nodes),
                                  rng.choice((None,) + topology.nodes), "data")
    if rng.random() < 0.3:
        config = config.with_export("peer", rng.choice(topology.nodes), advertise=False)
    return config


@pytest.fixture
def topology():
    return ring_with_chord()


@pytest.fixture
def units(topology):
    return gravity_units(topology, failure_depth=1, management_service="management")


@pytest.fixture
def rng():
    return random.Random(2026)
