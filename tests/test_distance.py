import random

import pytest

from bounded_exposure import (Configuration, Meter, Topology, data_plane, footprint, footprint_distance,
                              forwarding, gravity_units, slice_behaviours)
from conftest import random_configuration

TOLERANCE = 1e-12


def test_weights_are_positive_and_sum_to_one(units):
    assert min(units.weights.values()) > 0
    assert sum(units.weights.values()) == pytest.approx(1.0, abs=TOLERANCE)


@pytest.mark.parametrize("seed", range(30))
def test_distance_is_a_pseudometric(topology, units, seed):
    rng = random.Random(seed)
    meter = Meter(units)
    a, b, c = (random_configuration(topology, rng) for _ in range(3))
    assert meter.distance(a, a) == 0.0
    assert meter.distance(a, b) == pytest.approx(meter.distance(b, a), abs=TOLERANCE)
    assert 0.0 <= meter.distance(a, c) <= meter.distance(a, b) + meter.distance(b, c) + TOLERANCE


def test_two_free_changes_have_a_joint_effect():
    """The interaction example of Theorem 2, exact in every scenario with up to two failures."""
    ring = Topology(("A", "Z", "B", "X"), (("A", "Z"), ("Z", "B"), ("B", "X"), ("X", "A")))
    units = gravity_units(ring, failure_depth=2)
    meter = Meter(units)
    base = Configuration.uniform(ring, 4).with_link_cost("A", "Z", 1)
    first = base.with_link_cost("X", "A", 2)
    second = base.with_link_cost("B", "X", 2)
    both = first.with_link_cost("B", "X", 2)

    assert meter.changed_anywhere(base, first) == frozenset()
    assert meter.changed_anywhere(base, second) == frozenset()
    moved = meter.changed_anywhere(base, both)
    assert moved == {("slice", "A", "B", "best-effort"), ("slice", "B", "A", "best-effort")}
    assert meter.distance(base, both) == pytest.approx(units.weight_of(moved), abs=TOLERANCE)


@pytest.mark.parametrize("seed", range(30))
def test_joint_price_never_exceeds_the_additive_price(topology, units, seed):
    rng = random.Random(seed)
    meter = Meter(units)
    path = [random_configuration(topology, rng)]
    for _ in range(4):
        path.append(random_configuration(topology, rng, base=path[-1]))
    additive = sum(meter.distance(x, y) for x, y in zip(path, path[1:]))
    assert meter.distance(path[0], path[-1]) <= additive + TOLERANCE


def test_try_and_undo_costs_nothing_under_the_joint_price(topology, units):
    meter = Meter(units)
    base = Configuration.uniform(topology, 5)
    changed = base.with_cost(("a", "b"), 9)
    step = meter.distance(base, changed)
    assert step > 0
    state, additive = base, 0.0
    for _ in range(10):
        for target in (changed, base):
            additive += meter.distance(state, target)
            state = target
            assert meter.distance(state, base) <= step + TOLERANCE
    assert additive == pytest.approx(20 * step)
    assert meter.distance(state, base) == 0.0


@pytest.mark.parametrize("seed", range(30))
def test_footprint_never_underestimates(topology, units, seed):
    rng = random.Random(seed)
    meter = Meter(units)
    a = random_configuration(topology, rng)
    b = a
    for _ in range(rng.randint(1, 3)):
        b = b.with_deny(rng.choice(topology.nodes), rng.choice((None,) + topology.nodes),
                        rng.choice((None,) + topology.nodes), rng.choice((None, "data", "management")))
    if seed % 3 == 0:
        b = b.with_cost(rng.choice(topology.arcs), rng.randint(1, 9))
    assert footprint_distance(units, a, b) >= meter.distance(a, b) - TOLERANCE


@pytest.mark.parametrize("seed", range(60))
def test_footprint_covers_every_local_change(topology, units, seed):
    rng = random.Random(seed)
    meter = Meter(units)
    a = random_configuration(topology, rng)
    b = a
    for _ in range(rng.randint(1, 3)):
        kind = rng.randrange(4)
        if kind == 0:
            device, hop = rng.choice(topology.arcs)
            b = b.with_static_route(device, rng.choice(topology.nodes), hop)
        elif kind == 1:
            b = b.with_export("peer", rng.choice(topology.nodes), advertise=rng.random() < 0.5,
                              attribute=rng.choice((None, 7)))
        elif kind == 2:
            b = b.with_leak("peer", "198.51.100.0/24", leak=rng.random() < 0.7)
        else:
            node = rng.choice(topology.nodes)
            b = b.with_deny(node, node, rng.choice(topology.nodes), "data")
    assert meter.changed_anywhere(a, b) <= footprint(units, a, b)
    assert footprint_distance(units, a, b) >= meter.distance(a, b) - TOLERANCE


@pytest.mark.parametrize("seed", range(5))
def test_the_behaviour_of_single_slices_equals_the_data_plane(topology, seed):
    rng = random.Random(seed)
    config = random_configuration(topology, rng)
    for failed in topology.failure_scenarios(1):
        plane = data_plane(topology, config, failed)
        slices = rng.sample(sorted(u for u in plane if u[0] == "slice"), 6)
        assert slice_behaviours(topology, config, failed, slices) == {u: plane[u] for u in slices}


def test_the_store_of_data_planes_is_bounded_by_what_it_holds(topology, monkeypatch):
    config = Configuration.uniform(topology, 977)
    scenarios = topology.failure_scenarios(1)
    monkeypatch.setattr(forwarding, "PLANE_STORE", 3 * len(data_plane(topology, config)))
    planes = [data_plane(topology, config, failed) for failed in scenarios]
    assert data_plane(topology, config, scenarios[-1]) is planes[-1]
    again = data_plane(topology, config, scenarios[0])
    assert again is not planes[0] and again == planes[0]

