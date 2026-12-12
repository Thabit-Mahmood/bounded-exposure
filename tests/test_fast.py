"""The array-based meter agrees with the reference meter, unit for unit."""

import random

import pytest

pytest.importorskip("numpy")
pytest.importorskip("scipy")

from bounded_exposure import Configuration, Meter, gravity_units
from bounded_exposure.fast import FastMeter
from bounded_exposure.topologies import grid

from conftest import ring_with_chord


def varied_configuration(topology, rng):
    """A random configuration that exercises every element the engines model."""
    config = Configuration.uniform(topology, 5)
    for arc in topology.arcs:
        if rng.random() < 0.4:
            config = config.with_cost(arc, rng.randint(1, 9))
    for _ in range(rng.randint(0, 3)):
        u, v = rng.choice(topology.arcs)
        config = config.with_static_route(u, rng.choice(topology.nodes), v)
    for _ in range(rng.randint(0, 3)):
        config = config.with_deny(
            rng.choice(topology.nodes), rng.choice((None,) + topology.nodes),
            rng.choice((None,) + topology.nodes), rng.choice((None,) + topology.services))
    for _ in range(rng.randint(0, 2)):
        node = rng.choice(topology.nodes)
        config = config.with_deny(node, node, rng.choice((None,) + topology.nodes),
                                  rng.choice(topology.services))
    if rng.random() < 0.3:
        config = config.with_shutdown(*rng.choice(topology.arcs))
    if rng.random() < 0.4:
        config = config.with_export("peer", rng.choice(topology.nodes), advertise=rng.random() < 0.5,
                                    attribute=rng.choice((None, 1, 2)))
    if rng.random() < 0.2:
        config = config.with_leak("peer", "elsewhere")
    return config


CASES = [
    (ring_with_chord(), 2),
    (grid(3, 3, neighbours=(("peer", "r0_0"),), services=("data", "management")), 1),
]


@pytest.mark.parametrize("case", range(len(CASES)))
@pytest.mark.parametrize("seed", range(40))
def test_agrees_with_reference(case, seed):
    topology, depth = CASES[case]
    units = gravity_units(topology, failure_depth=depth, management_service="management")
    reference, fast = Meter(units), FastMeter(units)
    rng = random.Random(seed)
    a, b = varied_configuration(topology, rng), varied_configuration(topology, rng)
    for failed in units.scenarios:
        assert fast.changed(a, b, failed) == reference.changed(a, b, failed)
    assert fast.distance(a, b) == pytest.approx(reference.distance(a, b), abs=1e-12)
    assert fast.changed_anywhere(a, b) == reference.changed_anywhere(a, b)
    assert fast.touches_protected(a, b) == reference.touches_protected(a, b)


@pytest.mark.parametrize("case", range(len(CASES)))
@pytest.mark.parametrize("seed", range(25))
def test_outcome_distance_agrees_with_reference_and_never_exceeds_the_distance(case, seed):
    topology, depth = CASES[case]
    units = gravity_units(topology, failure_depth=depth, management_service="management")
    reference, fast = Meter(units), FastMeter(units)
    rng = random.Random(1000 + seed)
    a, b = varied_configuration(topology, rng), varied_configuration(topology, rng)
    for failed in units.scenarios:
        assert fast.outcome_changed(a, b, failed) == reference.outcome_changed(a, b, failed)
    assert fast.outcome_distance(a, b) == pytest.approx(reference.outcome_distance(a, b), abs=1e-12)
    assert fast.outcome_distance(a, b) <= fast.distance(a, b) + 1e-12


@pytest.mark.parametrize("seed", range(40))
def test_agrees_on_single_steps(seed):
    """States one commit apart, where most scenarios repeat a smaller one."""
    topology, depth = CASES[0]
    units = gravity_units(topology, failure_depth=depth, management_service="management")
    reference, fast = Meter(units), FastMeter(units)
    rng = random.Random(1000 + seed)
    a = Configuration.uniform(topology, 5)
    for _ in range(4):
        step = rng.randrange(4)
        if step == 0:
            arc = rng.choice(topology.arcs)
            b = a.with_cost(arc, rng.randint(1, 30))
        elif step == 1:
            node = rng.choice(topology.nodes)
            b = a.with_deny(node, node, rng.choice(topology.nodes), rng.choice(topology.services))
        elif step == 2:
            b = a.with_shutdown(*rng.choice(topology.arcs))
        else:
            u, v = rng.choice(topology.arcs)
            b = a.with_static_route(u, rng.choice(topology.nodes), v)
        assert fast.distance(a, b) == pytest.approx(reference.distance(a, b), abs=1e-12)
        assert fast.touches_protected(a, b) == reference.touches_protected(a, b)
        assert fast.changed_anywhere(a, b) == reference.changed_anywhere(a, b)
        a = b


def test_rejects_nonpositive_costs():
    topology, depth = CASES[0]
    units = gravity_units(topology, failure_depth=depth, management_service="management")
    with pytest.raises(ValueError):
        FastMeter(units).distance(Configuration.uniform(topology, 0), Configuration.uniform(topology, 1))
