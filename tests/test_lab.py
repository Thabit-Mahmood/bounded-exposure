"""The real-time gate of the lab, on simulated devices and stand-in checks."""

import random
import sys
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "experiments"), str(ROOT / "lab")]

from bounded_exposure import Configuration, Meter, Pipeline, Stage, TokenBucket, gravity_units
from bounded_exposure.devices import simulated_fleet
from bounded_exposure.topologies import grid

import realtime


def small_network():
    topology = grid(2, 3, services=("data", "management"))
    units = gravity_units(topology, failure_depth=1, management_service="management")
    return SimpleNamespace(topology=topology, initial=Configuration.uniform(topology, 5)), units


def test_real_time_matches_simulated_time_and_keeps_the_delay_bound():
    network, units = small_network()
    topology = network.topology
    targets = [(s, d, "data") for s in topology.nodes[:3] for d in topology.nodes[3:]]
    pace = random.Random(0)
    checks = [(lambda config: time.sleep(pace.uniform(0.05, 0.1)) is None, 0.2),
              (lambda config: time.sleep(pace.uniform(0.01, 0.03)) is None, 0.1)]
    judge = lambda config: True
    live = realtime.live_run(Meter(units), network, targets, simulated_fleet(topology, network.initial),
                             checks, judge, 0.1, 4, 0.01, 30.0, 0)
    simulated = realtime.replay(Meter(units), network, targets, [0.2, 0.1], live["stage_times"], judge,
                                0.1, 4, 0.01, 0)
    assert not live["errors"] and not live["rejections"]
    assert live["largest_delay"] <= live["delay_bound"]
    assert len(live["final"].deny_rules) == len(targets)
    assert abs(live["completion_time"] - simulated) <= 0.25 * simulated + 0.1


def test_a_failing_check_rejects_the_state_and_skips_the_later_stage():
    network, units = small_network()
    topology, initial = network.topology, network.initial
    start = time.monotonic()
    clock = lambda: time.monotonic() - start
    verifier = realtime.LiveVerifier([(lambda config: False, 1.0), (lambda config: True, 1.0)], clock)
    gate = realtime.LiveGate(Meter(units), initial, 0.5, Pipeline([Stage(1, 1.0), Stage(1, 1.0)]),
                             TokenBucket(4, 1.0), verifier=verifier)
    source, destination = topology.nodes[0], topology.nodes[-1]
    assert gate.propose(0.0, initial.with_deny(source, source, destination, "data")).accepted
    time.sleep(0.2)
    gate.advance(clock())
    assert gate.live == initial and sum(gate.rejections.values()) == 1
    assert len(verifier.log[0]) == 2 and verifier.log[0][1] == 0.0


def test_an_interrupted_command_keeps_its_finished_runs(tmp_path):
    import argparse

    import pytest
    import run

    args = argparse.Namespace(out=tmp_path / "rows.csv", budget=0.1, runs=4)
    rows = run.Kept(args)
    assert not rows.resumed
    rows.append({"run": 0, "value": 1.5})
    rows.close(0)
    rows.append({"run": 1, "value": 2.5})
    rows.append({"run": 1, "value": 3.5})
    rows.close("gate", 1)
    rows.append({"run": 2, "value": 9.9})
    with (tmp_path / "rows.csv.checkpoint").open("a") as handle:
        handle.write('{"run": [3], "rows": [{"run"')

    again = run.Kept(argparse.Namespace(out=tmp_path / "rows.csv", budget=0.1, runs=8))
    assert again.resumed and again.skip(0) and again.skip("gate", 1)
    assert not again.skip(2) and not again.skip(3)
    assert list(again) == [{"run": 0, "value": 1.5}, {"run": 1, "value": 2.5}, {"run": 1, "value": 3.5}]
    with pytest.raises(SystemExit):
        run.Kept(argparse.Namespace(out=tmp_path / "rows.csv", budget=0.2, runs=4))


def test_persist_tokens_are_secret_and_the_same_for_a_gateway_that_takes_over(tmp_path):
    import run

    first = run.persist_tokens(tmp_path, ["a", "b"])
    again = run.persist_tokens(tmp_path, ["a", "b"])
    assert first == again and first["a"] != first["b"] and len(first["a"]) == 32
    assert (tmp_path / "persist.secret").stat().st_mode & 0o077 == 0
    other = tmp_path / "other"
    other.mkdir()
    assert run.persist_tokens(other, ["a"])["a"] != first["a"]


def test_a_restore_settles_a_router_whose_timer_has_ended_its_commit():
    import run
    from bounded_exposure.netconf import RpcError

    network, _ = small_network()
    topology = network.topology
    changed = network.initial.with_cost(topology.arcs[0], 9)

    class Router:
        """A router that refuses a cancel once its own timer has ended the commit."""

        def __init__(self, node, expired):
            self.node, self.expired, self.pending, self.sent = node, expired, True, []
            self.held = network.initial.device_part(node, topology) if expired else changed.device_part(node, topology)

        def cancel(self, now):
            if self.expired:
                raise RpcError("No pending confirmed commit to cancel.")
            self.held, self.pending = network.initial.device_part(self.node, topology), False

        def running(self):
            return self.held

        def commit(self, now, part, timeout):
            self.held, self.pending = part, True
            self.sent.append("commit")

        def confirm(self, now):
            self.pending = False
            self.sent.append("confirm")

        def forget(self):
            self.pending = False

    for target in (network.initial, changed):
        routers = {node: Router(node, expired=position % 2 == 0) for position, node in enumerate(topology.nodes)}
        run.install(routers, network, target)
        assert all(router.held == target.device_part(node, topology) and not router.pending
                   for node, router in routers.items())
        assert all(router.sent[:2] == ["commit", "confirm"] for router in routers.values() if router.expired)


def test_a_commit_locks_the_candidate_from_the_edit_to_the_commit():
    from xml.etree import ElementTree

    from bounded_exposure.netconf import NetconfDevice

    sent = []

    class Recorder:
        def __enter__(self):
            return self

        def __exit__(self, *error):
            return False

        def rpc(self, body):
            sent.append(body)
            return ElementTree.Element("ok")

    network, _ = small_network()
    node = network.topology.nodes[0]
    device = NetconfDevice(node, Recorder, token="secret")
    device.commit(0, network.initial.device_part(node, network.topology), 30)
    kinds = [body.split(">")[0].lstrip("<").split()[0].rstrip("/") for body in sent]
    assert kinds == ["discard-changes", "lock", "edit-config", "commit", "unlock"]
    assert "<candidate/>" in sent[1] and "<persist>secret</persist>" in sent[3]
    sent.clear()
    device.refresh(0, 30)
    device.confirm(0)
    assert [body.split(">")[0] for body in sent] == ["<commit", "<commit"]
    assert "<persist-id>secret</persist-id>" in sent[1]


def stand_in_stages(monkeypatch, network, answer):
    """The Batfish stages of ``lab/stages.py`` on a tool that answers with ``answer(unit, config, failed)``."""
    import types
    from collections import namedtuple

    from bounded_exposure import NO_FAILURE
    from bounded_exposure.render import Addressing

    import stages

    class Tool:
        failed, pause = NO_FAILURE, 0.0

        def fork_snapshot(self, base, name, deactivate_interfaces, overwrite):
            time.sleep(self.pause)
            self.failed = frozenset({tuple(sorted(i.hostname for i in deactivate_interfaces))})

        def delete_snapshot(self, name):
            self.failed = NO_FAILURE

        def init_snapshot(self, folder, name, overwrite):
            pass

    datamodel = types.ModuleType("pybatfish.datamodel")
    datamodel.Interface = namedtuple("Interface", "hostname interface")
    monkeypatch.setitem(sys.modules, "pybatfish", types.ModuleType("pybatfish"))
    monkeypatch.setitem(sys.modules, "pybatfish.datamodel", datamodel)
    monkeypatch.setattr(stages, "write_snapshot", lambda *arguments: None)
    held = {}
    monkeypatch.setattr(stages, "traced_outcome",
                        lambda tool, snapshot, plan, unit: answer(unit, held["config"], tool.failed))
    checks = object.__new__(stages.BatfishStages)
    checks.network, checks.plan, checks.bf = network, Addressing(network.topology), Tool()
    return stages, checks, held


def test_the_batfish_stages_agree_with_a_tool_that_follows_the_model_and_catch_one_that_does_not(monkeypatch):
    from bounded_exposure import data_plane, outcome

    network, _ = small_network()
    topology = network.topology
    source, destination = topology.nodes[0], topology.nodes[-1]
    config = network.initial.with_deny(source, source, destination, "data")
    slices = [("slice", source, destination, "data"), ("slice", destination, source, "data"),
              ("slice", topology.nodes[1], topology.nodes[4], "management")]

    def faithful(unit, state, failed):
        return set(outcome(unit, data_plane(topology, state, failed)[unit]))

    stages, checks, held = stand_in_stages(monkeypatch, network, faithful)
    held["config"] = config
    assert checks.invariants(config, slices)[1] and checks.failures(config, slices)[1]

    stages, checks, held = stand_in_stages(monkeypatch, network, lambda unit, state, failed: {"delivered"})
    held["config"] = config
    assert not checks.invariants(config, slices)[1] and not checks.failures(config, slices)[1]


def test_a_batfish_stage_counts_the_time_of_the_tool_and_not_of_the_model(monkeypatch):
    from bounded_exposure import data_plane, outcome, slice_behaviours

    network, _ = small_network()
    topology = network.topology
    slices = [("slice", topology.nodes[0], topology.nodes[-1], "data")]
    stages, checks, held = stand_in_stages(
        monkeypatch, network,
        lambda unit, state, failed: set(outcome(unit, data_plane(topology, state, failed)[unit])))
    held["config"] = network.initial

    def slow_model(*arguments):
        time.sleep(0.2)
        return slice_behaviours(*arguments)

    monkeypatch.setattr(stages, "slice_behaviours", slow_model)
    seconds, agrees = checks.failures(network.initial, slices)
    assert agrees and seconds < 0.2

    checks.bf.pause = 0.02
    seconds, agrees = checks.failures(network.initial, slices)
    assert agrees and 0.02 * len(topology.links) <= seconds < 0.02 * len(topology.links) + 0.2


def test_the_summary_gives_the_batfish_stage_of_a_network_without_a_twin():
    import stages

    rows = [{"run": run, "stage": stage, "seconds": seconds, "agrees": 1}
            for run in range(3) for stage, seconds in (("invariants", 1.0), ("failures", 10.0), ("differential", 2.0))]
    assert any(line.endswith("15.6 s for the Batfish stage") for line in stages.summary(rows))
    rows += [{"run": run, "stage": "twin", "seconds": 5.0, "agrees": 1} for run in range(3)]
    assert any(line.endswith("--stage-timeouts 15.6 6.0") for line in stages.summary(rows))


def test_the_live_verifier_counts_overruns_per_stage_and_rejects_the_state():
    clock = time.monotonic
    slow = lambda config: time.sleep(0.15) is None
    verifier = realtime.LiveVerifier([(lambda config: True, 1.0), (slow, 0.05)], clock)
    verdicts = []
    verifier.submit(SimpleNamespace(config=None), lambda submission, passed, now: verdicts.append(passed))
    deadline = time.monotonic() + 5.0
    while not verdicts and time.monotonic() < deadline:
        time.sleep(0.02)
    verifier.stop()
    assert verdicts == [False]
    assert verifier.stage_overruns == [0, 1] and verifier.overruns == 1
    assert verifier.longest(0) < 0.05 <= verifier.longest(1)

