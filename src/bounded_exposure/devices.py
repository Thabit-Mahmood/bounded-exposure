"""Devices behind the gateway: the revert-timer contract and its controller.

Every device offers one contract: commit a configuration behind a revert
timer, refresh the timer, confirm, or cancel. A level 2 device accepts further
commits while one is pending, as the confirmed commit of RFC 6241 does; a
level 1 device holds one pending commit at a time. A timeout or a cancel
restores the configuration from before the first pending commit.

The controller keeps the devices in step with a gateway. It sends each
admitted change to its device as a pending commit, confirms every device at a
confirmation point, refreshes pending commits as a heartbeat and, if a device
does not answer, cancels the pending commits of all the others, so that no
device reverts alone. A confirmation step begins with a heartbeat, so only a
device that falls silent inside the step, between its refresh and its
confirming commit, can revert alone. After each commit the controller can run
a live check: it meters the data plane it observes and rolls back if the real
exposure exceeds the budget.
"""

from __future__ import annotations

from typing import Callable, Mapping, Protocol

from .forwarding import NO_FAILURE, Behaviour, Unit, data_plane
from .gateway import _EPS, Decision, Gateway
from .network import Configuration, Link, Node, Topology


class Unreachable(Exception):
    """The device did not answer."""


class ContractError(Exception):
    """The device refused an operation its contract level does not allow."""


class Device(Protocol):
    """The contract the controller relies on; ``now`` is the controller's clock."""

    name: Node
    level: int

    def commit(self, now: float, part: tuple, timeout: float) -> None: ...
    def refresh(self, now: float, timeout: float) -> None: ...
    def confirm(self, now: float) -> None: ...
    def cancel(self, now: float) -> None: ...


class SimulatedDevice:
    """A device that keeps the contract in simulated time.

    ``enforce`` maps the configuration the device was given to the one it
    really applies. The identity models a faithful device; anything else is a
    model error, which only the live check and the digital twin can see.
    """

    def __init__(self, name: Node, part: tuple, level: int = 2,
                 enforce: Callable[[tuple], tuple] | None = None) -> None:
        self.name = name
        self.level = level
        self.running = part
        self.fallback: tuple | None = None
        self.deadline = float("inf")
        self.reachable = True
        self._enforce = enforce or (lambda part: part)

    @property
    def pending(self) -> bool:
        return self.fallback is not None

    def enforced(self) -> tuple:
        """The configuration the device really applies."""
        return self._enforce(self.running)

    def expire(self, now: float) -> bool:
        """Let the revert timer act; return whether the device reverted."""
        if self.pending and now >= self.deadline:
            self.running, self.fallback, self.deadline = self.fallback, None, float("inf")
            return True
        return False

    def _answer(self, now: float) -> None:
        self.expire(now)
        if not self.reachable:
            raise Unreachable(self.name)

    def commit(self, now: float, part: tuple, timeout: float) -> None:
        self._answer(now)
        if self.pending and self.level == 1:
            raise ContractError(f"{self.name} already holds a pending commit")
        if not self.pending:
            self.fallback = self.running
        self.running = part
        self.deadline = now + timeout

    def refresh(self, now: float, timeout: float) -> None:
        self._answer(now)
        if self.pending:
            self.deadline = now + timeout

    def confirm(self, now: float) -> None:
        self._answer(now)
        self.fallback, self.deadline = None, float("inf")

    def cancel(self, now: float) -> None:
        self._answer(now)
        if self.pending:
            self.running, self.fallback, self.deadline = self.fallback, None, float("inf")


def simulated_fleet(topology: Topology, config: Configuration,
                    levels: Mapping[Node, int] | None = None,
                    enforce: Mapping[Node, Callable[[tuple], tuple]] | None = None,
                    ) -> dict[Node, SimulatedDevice]:
    """One simulated device per router, each holding its part of ``config``."""
    levels, enforce = levels or {}, enforce or {}
    return {node: SimulatedDevice(node, config.device_part(node, topology), levels.get(node, 2),
                                  enforce.get(node)) for node in topology.nodes}


class Controller:
    """Keeps a fleet of devices in step with a gateway.

    Parameters
    ----------
    gateway:
        The admission gateway; the controller is its only caller.
    devices:
        One device per router of the gateway's topology.
    confirm_timeout:
        The revert timer given to every pending commit and every refresh.
    observe:
        Returns the behaviour of every unit as the network really forwards it
        in the scenario it is in. With it, a live check follows every
        admitted commit.
    replicas:
        Standby copies of the controller. With at least one, a controller
        failure in the middle of a step is finished by a standby.
    rpc_time:
        The time one device operation takes. Devices are refreshed one after
        another, so their revert timers end this far apart.
    """

    def __init__(self, gateway: Gateway, devices: Mapping[Node, Device], *,
                 confirm_timeout: float,
                 observe: Callable[[], Mapping[Unit, Behaviour]] | None = None,
                 replicas: int = 0, rpc_time: float = 0.0) -> None:
        self.gateway = gateway
        self.devices = dict(devices)
        self.topology = gateway.meter.units.topology
        self.confirm_timeout = confirm_timeout
        self.observe = observe
        self.replicas = replicas
        self.rpc_time = rpc_time
        self.failed: frozenset[Link] = NO_FAILURE
        self.alive = True
        self.takeovers = 0
        self.abandoned = 0
        self.split_confirmations = 0
        self.live_rollbacks: list[tuple[float, float]] = []
        self.fail_after_confirms: int | None = None
        self._view = {name: gateway.live.device_part(name, self.topology) for name in self.devices}
        self._pending: set[Node] = set()
        self._confirmation = gateway.confirmed_at
        self._revert = gateway.revert_point

    # ------------------------------------------------------------ agent side

    @property
    def live(self) -> Configuration:
        return self.gateway.live

    @property
    def verified(self) -> set[Configuration]:
        return self.gateway.verified

    @property
    def meter(self):
        return self.gateway.meter

    @property
    def budget(self) -> float:
        return self.gateway.budget

    def propose(self, now: float, config: Configuration, agent: str = "agent") -> Decision:
        """Pass a proposal to the gateway and carry its decision out on the devices.

        If a device does not answer, the network falls back to the revert
        point and the proposal counts as refused.
        """
        self._check_alive()
        abandoned = self.abandoned
        decision = self.gateway.propose(now, config, agent)
        self._sync(now)
        if self.abandoned != abandoned:
            return Decision.UNREACHABLE
        if decision is Decision.ADMITTED and self.observe is not None and self.alive:
            self.live_check(now)
        return decision

    def submit_plan(self, now: float, config: Configuration, agent: str = "agent") -> float | None:
        self._check_alive()
        verdict = self.gateway.submit_plan(now, config, agent)
        self._sync(now)
        return verdict

    def advance(self, now: float) -> None:
        """Process the verdicts due by ``now`` and carry out any rollback."""
        self._check_alive()
        self.gateway.advance(now)
        self._sync(now)

    # ----------------------------------------------------------- device side

    def heartbeat(self, now: float) -> bool:
        """Refresh every pending commit; return whether all devices answered.

        With an ``observe`` function, the live check runs again while any
        commit is pending.

        If one cannot be refreshed, the pending commits of all the others are
        cancelled at once and the gateway falls back to the revert point.
        """
        self._check_alive()
        abandoned = self.abandoned
        try:
            for position, name in enumerate(sorted(self._pending)):
                self.devices[name].refresh(now + position * self.rpc_time, self.confirm_timeout)
            if self.observe is not None and self._pending:
                # Routers take time to act on a commit, so a fault can show after
                # the check that follows admission. Every heartbeat checks again.
                self.live_check(now)
        except Unreachable:
            self._abandon(now)
        return self.abandoned == abandoned

    def live_check(self, now: float) -> float:
        """Meter the observed data plane against the anchor; roll back above the budget.

        Returns the real exposure in the scenario the network is in.
        """
        observed = self.observe()
        expected = data_plane(self.topology, self.gateway.anchor, self.failed)
        units = self.gateway.meter.units
        exposure = units.weight_of(u for u in units.weights if observed[u] != expected[u])
        if exposure > self.gateway.budget + _EPS:
            self.gateway.roll_back(now)
            self.live_rollbacks.append((now, exposure))
            self._sync(now)
        return exposure

    def kill(self) -> None:
        """Fail the controller. With a standby the fleet is taken over at once."""
        if self.replicas > 0:
            self.replicas -= 1
            self.takeovers += 1
        else:
            self.alive = False

    def _check_alive(self) -> None:
        if not self.alive:
            raise RuntimeError("the controller and all its replicas have failed")

    def _abandon(self, now: float) -> None:
        """Cancel every pending commit and fall back to the revert point the devices hold.

        A confirmation point the gateway has reached and no device has been
        told of is taken back first, so the gateway and the devices fall back
        to the same state.
        """
        for name in sorted(self._pending):
            try:
                self.devices[name].cancel(now)
            except Unreachable:
                pass
        if self.gateway.revert_point != self._revert or self.gateway.confirmed_at != self._confirmation:
            self.gateway.withdraw_confirmation(self._revert, self._confirmation)
        self.gateway.fall_back()
        self.abandoned += 1
        self._pending.clear()
        self._view = {name: self.gateway.live.device_part(name, self.topology)
                      for name in self.devices}

    def _sync(self, now: float) -> None:
        """Bring the devices to the gateway's live state; confirm at a confirmation point.

        A device that does not answer a commit is handled as one that cannot
        be refreshed: every pending commit is cancelled and the gateway falls
        back. A confirmation step begins with a refresh of every pending
        commit and goes on only if every device answered. A device that falls
        silent after that is skipped, the others are confirmed, and the next
        heartbeat finds it.
        """
        target = self.gateway.live
        confirming = (self.gateway.confirmed_at != self._confirmation
                      or self.gateway.revert_point != self._revert)
        try:
            for name in sorted(self.devices):
                part = target.device_part(name, self.topology)
                if part == self._view[name]:
                    continue
                device = self.devices[name]
                if name in self._pending and device.level == 1:
                    device.cancel(now)
                    self._pending.discard(name)
                    self._view[name] = self._revert.device_part(name, self.topology)
                    if part == self._view[name]:
                        continue
                device.commit(now, part, self.confirm_timeout)
                self._pending.add(name)
                self._view[name] = part
            if confirming:
                for position, name in enumerate(sorted(self._pending)):
                    self.devices[name].refresh(now + position * self.rpc_time, self.confirm_timeout)
        except Unreachable:
            self._abandon(now)
            return
        if confirming:
            sent, silent = 0, False
            for name in sorted(self._pending):
                if self.fail_after_confirms is not None and sent == self.fail_after_confirms:
                    self.fail_after_confirms = None
                    self.kill()
                    if not self.alive:
                        return
                try:
                    self.devices[name].confirm(now)
                except Unreachable:
                    silent = True
                    continue
                self._pending.discard(name)
                sent += 1
            self.split_confirmations += silent
            self._confirmation, self._revert = self.gateway.confirmed_at, self.gateway.revert_point


def network_state(devices: Mapping[Node, SimulatedDevice], now: float | None = None) -> Configuration:
    """The configuration the simulated devices hold, after their timers acted up to ``now``."""
    if now is not None:
        for device in devices.values():
            device.expire(now)
    return Configuration.assemble(device.running for device in devices.values())


def enforced_state(devices: Mapping[Node, SimulatedDevice]) -> Configuration:
    """The configuration the simulated devices really enforce.

    A faulty device makes it differ from the configuration the device holds.
    """
    return Configuration.assemble(device.enforced() for device in devices.values())


def observed_plane(topology: Topology, devices: Mapping[Node, SimulatedDevice],
                   failed: frozenset[Link] = NO_FAILURE) -> Mapping[Unit, Behaviour]:
    """What the simulated network really forwards: the plane of the enforced configuration."""
    return data_plane(topology, enforced_state(devices), failed)
