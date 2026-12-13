import random

import pytest

from bounded_exposure import Configuration, Decision, Meter, Pipeline, Stage, TokenBucket
from bounded_exposure.devices import (ContractError, Controller, SimulatedDevice, Unreachable,
                                      network_state, observed_plane, simulated_fleet)
from bounded_exposure.guards import JointGate


def test_parts_reassemble_into_the_configuration(topology):
    rng = random.Random(3)
    config = Configuration.uniform(topology, 5).with_deny("a", "a", "c", "data").with_static_route(
        "b", "d", "c").with_shutdown("e", "f").with_export("peer", "c", advertise=False, attribute=4)
    parts = [config.device_part(node, topology) for node in rng.sample(topology.nodes, 6)]
    assert Configuration.assemble(parts) == config


def test_a_timeout_restores_the_state_before_the_first_pending_commit():
    device = SimulatedDevice("r", ("first",))
    device.commit(0.0, ("second",), 10.0)
    device.commit(4.0, ("third",), 10.0)
    assert not device.expire(13.9) and device.running == ("third",)
    assert device.expire(14.0) and device.running == ("first",) and not device.pending


def test_refresh_confirm_and_cancel():
    device = SimulatedDevice("r", ("first",))
    device.commit(0.0, ("second",), 10.0)
    device.refresh(8.0, 10.0)
    assert not device.expire(17.0)
    device.cancel(17.5)
    assert device.running == ("first",)
    device.commit(20.0, ("second",), 10.0)
    device.confirm(21.0)
    assert not device.expire(1000.0) and device.running == ("second",)


def test_a_level_one_device_refuses_a_second_pending_commit():
    device = SimulatedDevice("r", ("first",), level=1)
    device.commit(0.0, ("second",), 10.0)
    with pytest.raises(ContractError):
        device.commit(1.0, ("third",), 10.0)


def make(topology, units, budget=0.3, levels=None, **options):
    initial = Configuration.uniform(topology, 5)
    gateway = JointGate(Meter(units), initial, budget, Pipeline([Stage(4, 5.0)]), TokenBucket(4, 0.5),
                        device_levels=levels)
    devices = simulated_fleet(topology, initial, levels)
    return gateway, devices, Controller(gateway, devices, confirm_timeout=20.0, **options), initial


def test_devices_follow_admission_certification_and_confirmation(topology, units):
    gateway, devices, controller, initial = make(topology, units)
    target = initial.with_cost(("a", "b"), 6)
    assert controller.propose(0.0, target) is Decision.ADMITTED
    assert devices["a"].pending and network_state(devices) == target
    controller.advance(6.0)
    assert not devices["a"].pending and gateway.revert_point == target
    assert network_state(devices, 1e9) == target


def test_a_rejected_snapshot_returns_every_device_to_the_anchor(topology, units):
    gateway, devices, controller, initial = make(topology, units)
    gateway.judge = lambda config: config == initial
    controller.propose(0.0, initial.with_cost(("a", "b"), 6))
    controller.propose(1.0, gateway.live.with_cost(("c", "d"), 7))
    controller.advance(7.0)
    assert network_state(devices) == initial and not any(d.pending for d in devices.values())


def test_a_dead_controller_leaves_the_network_at_the_revert_point(topology, units):
    gateway, devices, controller, initial = make(topology, units)
    controller.propose(0.0, initial.with_cost(("a", "b"), 6))
    controller.propose(1.0, gateway.live.with_cost(("c", "d"), 7))
    controller.kill()
    with pytest.raises(RuntimeError):
        controller.heartbeat(2.0)
    assert network_state(devices, 1e9) == initial


def test_one_silent_device_makes_all_devices_fall_back(topology, units):
    gateway, devices, controller, initial = make(topology, units)
    controller.propose(0.0, initial.with_cost(("a", "b"), 6))
    controller.propose(1.0, gateway.live.with_cost(("c", "d"), 7))
    devices["a"].reachable = False
    assert not controller.heartbeat(5.0)
    assert not devices["c"].pending and devices["a"].pending
    assert gateway.live == initial and network_state(devices, 1e9) == initial
    with pytest.raises(Unreachable):
        devices["a"].refresh(6.0, 20.0)


def test_a_device_silent_before_a_confirmation_step_makes_all_devices_fall_back(topology, units):
    gateway, devices, controller, initial = make(topology, units)
    controller.propose(0.0, initial.with_cost(("a", "b"), 6))
    controller.propose(1.0, gateway.live.with_cost(("c", "d"), 7))
    devices["c"].reachable = False
    controller.advance(7.0)
    assert controller.abandoned == 1 and controller.split_confirmations == 0
    assert not devices["a"].pending and devices["c"].pending
    assert gateway.live == initial and gateway.revert_point == initial
    assert network_state(devices, 1e9) == initial
    assert controller.heartbeat(8.0)


def test_a_change_that_needs_a_silent_device_is_refused_and_the_others_fall_back(topology, units):
    gateway, devices, controller, initial = make(topology, units)
    assert controller.propose(0.0, initial.with_cost(("a", "b"), 6)) is Decision.ADMITTED
    devices["c"].reachable = False
    assert controller.propose(1.0, gateway.live.with_cost(("c", "d"), 7)) is Decision.UNREACHABLE
    assert controller.abandoned == 1 and not devices["a"].pending
    assert gateway.live == initial and network_state(devices, 1e9) == initial


def test_a_device_that_falls_silent_inside_a_confirmation_step_is_left_to_the_heartbeat(topology, units):
    gateway, devices, controller, initial = make(topology, units)

    class FallsSilent(SimulatedDevice):
        def confirm(self, now):
            self.reachable = False
            super().confirm(now)

    devices["c"] = controller.devices["c"] = FallsSilent("c", initial.device_part("c", topology))
    controller.propose(0.0, initial.with_cost(("a", "b"), 6))
    controller.propose(1.0, gateway.live.with_cost(("c", "d"), 7))
    target = gateway.live
    controller.advance(7.0)
    assert controller.split_confirmations == 1 and controller.abandoned == 0
    assert gateway.revert_point == target and not devices["a"].pending and devices["c"].pending
    assert not controller.heartbeat(8.0) and controller.abandoned == 1
    assert network_state(devices, 1e9) == target.with_cost(("c", "d"), 5)


def test_the_live_check_rolls_back_real_exposure_above_the_budget(topology, units):
    initial = Configuration.uniform(topology, 5)
    meter = Meter(units)
    in_the_model, in_reality = initial.with_cost(("b", "e"), 6), initial.with_cost(("b", "e"), 60)
    budget = meter.distance(in_the_model, initial) + 0.01
    assert meter.changed(in_reality, initial, frozenset()) and \
        units.weight_of(meter.changed(in_reality, initial, frozenset())) > budget

    def exaggerate(part):
        return (tuple((arc, 60 if value != 5 else 5) for arc, value in part[0]), *part[1:])

    gateway = JointGate(meter, initial, budget, Pipeline([Stage(4, 5.0)]), TokenBucket(4, 0.5))
    devices = simulated_fleet(topology, initial, enforce={"b": exaggerate})
    controller = Controller(gateway, devices, confirm_timeout=20.0,
                            observe=lambda: observed_plane(topology, devices))
    assert controller.propose(0.0, in_the_model) is Decision.ADMITTED
    assert controller.live_rollbacks and gateway.live == initial
    assert network_state(devices) == initial
