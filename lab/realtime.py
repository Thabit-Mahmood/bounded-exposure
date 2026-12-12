"""A verifier that runs in real time, the gate that waits for it, and the comparison with simulated time.

In the simulations a verdict time is computed when a state is submitted. Here
the verifier stages are real checks that run in worker threads, one worker per
stage, so a verdict arrives when the last stage has finished. Each stage takes
the states in submission order, which is the in-order release the delay bound
needs. ``live_run`` drives an honest agent through such a gate on real time,
and ``replay`` repeats the run in simulated time with the stage run times the
live run recorded, so the two completion times can be compared.
"""

from __future__ import annotations

import queue
import random
import threading
import time
from typing import Callable, Mapping, Sequence

from bounded_exposure import Configuration, Pipeline, Stage, TokenBucket
from bounded_exposure.agents import FirewallRemediation
from bounded_exposure.devices import Controller
from bounded_exposure.gateway import Submission
from bounded_exposure.guards import JointGate, VerifyAfter

Check = Callable[[Configuration], bool]


class LiveVerifier:
    """Verifier stages as real checks, one worker thread per stage.

    ``checks`` lists ``(check, timeout)`` per stage. A check that returns
    ``False``, raises, or runs longer than its timeout rejects the state, and
    the later stages are skipped. A check that overruns is not interrupted,
    because the tools behind it cannot be stopped half way; ``overruns`` counts
    such checks, ``stage_overruns`` counts them per stage, and the delay bound
    is claimed only for runs without one.
    ``log`` keeps the run time of every stage for every submitted state, in
    submission order.
    """

    def __init__(self, checks: Sequence[tuple[Check, float]], clock: Callable[[], float]) -> None:
        self.checks = list(checks)
        self.clock = clock
        self.log: list[list[float]] = []
        self.errors: list[str] = []
        self.stage_overruns = [0] * len(self.checks)
        self.delivered = 0
        self._open = True
        self._queues: list[queue.Queue] = [queue.Queue() for _ in self.checks]
        for position in range(len(self.checks)):
            threading.Thread(target=self._work, args=(position,), daemon=True).start()

    def submit(self, submission: Submission, deliver: Callable[[Submission, bool, float], None]) -> None:
        record: list[float] = []
        self.log.append(record)
        self._queues[0].put((submission, True, record, deliver))

    def _work(self, position: int) -> None:
        check, timeout = self.checks[position]
        while True:
            submission, passed, record, deliver = self._queues[position].get()
            elapsed = 0.0
            if passed and not self._open:
                passed = False
            if passed:
                started = self.clock()
                try:
                    passed = bool(check(submission.config))
                except Exception as error:
                    self.errors.append(f"stage {position}: {error!r}")
                    passed = False
                elapsed = self.clock() - started
                self.stage_overruns[position] += elapsed > timeout
                passed = passed and elapsed <= timeout
            record.append(elapsed)
            if position + 1 < len(self.checks):
                self._queues[position + 1].put((submission, passed, record, deliver))
            else:
                deliver(submission, passed, self.clock())
                self.delivered += 1

    @property
    def overruns(self) -> int:
        return sum(self.stage_overruns)

    def longest(self, position: int) -> float:
        """The longest run time of stage ``position`` so far, in seconds."""
        return max((record[position] for record in self.log if len(record) > position), default=0.0)

    def stop(self) -> None:
        """Reject every state still waiting, and return once no check is running."""
        self._open = False
        while self.delivered < len(self.log):
            time.sleep(0.2)


class _Live:
    """Verdicts from a live verifier, for any guard."""

    def __init__(self, *args, verifier: LiveVerifier, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.verifier = verifier

    def _submit(self, now: float, config: Configuration, agent: str, plan: bool) -> Submission:
        submission = Submission(config, agent, now, float("inf"), False, plan)
        self.pending.append(submission)
        self.verifier.submit(submission, self._deliver)
        return submission

    def _deliver(self, submission: Submission, passed: bool, at: float) -> None:
        submission.certified = passed and self.judge(submission.config)
        delay = at - submission.taken_at
        self.least_delay = min(self.least_delay, delay)
        self.largest_delay = max(self.largest_delay, delay)
        submission.verdict_at = at


class LiveGate(_Live, JointGate):
    """The joint gate with verdicts from a live verifier."""


class LiveVerifyAfter(_Live, VerifyAfter):
    """No admission control, with verdicts from a live verifier."""


def live_run(meter, network, targets: Sequence[tuple], devices: Mapping, checks: Sequence[tuple[Check, float]],
             judge: Check, budget: float, burst: int, tick: float, confirm_timeout: float, seed: int,
             record=None) -> dict:
    """Block ``targets`` through a live gate on real time; return the times and the stage log."""
    start = time.monotonic()
    clock = lambda: time.monotonic() - start
    verifier = LiveVerifier(checks, clock)
    model = [Stage(1, timeout) for _, timeout in checks]
    gateway = LiveGate(meter, network.initial, budget, Pipeline(model),
                       TokenBucket(burst, min(stage.rate for stage in model)), judge=judge, verifier=verifier,
                       record=record)
    controller = Controller(gateway, devices, confirm_timeout=confirm_timeout)
    agent = FirewallRemediation(network.topology, random.Random(seed), targets)
    while not agent.done:
        now = clock()
        controller.advance(now)
        agent.step(now, controller)
        controller.heartbeat(now)
        time.sleep(tick)
    completed = clock()
    while gateway.pending:
        now = clock()
        controller.advance(now)
        controller.heartbeat(now)
        time.sleep(tick)
    return {"completion_time": completed, "stage_times": [list(record) for record in verifier.log],
            "final": gateway.live, "rejections": sum(gateway.rejections.values()),
            "largest_delay": gateway.largest_delay, "errors": list(verifier.errors),
            "overruns": verifier.overruns,
            "delay_bound": Pipeline(model).delay_bound(burst)}


def replay(meter, network, targets: Sequence[tuple], timeouts: Sequence[float], stage_times: Sequence[Sequence[float]],
           judge: Check, budget: float, burst: int, tick: float, seed: int) -> float:
    """The completion time of the same run in simulated time, with the recorded stage run times."""
    model = [Stage(1, timeout) for timeout in timeouts]
    recorded = iter(stage_times)
    gateway = JointGate(meter, network.initial, budget, Pipeline(model),
                        TokenBucket(burst, min(stage.rate for stage in model)), judge=judge,
                        durations=lambda config: next(recorded, list(timeouts)))
    agent = FirewallRemediation(network.topology, random.Random(seed), targets)
    now = 0.0
    while not agent.done:
        gateway.advance(now)
        agent.step(now, gateway)
        now += tick
    return now - tick
