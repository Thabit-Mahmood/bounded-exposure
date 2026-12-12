"""Closed-form bounds proved in the letter, as plain functions.

All times share one unit. Budgets, distances and weights are fractions of the
total behaviour weight.
"""

from __future__ import annotations

from math import ceil, floor, log2
from typing import Sequence

_EPS = 1e-9


def delay_bound(stages: Sequence[tuple[int, float]], burst: float) -> float:
    """Worst-case certification delay of a pipeline with in-order release.

    ``stages`` lists ``(workers, timeout)`` per stage. Stage ``j`` then serves at
    least ``R_j (t - T_j)^+`` with ``R_j = workers / timeout`` and ``T_j =
    timeout``, and for work shaped by a token bucket of burst ``burst`` and rate
    at most ``min R_j`` the delay is at most ``sum T_j + burst / min R_j``.
    """
    return sum(timeout for _, timeout in stages) + burst / min(w / timeout for w, timeout in stages)


def distance_bound(budget: float, foresight: float, elapsed: float, least_delay: float) -> float:
    """Speed law: the farthest the network can be from its initially verified states.

    ``d(S(t), V0) <= B + (B + x) * floor(t / T_min)`` for any admission policy that
    keeps exposure within ``B``, any agent whose plans lie within ``x`` of the
    state live at their submission, and any verifier that never certifies sooner
    than ``T_min`` after submission.
    """
    return budget + (budget + foresight) * floor(elapsed / least_delay + _EPS)


def time_lower_bound(change: float, budget: float, foresight: float, least_delay: float) -> float:
    """The least time any policy needs to move the network by ``change``."""
    if change <= budget:
        return 0.0
    return least_delay * ceil((change - budget) / (budget + foresight) - _EPS)


def batch_and_wait_bound(change: float, budget: float, heaviest_unit: float, delay: float) -> float:
    """The time within which batch-and-wait completes a closed-loop change."""
    step = budget - heaviest_unit
    if step <= 0:
        raise ValueError("the budget must exceed the heaviest unit")
    return delay * (ceil(change / step - _EPS) - 1)


def crash_disruption_bound(budget: float, confirmation_interval: float, least_delay: float) -> float:
    """The largest distance to the revert point when every gateway replica fails."""
    return budget * (floor(confirmation_interval / least_delay + _EPS) + 1)


def incident_bound(period: float, first_backoff: float) -> int:
    """The most rejections an agent can cause in ``period`` under doubling back-off."""
    return floor(log2(1.0 + period / first_backoff) + _EPS) + 1
