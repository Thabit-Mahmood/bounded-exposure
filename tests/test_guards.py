import random

import pytest

from bounded_exposure import (Configuration, Decision, Meter, Pipeline, Stage, TokenBucket, Topology,
                              gravity_units)
from bounded_exposure.guards import (AdditiveLedger, CurrentStateCap, DeclaredLedger, IsolatedCap,
                                     JointGate, NoFailureGate)

TOLERANCE = 1e-9


def build(guard, units, initial, budget):
    return guard(Meter(units), initial, budget, Pipeline([Stage(4, 10.0)]), TokenBucket(50, 0.4))


def test_isolated_pricing_admits_what_the_joint_price_refuses():
    ring = Topology(("A", "Z", "B", "X"), (("A", "Z"), ("Z", "B"), ("B", "X"), ("X", "A")))
    units = gravity_units(ring, failure_depth=1)
    initial = Configuration.uniform(ring, 4).with_link_cost("A", "Z", 1)
    budget = 0.02
    steps = [("X", "A"), ("A", "X"), ("B", "X"), ("X", "B")]

    capped = build(IsolatedCap, units, initial, budget)
    joint = build(JointGate, units, initial, budget)
    for arc in steps:
        assert capped.propose(0.0, capped.live.with_cost(arc, 2)) is Decision.ADMITTED
        joint.propose(0.0, joint.live.with_cost(arc, 2))
    assert capped.exposure() > budget
    assert joint.exposure() <= budget + TOLERANCE


def test_additive_ledger_runs_dry_on_an_oscillation_the_joint_price_allows(topology, units):
    meter = Meter(units)
    initial = Configuration.uniform(topology, 5)
    changed = initial.with_cost(("a", "b"), 9)
    other = changed.with_cost(("c", "d"), 9)
    budget = max(meter.distance(initial, changed), meter.distance(initial, other))
    ledger = build(AdditiveLedger, units, initial, budget)
    joint = build(JointGate, units, initial, budget)
    refused_by_ledger = 0
    for target in [changed] + [other, changed] * 6:
        assert joint.propose(0.0, target).accepted
        refused_by_ledger += ledger.propose(0.0, target) is Decision.OVER_BUDGET
    assert refused_by_ledger > 0


@pytest.mark.parametrize("seed", range(20))
def test_joint_gate_admits_whatever_the_additive_ledger_admits(topology, units, seed):
    rng = random.Random(seed)
    initial = Configuration.uniform(topology, 5)
    ledger = build(AdditiveLedger, units, initial, 0.3)
    joint = build(JointGate, units, initial, 0.3)
    for _ in range(30):
        arc = rng.choice(topology.arcs)
        target = ledger.live.with_cost(arc, rng.randint(1, 9))
        if ledger.live != joint.live:
            break
        by_ledger = ledger.propose(0.0, target)
        by_joint = joint.propose(0.0, target)
        assert not (by_ledger is Decision.ADMITTED and by_joint is Decision.OVER_BUDGET)


def local_or_routing_step(topology, rng, live):
    kind = rng.randrange(5)
    if kind == 0:
        return live.with_cost(rng.choice(topology.arcs), rng.randint(1, 9))
    if kind == 1:
        node = rng.choice(topology.nodes)
        return live.with_deny(node, node, rng.choice(topology.nodes), rng.choice(("data", "management")))
    if kind == 2:
        device, hop = rng.choice(topology.arcs)
        return live.with_static_route(device, rng.choice(topology.nodes), hop)
    if kind == 3:
        return live.with_export("peer", rng.choice(topology.nodes), advertise=rng.random() < 0.5)
    return live.with_leak("peer", "198.51.100.0/24")


@pytest.mark.parametrize("seed", range(25))
def test_the_footprint_tier_never_changes_a_decision(topology, units, seed):
    initial = Configuration.uniform(topology, 5)
    stages = (Stage(4, 3.0), Stage(4, 2.0))
    tiered, exact = (
        JointGate(Meter(units), initial, 0.2, Pipeline(stages), TokenBucket(6, 1.0),
                  footprint_tier=choice)
        for choice in (True, False))
    rng = random.Random(seed)
    for tick in range(60):
        target = local_or_routing_step(topology, rng, tiered.live)
        assert tiered.propose(float(tick), target) is exact.propose(float(tick), target)
        assert tiered.live == exact.live and tiered.anchor == exact.anchor
    assert exact.tiers["footprint"] == 0


def test_a_cap_on_the_current_state_bounds_each_step_and_not_their_sum(topology, units):
    initial = Configuration.uniform(topology, 5)
    slices = sorted((u for u in units.weights if u[0] == "slice" and u not in units.protected),
                    key=lambda u: -units.weights[u])[:6]
    budget = 1.5 * units.weights[slices[0]]
    capped = build(CurrentStateCap, units, initial, budget)
    joint = build(JointGate, units, initial, budget)
    for _, source, destination, service in slices:
        assert capped.propose(0.0, capped.live.with_deny(source, source, destination, service)).accepted
        joint.propose(0.0, joint.live.with_deny(source, source, destination, service))
    assert capped.exposure() > budget
    assert joint.exposure() <= budget + TOLERANCE


def test_declared_charges_miss_the_joint_effect_of_two_free_changes():
    ring = Topology(("A", "Z", "B", "X"), (("A", "Z"), ("Z", "B"), ("B", "X"), ("X", "A")))
    units = gravity_units(ring, failure_depth=1)
    initial = Configuration.uniform(ring, 4).with_link_cost("A", "Z", 1)
    budget = 0.02
    ledger = build(DeclaredLedger, units, initial, budget)
    joint = build(JointGate, units, initial, budget)
    for arc in [("X", "A"), ("A", "X"), ("B", "X"), ("X", "B")]:
        assert ledger.propose(0.0, ledger.live.with_cost(arc, 2)) is Decision.ADMITTED
        joint.propose(0.0, joint.live.with_cost(arc, 2))
    assert ledger.exposure() > budget
    assert joint.exposure() <= budget + TOLERANCE


def test_the_declared_ledger_refunds_a_change_that_is_undone(topology, units):
    meter = Meter(units)
    initial = Configuration.uniform(topology, 5)
    changed = initial.with_cost(("a", "b"), 9)
    other = initial.with_cost(("c", "d"), 9)
    budget = max(meter.distance(initial, changed), meter.distance(initial, other))
    ledger = build(DeclaredLedger, units, initial, budget)
    ledger.verified.discard(initial)
    for target in [changed, initial] * 6 + [other]:
        assert ledger.propose(0.0, target).accepted
    assert not ledger.propose(0.0, other.with_cost(("a", "b"), 9)).accepted


def test_a_gate_without_failure_scenarios_prices_a_latent_change_at_nothing(topology, units):
    from dataclasses import replace
    full = Meter(units)
    initial = Configuration.uniform(topology, 5)
    latent = next(candidate for candidate in
                  (initial.with_deny(device, source, destination, "data")
                   for device in topology.nodes for source in topology.nodes for destination in topology.nodes
                   if len({device, source, destination}) == 3)
                  if not full.changed(initial, candidate, frozenset()) and full.changed_anywhere(initial, candidate))
    blind = build(NoFailureGate, replace(units, failure_depth=0), initial, 0.0)
    sighted = build(JointGate, units, initial, 0.0)
    assert blind.propose(0.0, latent) is Decision.ADMITTED
    assert sighted.propose(0.0, latent) is Decision.OVER_BUDGET
