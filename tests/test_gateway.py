import random

import pytest

from bounded_exposure import (Configuration, Decision, Gateway, Meter, Pipeline, Stage, TokenBucket,
                              crash_disruption_bound, distance_bound, incident_bound,
                              reweighted)

TOLERANCE = 1e-9
STAGES = (Stage(2, 3.0), Stage(1, 2.0))
LEAST_DELAY = 5.0


def make_gateway(topology, units, budget, **options):
    initial = Configuration.uniform(topology, 5)
    gateway = Gateway(Meter(units), initial, budget, Pipeline(STAGES), TokenBucket(3, 0.5), **options)
    return gateway, initial


def random_proposal(topology, rng, live):
    kind = rng.random()
    if kind < 0.60:
        return live.with_cost(rng.choice(topology.arcs), rng.randint(1, 9))
    if kind < 0.75:
        return live.with_deny(rng.choice(topology.nodes), rng.choice(topology.nodes),
                              rng.choice(topology.nodes), "data")
    if kind < 0.85:
        return live.with_deny(rng.choice(topology.nodes), None, None, "management")
    if kind < 0.92:
        u, v = rng.choice(topology.links)
        return live.with_link_cost(u, v, rng.randint(1, 9))
    return live.with_leak("peer", "198.51.100.0/24")


@pytest.mark.parametrize("seed", range(40))
def test_safety_invariants_hold_under_random_agents(topology, units, seed):
    rng = random.Random(seed)
    verdicts = {}
    judge_rng = random.Random(seed + 1000)
    gateway, _ = make_gateway(
        topology, units, budget=0.25,
        judge=lambda config: verdicts.setdefault(config, judge_rng.random() > 0.25),
        confirmation_interval=20.0)
    meter, now, decisions = gateway.meter, 0.0, set()
    for _ in range(150):
        now += rng.choice([0.0, 0.3, 1.0, 4.0])
        decisions.add(gateway.propose(now, random_proposal(topology, rng, gateway.live)))
        assert gateway.exposure() <= gateway.budget + TOLERANCE
        assert meter.distance(gateway.live, gateway.anchor) <= gateway.budget + TOLERANCE
        assert not meter.touches_protected(gateway.live, gateway.anchor)
        assert gateway.anchor in gateway.verified and gateway.revert_point in gateway.verified
    assert all(size <= gateway.budget + TOLERANCE for size in gateway.rollbacks)
    assert Decision.ADMITTED in decisions and Decision.PROTECTED in decisions


def test_refusals_name_their_reason(topology, units):
    gateway, initial = make_gateway(topology, units, budget=0.05)
    assert gateway.propose(0.0, initial) is Decision.UNCHANGED
    assert gateway.propose(0.0, initial.with_link_cost("a", "b", 9)) is Decision.SEVERAL_DEVICES
    assert gateway.propose(0.0, initial.with_deny("a", None, None, "management")) is Decision.PROTECTED
    assert gateway.propose(0.0, initial.with_leak("peer", "198.51.100.0/24")) is Decision.PROTECTED
    assert gateway.propose(0.0, initial.with_deny("a", None, None, "data")) is Decision.OVER_BUDGET
    strict, _ = make_gateway(topology, units, budget=0.05, invariant=lambda config: False)
    assert strict.propose(0.0, initial.with_cost(("a", "b"), 6)) is Decision.INVARIANT


def test_a_certified_plan_of_any_size_is_applied_in_one_step(topology, units):
    gateway, initial = make_gateway(topology, units, budget=0.01)
    plan = initial
    for u, v in topology.links:
        plan = plan.with_link_cost(u, v, 1 + (len(u + v) + ord(u)) % 7)
    assert gateway.meter.distance(initial, plan) > gateway.budget
    verdict_at = gateway.submit_plan(0.0, plan)
    assert gateway.propose(verdict_at - 0.1, plan) is Decision.SEVERAL_DEVICES
    assert gateway.propose(verdict_at, plan) is Decision.MOVED
    assert gateway.exposure() == 0.0 and gateway.revert_point == plan


@pytest.mark.parametrize("seed", range(20))
def test_speed_law_without_foresight(topology, units, seed):
    rng = random.Random(seed)
    budget = 0.25
    gateway, initial = make_gateway(topology, units, budget)
    meter, now, farthest = gateway.meter, 0.0, 0.0
    while now < 60.0:
        for _ in range(6):
            arc = rng.choice(topology.arcs)
            gateway.propose(now, gateway.live.with_cost(arc, gateway.live.costs[arc] + rng.randint(1, 4)))
        moved = meter.distance(gateway.live, initial)
        assert moved <= distance_bound(budget, 0.0, now, LEAST_DELAY) + TOLERANCE
        farthest = max(farthest, moved)
        now += 0.5
    assert farthest > 0.0


@pytest.mark.parametrize("seed", range(20))
def test_crash_lands_on_a_verified_state_within_the_bound(topology, units, seed):
    rng = random.Random(seed)
    budget, interval = 0.25, 12.0
    gateway, _ = make_gateway(topology, units, budget, confirmation_interval=interval)
    now = 0.0
    for _ in range(rng.randint(5, 80)):
        now += rng.choice([0.0, 0.5, 2.0])
        arc = rng.choice(topology.arcs)
        gateway.propose(now, gateway.live.with_cost(arc, rng.randint(1, 9)))
    disruption = gateway.crash()
    assert gateway.live == gateway.revert_point and gateway.live in gateway.verified
    assert disruption <= crash_disruption_bound(budget, interval, LEAST_DELAY) + TOLERANCE


def test_doubling_backoff_bounds_a_persistent_adversary(topology, units):
    first_backoff, period = 4.0, 400.0
    gateway, initial = make_gateway(topology, units, budget=0.25,
                                    judge=lambda config: config == initial,
                                    first_backoff=first_backoff)
    rng, now = random.Random(7), 0.0
    while now < period:
        gateway.propose(now, gateway.live.with_cost(rng.choice(topology.arcs), rng.randint(1, 9)))
        now += 0.25
    gateway.advance(period)
    assert 1 <= gateway.rejections["agent"] <= incident_bound(period, first_backoff)
    assert gateway.live == initial


def test_a_level_one_device_holds_one_pending_commit(topology, units):
    levels = {node: 1 for node in topology.nodes}
    gateway, initial = make_gateway(topology, units, budget=0.2, device_levels=levels)
    first = initial.with_cost(("a", "b"), 6)
    second = first.with_cost(("a", "f"), 6)
    assert gateway.propose(0.0, first) is Decision.ADMITTED
    assert gateway.propose(0.1, second) is Decision.DEVICE_PENDING
    assert gateway.propose(0.1, first.with_cost(("c", "d"), 6)) is Decision.ADMITTED
    gateway.advance(30.0)
    assert gateway.propose(30.0, gateway.live.with_cost(("a", "f"), 6)) is Decision.ADMITTED


def test_a_weight_table_is_installed_only_at_a_verified_state(topology, units):
    gateway, initial = make_gateway(topology, units, 0.25)
    table = reweighted(units, {u: (2.0 if u[0] == "slice" and u[3] == "data" else 1.0)
                               for u in units.weights})
    assert gateway.propose(0.0, initial.with_cost(("a", "b"), 6)) is Decision.ADMITTED
    assert not gateway.start_epoch(1.0, table)
    assert gateway.meter.units is units
    assert gateway.start_epoch(LEAST_DELAY + 1.0, table)
    assert gateway.meter.units is table and gateway.exposure() == 0.0


def test_a_failing_meter_admits_nothing(topology, units):
    gateway, initial = make_gateway(topology, units, 0.25)

    def broken(a, b):
        raise RuntimeError("the meter is unavailable")

    gateway.meter.touches_protected = broken
    with pytest.raises(RuntimeError):
        gateway.propose(0.0, initial.with_cost(("a", "b"), 6))
    assert gateway.live == initial and not gateway.pending


def test_the_event_log_records_proposals_certificates_and_rollbacks(topology, units, tmp_path):
    import json

    from bounded_exposure import EventLog
    from bounded_exposure.guards import JointGate

    initial = Configuration.uniform(topology, 5)
    log = EventLog(tmp_path / "run.jsonl", guard="joint-gate", seed=7)
    gateway = JointGate(Meter(units), initial, 0.5, Pipeline([Stage(1, 10.0)]), TokenBucket(4, 0.1),
                        judge=lambda config: not config.deny_rules, first_backoff=5.0, record=log)
    assert gateway.propose(0.0, initial.with_cost(("a", "b"), 9), "tester") is Decision.ADMITTED
    gateway.advance(20.0)
    assert gateway.propose(21.0, gateway.live.with_deny("c", "c", "d", "data"), "tester") is Decision.ADMITTED
    gateway.advance(31.0)
    assert gateway.propose(32.0, gateway.live.with_cost(("a", "b"), 7), "tester") is Decision.BACKOFF
    log.close()
    events = [json.loads(line) for line in (tmp_path / "run.jsonl").read_text().splitlines()]
    assert all(event["guard"] == "joint-gate" and event["seed"] == 7 for event in events)
    kinds = [event["event"] for event in events]
    assert kinds.count("proposal") == 3 and kinds.count("certificate") == 2 and kinds.count("rollback") == 1
    assert "confirmation" in kinds
    proposals = [event for event in events if event["event"] == "proposal"]
    assert [event["decision"] for event in proposals] == ["admitted", "admitted", "backoff"]
    assert proposals[0]["price"] > 0 and proposals[2]["price"] is None
    certificates = [event for event in events if event["event"] == "certificate"]
    assert [event["certified"] for event in certificates] == [True, False]
    assert all(event["delay"] == 10.0 for event in certificates)
    assert [event["time"] for event in events] == sorted(event["time"] for event in events)
