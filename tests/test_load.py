import random

import pytest

from bounded_exposure import (NO_FAILURE, Configuration, Meter, link_loads, load_aware,
                              uniform_capacity)

from conftest import random_configuration


def demand_of(units):
    return {u: w for u, w in units.weights.items() if u[0] == "slice"}


def test_traffic_splits_evenly_over_equal_cost_paths(topology, units):
    config = Configuration.uniform(topology, 5)
    demand = {("slice", "a", "d", "data"): 1.0}
    loads = link_loads(topology, config, NO_FAILURE, demand)
    assert loads[("a", "b")] == pytest.approx(0.5) and loads[("a", "f")] == pytest.approx(0.5)
    assert loads[("c", "d")] + loads[("e", "d")] == pytest.approx(1.0)


def test_denied_traffic_loads_no_arc(topology, units):
    config = Configuration.uniform(topology, 5).with_deny("a", "a", "d", "data")
    loads = link_loads(topology, config, NO_FAILURE, {("slice", "a", "d", "data"): 1.0})
    assert sum(loads.values()) == 0.0


@pytest.mark.parametrize("seed", range(10))
def test_load_leaving_the_source_equals_the_demand(topology, units, seed):
    rng = random.Random(seed)
    config = Configuration.uniform(topology, 5)
    for arc in topology.arcs:
        config = config.with_cost(arc, rng.randint(1, 9))
    source, destination = rng.sample(topology.nodes, 2)
    loads = link_loads(topology, config, NO_FAILURE, {("slice", source, destination, "data"): 1.0})
    assert sum(load for (u, _), load in loads.items() if u == source) == pytest.approx(1.0)
    assert sum(load for (_, v), load in loads.items() if v == destination) == pytest.approx(1.0)


@pytest.mark.parametrize("seed", range(15))
def test_load_aware_distance_is_a_pseudometric_and_never_smaller(topology, units, seed):
    rng = random.Random(seed)
    demand = demand_of(units)
    capacity = uniform_capacity(topology, Configuration.uniform(topology, 5), demand, headroom=1.2)
    plain, aware = Meter(units), Meter(units, engine=load_aware(demand, capacity))
    a, b, c = (random_configuration(topology, rng) for _ in range(3))
    assert aware.distance(a, a) == 0.0
    assert aware.distance(a, b) == pytest.approx(aware.distance(b, a))
    assert aware.distance(a, c) <= aware.distance(a, b) + aware.distance(b, c) + 1e-9
    assert aware.distance(a, b) >= plain.distance(a, b) - 1e-12


def test_overload_alone_is_a_change_of_behaviour(topology, units):
    demand = demand_of(units)
    base = Configuration.uniform(topology, 5)
    capacity = uniform_capacity(topology, base, demand, headroom=1.05)
    aware = Meter(units, engine=load_aware(demand, capacity))
    shifted = base.with_cost(("b", "e"), 50).with_cost(("e", "b"), 50)
    paths_changed = Meter(units).changed(base, shifted, NO_FAILURE)
    all_changed = aware.changed(base, shifted, NO_FAILURE)
    assert paths_changed <= all_changed
