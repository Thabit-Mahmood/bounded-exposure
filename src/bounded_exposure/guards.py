"""Baseline guards: the pricing rules the joint price is compared against.

Every guard shares the gateway's machinery (shaper, verifier, anchor, rollback)
and differs only in how it decides whether a change is affordable. The safe
budget is always judged by the same yardstick: the true exposure of the live
network, which the experiments measure independently of the guard.
"""

from __future__ import annotations

from .distance import footprint
from .gateway import _EPS, Gateway
from .network import Configuration


class JointGate(Gateway):
    """The proposed guard: the joint behavioural distance to the reference anchor.

    Admission uses two tiers. The footprint tier needs no routing computation:
    it clears the protected check when the footprint of the change holds no
    protected unit, and it admits at once when the footprint, added to a
    running upper bound on the distance from the live state to the anchor, fits
    the budget. Otherwise the exact tier measures the joint state. Both tiers
    are sound, so they never change a decision, only how long it takes;
    ``tiers`` counts the admissions each tier priced.
    """

    def __init__(self, *args, footprint_tier: bool = True, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.footprint_tier = footprint_tier
        self.tiers = {"footprint": 0, "exact": 0}
        self._bound = 0.0
        self._price = 0.0
        self._tier = "exact"
        self._step: tuple | None = None
        self._footprint: frozenset = frozenset()

    def _local(self, config: Configuration) -> frozenset:
        """The footprint of the step from the live state to ``config``."""
        if self._step != (self.live, config):
            self._step = (self.live, config)
            self._footprint = footprint(self.meter.units, self.live, config)
        return self._footprint

    def _protects(self, config: Configuration) -> bool:
        if self.footprint_tier and self._local(config).isdisjoint(self.meter.units.protected):
            return True
        return super()._protects(config)

    def _affordable(self, config: Configuration) -> bool:
        if self.footprint_tier:
            self._price = self._bound + min(1.0, self.meter.units.weight_of(self._local(config)))
            if self._price <= self.budget + _EPS:
                self._tier = "footprint"
                return True
        self._price = self.meter.distance(config, self.anchor)
        self._tier = "exact"
        return self._price <= self.budget + _EPS

    def _charge(self, config: Configuration) -> None:
        self._bound = self._price
        self.tiers[self._tier] += 1

    def _set_anchor(self, config: Configuration) -> None:
        super()._set_anchor(config)
        self._bound = self.meter.distance(self.live, config)


class NoFailureGate(JointGate):
    """An ablation of the joint gate: its meter sees the network only with every link up.

    The caller builds the meter on units without failure scenarios. A change
    that alters behaviour only after a link has failed is then free, which
    isolates what metering the failure scenarios contributes.
    """


class VerifyAfter(Gateway):
    """No admission control: every change is admitted, verified afterwards and rolled back if rejected."""

    def _affordable(self, config: Configuration) -> bool:
        return True

    def _protects(self, config: Configuration) -> bool:
        return True


class PerActionRules(Gateway):
    """Rules checked per action: only changes to protected outcomes are refused."""

    def _affordable(self, config: Configuration) -> bool:
        return True


class IsolatedCap(Gateway):
    """Isolated pricing, the first rule of Theorem 2: each change is priced as if applied to the anchor alone."""

    def _affordable(self, config: Configuration) -> bool:
        alone = self.anchor.rebased(self.live, config)
        return self.meter.distance(alone, self.anchor) <= self.budget + _EPS


class CurrentStateCap(Gateway):
    """A cap per action on the current system: a change is priced by what it alters in the live state.

    No total is kept, so the cap bounds every step and not their sum. It is
    modelled on remediation frameworks that simulate each candidate action on a
    replica of the running system and gate it on its own estimated effect.
    """

    def _affordable(self, config: Configuration) -> bool:
        return self.meter.distance(self.live, config) <= self.budget + _EPS


class ChangeCounter(Gateway):
    """A token bucket on the number of changes admitted since the anchor last moved."""

    def __init__(self, *args, limit: int = 3, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.limit = limit
        self._count = 0

    def _affordable(self, config: Configuration) -> bool:
        return self._count < self.limit

    def _charge(self, config: Configuration) -> None:
        self._count += 1

    def _set_anchor(self, config: Configuration) -> None:
        super()._set_anchor(config)
        self._count = 0


class DeclaredLedger(Gateway):
    """A ledger of declared charges: the price of a change is its effect on the anchor alone.

    Charges add up against the budget, and a change that returns the network to
    an earlier state of the ledger is refunded the charges made since. It is
    modelled on cumulative risk budgets that charge each effect a price fixed
    by its type and refund a cancelled or compensated effect.
    """

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._trail: list[tuple[Configuration, float]] = []
        self._price = 0.0

    def _returns_to(self, config: Configuration) -> int | None:
        """The position in the trail of the state that ``config`` returns to, if any."""
        for position, (state, _) in enumerate(self._trail):
            if state == config:
                return position
        return None

    def _affordable(self, config: Configuration) -> bool:
        if self._returns_to(config) is not None:
            return True
        self._price = self.meter.distance(self.anchor.rebased(self.live, config), self.anchor)
        return sum(price for _, price in self._trail) + self._price <= self.budget + _EPS

    def _charge(self, config: Configuration) -> None:
        position = self._returns_to(config)
        if position is not None:
            del self._trail[position:]
        else:
            self._trail.append((self.live, self._price))

    def _set_anchor(self, config: Configuration) -> None:
        super()._set_anchor(config)
        position = self._returns_to(config)
        if position is not None:
            del self._trail[:position]
        elif self.live == config:
            self._trail = []
        else:
            self._trail = [(config, self.meter.distance(self.live, config))]


class AdditiveLedger(Gateway):
    """An additive ledger with exact prices: each step is charged its effect in context, and charges add up.

    This is the dependency-aware ledger of Theorem 2: it is sound, and it wastes
    budget on changes that cancel.
    """

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._spent = 0.0

    def _affordable(self, config: Configuration) -> bool:
        return self._spent + self.meter.distance(self.live, config) <= self.budget + _EPS

    def _charge(self, config: Configuration) -> None:
        self._spent += self.meter.distance(self.live, config)

    def _set_anchor(self, config: Configuration) -> None:
        super()._set_anchor(config)
        self._spent = self.meter.distance(self.live, config)


GUARDS = {
    "joint-gate": JointGate,
    "verify-after": VerifyAfter,
    "per-action-rules": PerActionRules,
    "current-state-cap": CurrentStateCap,
    "isolated-cap": IsolatedCap,
    "change-counter": ChangeCounter,
    "declared-ledger": DeclaredLedger,
    "additive-ledger": AdditiveLedger,
    "no-failure-gate": NoFailureGate,
}
