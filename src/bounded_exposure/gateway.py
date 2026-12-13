"""The change gateway: the single write path between an agent and the network.

The gateway admits a change only if the resulting state is already certified,
or if it can be submitted for verification at once, passes the fast invariants,
leaves every protected unit untouched and stays within the exposure budget of
the reference anchor. The checks run in that order, cheapest first, so a flood
of proposals cannot make the gateway meter more states than it can verify.

The gateway keeps one reference anchor (a certified state within the budget of
the live state) and one revert point (the state every device falls back to if
the gateway and all its replicas fail).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Callable, Mapping, Sequence

from .distance import Meter
from .network import Configuration, Node
from .units import UnitSpace
from .verifier import Pipeline, TokenBucket

_EPS = 1e-12


class Decision(Enum):
    ADMITTED = "admitted and submitted for verification"
    MOVED = "moved to a certified state"
    UNCHANGED = "no change requested"
    BACKOFF = "refused: the agent is in back-off"
    SEVERAL_DEVICES = "refused: a closed-loop change must be one commit on one device"
    CONFIRMATION_DUE = "refused: a confirmation point is due"
    DEVICE_PENDING = "refused: the device already holds a pending commit"
    INVARIANT = "refused: a fast invariant would be violated"
    PROTECTED = "refused: a protected unit would change without prior verification"
    OVER_BUDGET = "refused: the exposure budget would be exceeded"
    NO_TOKEN = "refused: no verification token is available"
    UNREACHABLE = "refused: a device did not answer and the network fell back to the revert point"

    @property
    def accepted(self) -> bool:
        return self in (Decision.ADMITTED, Decision.MOVED)


@dataclass
class Submission:
    """A state in the verifier pipeline: a snapshot of the live network or a plan."""

    config: Configuration
    agent: str
    taken_at: float
    verdict_at: float
    certified: bool
    plan: bool = False
    discarded: bool = False


class Gateway:
    """Admission control, anchor management and rollback for one network.

    Parameters
    ----------
    meter:
        The sound meter of behavioural distance.
    initial:
        The initial configuration, taken as verified.
    budget:
        The exposure budget ``B``, as a fraction of total behaviour weight.
    pipeline, bucket:
        The verifier pipeline and the token bucket that shapes its work.
    judge:
        The slow verdict on a whole state; only the pipeline may call it.
    invariant:
        The fast check evaluated at admission, in the same pass as the meter.
    durations:
        The run time a state needs at each pipeline stage; by default every
        stage runs for its full timeout.
    confirmation_interval:
        The longest time the gate stays open after a confirmation point.
    first_backoff:
        The back-off imposed after an agent's first rejected snapshot; it
        doubles with every further rejection.
    device_levels:
        The contract level of each device. A level 1 device holds one pending
        commit at a time; a level 2 device accepts follow-up commits.
    record:
        Called with one dictionary per event: proposal, plan, certificate,
        rollback, fallback and confirmation, each with its time.
    """

    def __init__(self, meter: Meter, initial: Configuration, budget: float,
                 pipeline: Pipeline, bucket: TokenBucket, *,
                 judge: Callable[[Configuration], bool] = lambda config: True,
                 invariant: Callable[[Configuration], bool] = lambda config: True,
                 durations: Callable[[Configuration], Sequence[float]] | None = None,
                 confirmation_interval: float | None = None,
                 first_backoff: float | None = None,
                 device_levels: Mapping[Node, int] | None = None,
                 record: Callable[[dict], None] | None = None) -> None:
        self.record = record
        self.meter = meter
        self.budget = budget
        self.pipeline = pipeline
        self.bucket = bucket
        self.judge = judge
        self.invariant = invariant
        self.durations = durations or (lambda config: [s.timeout for s in pipeline.stages])
        self.confirmation_interval = confirmation_interval
        self.first_backoff = first_backoff
        self.device_levels = dict(device_levels or {})

        self.live = initial
        self.anchor = initial
        self.revert_point = initial
        self.verified: set[Configuration] = {initial}
        self.plans: set[Configuration] = set()
        self.confirmed_at = 0.0
        self.pending: list[Submission] = []
        self.rollbacks: list[float] = []
        self.least_delay = float("inf")
        self.largest_delay = 0.0
        self.rejections: dict[str, int] = {}
        self._blocked_until: dict[str, float] = {}
        self._dirty: set[Node] = set()

    def _emit(self, now: float | None, event: str, **fields) -> None:
        if self.record is not None:
            self.record({"time": now, "event": event, **fields})

    def propose(self, now: float, config: Configuration, agent: str = "agent") -> Decision:
        """Ask to make ``config`` the live state at time ``now``."""
        decision = self._decide(now, config, agent)
        if self.record is not None and decision is not Decision.UNCHANGED:
            priced = decision in (Decision.ADMITTED, Decision.OVER_BUDGET) and hasattr(self, "_price")
            self._emit(now, "proposal", agent=agent, decision=decision.name.lower(),
                       price=round(self._price, 9) if priced else None)
        return decision

    def _decide(self, now: float, config: Configuration, agent: str) -> Decision:
        self.advance(now)
        if config == self.live:
            return Decision.UNCHANGED
        if now < self._blocked_until.get(agent, float("-inf")):
            return Decision.BACKOFF
        if config in self.verified:
            self.live = config
            self._set_anchor(config)
            self._confirm(now)
            return Decision.MOVED
        devices = self.live.devices_differing(config, self.meter.units.topology)
        if len(devices) != 1:
            return Decision.SEVERAL_DEVICES
        if (self.confirmation_interval is not None
                and now - self.confirmed_at >= self.confirmation_interval):
            if self.live not in self.verified:
                return Decision.CONFIRMATION_DUE
            self._confirm(now)
        (device,) = devices
        if self.device_levels.get(device, 2) == 1 and device in self._dirty:
            return Decision.DEVICE_PENDING
        if not self.bucket.available(now):
            return Decision.NO_TOKEN
        if not self.invariant(config):
            return Decision.INVARIANT
        if not self._protects(config):
            return Decision.PROTECTED
        if not self._affordable(config):
            return Decision.OVER_BUDGET
        self.bucket.consume(now)
        self._charge(config)
        self.live = config
        self._dirty.add(device)
        self._submit(now, config, agent, plan=False)
        return Decision.ADMITTED

    def submit_plan(self, now: float, config: Configuration, agent: str = "agent") -> float | None:
        """Submit a state for verification before it is applied; return its verdict time."""
        self.advance(now)
        if not self.bucket.consume(now):
            self._emit(now, "plan", agent=agent, accepted=False)
            return None
        self._emit(now, "plan", agent=agent, accepted=True)
        return self._submit(now, config, agent, plan=True).verdict_at

    def advance(self, now: float) -> None:
        """Process every verdict due by ``now``, in the order the verdicts arrive."""
        due = sorted((s for s in self.pending if s.verdict_at <= now), key=lambda s: s.verdict_at)
        for submission in due:
            self.pending.remove(submission)
            if not submission.discarded:
                self._settle(submission)

    def next_verdict(self) -> float | None:
        """The time of the earliest pending verdict, if any."""
        times = [s.verdict_at for s in self.pending if not s.discarded]
        return min(times) if times else None

    def exposure(self) -> float:
        """The distance from the live state to the nearest verified state."""
        return self.meter.distance_to_set(self.live, self.verified)

    def start_epoch(self, now: float, units: UnitSpace, *, at_any_state: bool = False) -> bool:
        """Install the weight table of a new epoch; return whether it was installed.

        A table is installed only at a verified state: there the exposure is
        zero under any weights, so the change of table cannot break the bound.
        ``at_any_state`` lifts this rule. It exists to measure what the rule
        prevents and has no place in operation.
        """
        self.advance(now)
        if self.live in self.verified:
            self.meter.install(units)
            self._set_anchor(self.live)
            self._confirm(now)
            return True
        if at_any_state:
            self.meter.install(units)
            self._set_anchor(self.anchor)
            return True
        return False

    def roll_back(self, now: float) -> float:
        """Return the network to the reference anchor; return the distance moved.

        This is the response to a rejected snapshot and to a live check that
        finds the real exposure above the budget.
        """
        distance = self.meter.distance(self.live, self.anchor)
        self._emit(now, "rollback", distance=round(distance, 9))
        self.rollbacks.append(distance)
        self.live = self.anchor
        self._set_anchor(self.anchor)
        for submission in self.pending:
            if not submission.plan:
                submission.discarded = True
        self._confirm(now)
        return distance

    def fall_back(self) -> float:
        """Return the network to the revert point; return the distance moved.

        The gateway does this on purpose when a device can no longer be
        refreshed, so that no device reverts alone.
        """
        disruption = self.meter.distance(self.live, self.revert_point)
        self._emit(None, "fallback", distance=round(disruption, 9))
        self.live = self.revert_point
        self._set_anchor(self.revert_point)
        for submission in self.pending:
            submission.discarded = True
        self._dirty.clear()
        return disruption

    def withdraw_confirmation(self, revert_point: Configuration, confirmed_at: float) -> None:
        """Take back a confirmation point that reached no device.

        ``revert_point`` and ``confirmed_at`` are those of the confirmation
        point before it, which the devices still hold.
        """
        self._emit(None, "confirmation_withdrawn")
        self.revert_point = revert_point
        self.confirmed_at = confirmed_at

    def crash(self) -> float:
        """Fail the gateway and every replica: devices fall back to the revert point.

        Returns the behavioural distance the fallback moves the network.
        """
        return self.fall_back()

    def _submit(self, now: float, config: Configuration, agent: str, plan: bool) -> Submission:
        verdict_at, timed_out = self.pipeline.submit(now, self.durations(config))
        self.least_delay = min(self.least_delay, verdict_at - now)
        self.largest_delay = max(self.largest_delay, verdict_at - now)
        certified = not timed_out and self.judge(config)
        submission = Submission(config, agent, now, verdict_at, certified, plan)
        self.pending.append(submission)
        return submission

    def _settle(self, submission: Submission) -> None:
        now = submission.verdict_at
        self._emit(now, "certificate", agent=submission.agent, certified=bool(submission.certified),
                   plan=submission.plan, delay=round(now - submission.taken_at, 6))
        if submission.certified:
            self.verified.add(submission.config)
            if submission.plan:
                self.plans.add(submission.config)
            elif self.live == submission.config:
                self._set_anchor(submission.config)
                self._confirm(now)
            elif (submission.taken_at >= self.confirmed_at
                  and self.meter.distance(self.live, submission.config) <= self.budget + _EPS):
                self._set_anchor(submission.config)
            return
        if submission.plan:
            return
        count = self.rejections[submission.agent] = self.rejections.get(submission.agent, 0) + 1
        if self.first_backoff is not None:
            self._blocked_until[submission.agent] = now + self.first_backoff * 2 ** (count - 1)
        self.roll_back(now)

    def _affordable(self, config: Configuration) -> bool:
        """The pricing rule: the joint distance to the reference anchor stays within budget."""
        return self.meter.distance(config, self.anchor) <= self.budget + _EPS

    def _protects(self, config: Configuration) -> bool:
        return not self.meter.touches_protected(self.live, config)

    def _charge(self, config: Configuration) -> None:
        """Called when a closed-loop change is admitted, before it becomes live."""

    def _set_anchor(self, config: Configuration) -> None:
        """Called whenever the network is known to sit within budget of ``config``."""
        self.anchor = config

    def _confirm(self, now: float) -> None:
        """A confirmation point: the live state is certified and becomes the revert point."""
        self._emit(now, "confirmation")
        self.revert_point = self.live
        self.confirmed_at = now
        self._dirty.clear()
