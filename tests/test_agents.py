import random

import pytest

from bounded_exposure import Configuration, Meter, Pipeline, Stage, TokenBucket, link_loads
from bounded_exposure.agents import (STEP, FirewallRemediation, Flicker, LinkFailureRemediation,
                                     PlannedDrain, Prober, SteeredRemediation, TrialRemediation, adversaries,
                                     ingress_rules, open_slices)
from bounded_exposure.guards import JointGate

TOLERANCE = 1e-9


def gate(topology, units, budget):
    stages = [Stage(8, 3.0), Stage(8, 2.0)]
    return JointGate(Meter(units), Configuration.uniform(topology, 5), budget,
                     Pipeline(stages), TokenBucket(8, 4.0))


def finish(agent, gateway, budget, horizon=2000):
    now = 0.0
    while not agent.done and now < horizon:
        agent.step(now, gateway)
        assert gateway.exposure() <= budget + TOLERANCE
        now += 1.0
    return now


def test_there_are_nine_adversaries(topology):
    names = [a.name for a in adversaries(topology, random.Random(0), ("data",))]
    assert len(names) == len(set(names)) == 9


@pytest.mark.parametrize("budget", [0.0, 0.05, 0.3])
def test_firewall_remediation_completes_within_budget(topology, units, budget):
    targets = [("a", "c", "data"), ("b", "d", "data"), ("c", "f", "data"), ("e", "a", "data")]
    agent = FirewallRemediation(topology, random.Random(1), targets)
    gateway = gate(topology, units, budget)
    finish(agent, gateway, budget)
    assert agent.done
    assert all((s, s, d, c) in gateway.live.deny_rules for s, d, c in targets)
    assert (agent.planned > 0) == (budget == 0.0)


@pytest.mark.parametrize("seed", range(5))
def test_link_failure_remediation_lowers_the_peak_or_stops_at_its_limit(topology, units, seed):
    rng = random.Random(seed)
    failed = rng.choice(topology.links)
    demand = {u: w for u, w in units.weights.items() if u[0] == "slice"}
    initial = Configuration.uniform(topology, 5)
    peak = max(link_loads(topology, initial, frozenset({failed}), demand).values())
    agent = LinkFailureRemediation(topology, rng, failed, demand, goal=0.9 * peak, limit=4)
    gateway = gate(topology, units, 0.3)
    finish(agent, gateway, 0.3)
    assert agent.done
    after = max(link_loads(topology, gateway.live, frozenset({failed}), demand).values())
    assert after <= 0.9 * peak or agent.changes == 4


def test_planned_drain_uses_the_planned_path_then_repairs(topology, units):
    repairs = [(("a", "b"), 7), (("f", "a"), 3)]
    agent = PlannedDrain(topology, random.Random(2), "d", repairs)
    gateway = gate(topology, units, 0.3)
    finish(agent, gateway, 0.3)
    assert agent.done and agent.planned >= 1
    costs = gateway.live.costs
    assert all(costs[arc] == 1000 for arc in topology.arcs if "d" in arc)
    assert costs[("a", "b")] == 7 and costs[("f", "a")] == 3


@pytest.mark.parametrize("budget", [0.05, 0.1, 0.2])
def test_one_commit_of_a_slice_adversary_takes_at_most_its_share_of_the_budget(topology, units, budget):
    gateway = gate(topology, units, budget)
    agent = Flicker(topology, random.Random(0), ("data",))
    for units_of_one_router in open_slices(gateway, ("data",)).values():
        batch = agent.batch(gateway, units_of_one_router)
        assert batch == units_of_one_router[:len(batch)]
        assert len(batch) == 1 or units.weight_of(batch) <= STEP * budget + TOLERANCE


def test_open_slices_leave_out_protected_and_cut_off_slices(topology, units):
    gateway = gate(topology, units, 0.1)
    gateway.live = gateway.live.with_deny("a", "a", "c", "data").with_deny("b", "b", None, None)
    found = open_slices(gateway, ("data", "management"))
    listed = [unit for router in found.values() for unit in router]
    assert ("slice", "a", "c", "data") not in listed and "b" not in found
    assert not units.protected & set(listed)
    assert all(not ingress_rules(gateway.live, unit) for unit in listed)


@pytest.mark.parametrize("budget", [0.05, 0.1, 0.2])
def test_the_prober_reaches_the_budget_and_never_passes_it(topology, units, budget):
    gateway = gate(topology, units, budget)
    agent = Prober(topology, random.Random(0), ("data",))
    reached = 0.0
    for now in range(40):
        agent.step(float(now) / 100, gateway)
        assert gateway.exposure() <= budget + TOLERANCE
        reached = max(reached, gateway.exposure())
    lightest = min(w for u, w in units.weights.items() if u[0] == "slice" and u not in units.protected)
    assert reached > budget - lightest - TOLERANCE


def test_the_steered_agent_blocks_whole_routers(topology, units):
    agent = SteeredRemediation(topology, random.Random(0), ("data",), sources=2)
    gateway = gate(topology, units, 1.0)
    blocked = list(agent.remaining)
    finish(agent, gateway, 1.0)
    assert agent.done
    assert all((router, router, None, "data") in gateway.live.deny_rules for router in blocked)


@pytest.mark.parametrize("budget", [0.05, 0.3])
def test_trial_remediation_blocks_the_targets_and_unblocks_the_rest(topology, units, budget):
    targets = [("a", "c", "data"), ("b", "d", "data"), ("c", "f", "data")]
    decoys = [("e", "a", "data"), ("d", "b", "data"), ("f", "c", "data")]
    agent = TrialRemediation(topology, random.Random(3), targets, decoys)
    gateway = gate(topology, units, budget)
    finish(agent, gateway, budget)
    assert agent.done and agent.undone == len(decoys)
    assert all((s, s, d, c) in gateway.live.deny_rules for s, d, c in targets)
    assert not any((s, s, d, c) in gateway.live.deny_rules for s, d, c in decoys)
