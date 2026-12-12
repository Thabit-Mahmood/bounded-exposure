import random

import pytest

from bounded_exposure import gravity_units, reweighted

from conftest import ring_with_chord


def test_gravity_floors_hold_exactly(units):
    weights = units.weights
    assert sum(weights.values()) == pytest.approx(1.0)
    assert min(weights.values()) >= 0.1 / len(weights) - 1e-15
    management = [w for u, w in weights.items() if u[0] == "slice" and u[3] == "management"]
    assert min(management) >= 0.02 / len(management) - 1e-15


def test_unchanged_load_leaves_the_weights_unchanged(units):
    again = reweighted(units, units.weights)
    for unit, weight in units.weights.items():
        assert again.weights[unit] == pytest.approx(weight, abs=1e-12)


@pytest.mark.parametrize("seed", range(30))
def test_new_weights_respect_the_cap_and_the_floors(units, seed):
    rng = random.Random(seed)
    load = {u: rng.choice((0.0, rng.random())) for u in units.weights}
    cap = rng.choice((0.25, 0.5, 0.9))
    fresh = reweighted(units, load, largest_decrease=cap)
    assert fresh.protected == units.protected and fresh.failure_depth == units.failure_depth
    assert sum(fresh.weights.values()) == pytest.approx(1.0)
    for unit, old in units.weights.items():
        assert fresh.weights[unit] >= (1 - cap) * old - 1e-12
        assert fresh.weights[unit] >= 0.1 / len(units.weights) - 1e-12


def test_weights_above_their_bounds_follow_the_load(units):
    slices = [u for u in units.weights if u[0] == "slice" and u[3] == "data"]
    heavy, light = slices[0], slices[1]
    load = {u: 0.0 for u in units.weights}
    load[heavy], load[light] = 3.0, 1.0
    fresh = reweighted(units, load, largest_decrease=1.0, minimum_floor=0.0, criticality_floor=0.0)
    assert fresh.weights[heavy] == pytest.approx(0.75)
    assert fresh.weights[light] == pytest.approx(0.25)


def test_impossible_floors_are_rejected():
    with pytest.raises(ValueError):
        gravity_units(ring_with_chord(), minimum_floor=1.5)
