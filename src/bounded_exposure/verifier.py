"""Verifier pipeline: a token-bucket shaper in front of a tandem of stages.

Each stage has a fixed number of workers and a hard timeout, serves snapshots
first-in first-out, and releases its verdicts in submission order. The release
rule is what makes the closed-form delay bound hold with parallel workers.
"""

from __future__ import annotations

from dataclasses import dataclass
from heapq import heapify, heappop, heappush
from typing import Sequence

from .bounds import delay_bound


@dataclass(frozen=True)
class Stage:
    workers: int
    timeout: float

    @property
    def rate(self) -> float:
        return self.workers / self.timeout


class TokenBucket:
    """Shaper on verification work: at most ``burst + rate * t`` submissions in any window."""

    def __init__(self, burst: int, rate: float, start: float = 0.0) -> None:
        self.burst = burst
        self.rate = rate
        self._tokens = float(burst)
        self._time = start

    def available(self, now: float) -> bool:
        self._refill(now)
        return self._tokens >= 1.0 - 1e-12

    def consume(self, now: float) -> bool:
        if not self.available(now):
            return False
        self._tokens -= 1.0
        return True

    def _refill(self, now: float) -> None:
        if now < self._time:
            raise ValueError("time moves forwards")
        self._tokens = min(float(self.burst), self._tokens + (now - self._time) * self.rate)
        self._time = now


class Pipeline:
    """An online tandem of stages with in-order release at every stage."""

    def __init__(self, stages: Sequence[Stage]) -> None:
        self.stages = tuple(stages)
        self._free = [[0.0] * stage.workers for stage in self.stages]
        for free in self._free:
            heapify(free)
        self._released = [0.0] * len(self.stages)
        self._last_submission = 0.0

    def delay_bound(self, burst: float) -> float:
        return delay_bound([(s.workers, s.timeout) for s in self.stages], burst)

    def submit(self, now: float, durations: Sequence[float]) -> tuple[float, bool]:
        """Submit one snapshot; return its verdict time and whether a stage timed out.

        ``durations`` gives the run time the snapshot needs at each stage. A run
        longer than the stage timeout is cut at the timeout and counts as a
        rejection, and later stages are skipped.
        """
        if now < self._last_submission:
            raise ValueError("submissions must arrive in time order")
        self._last_submission = now
        time, timed_out = now, False
        for j, stage in enumerate(self.stages):
            run = 0.0 if timed_out else min(durations[j], stage.timeout)
            start = max(time, heappop(self._free[j]))
            heappush(self._free[j], start + run)
            time = self._released[j] = max(start + run, self._released[j])
            timed_out = timed_out or durations[j] > stage.timeout
        return time, timed_out


def simulate(stages: Sequence[Stage], arrivals: Sequence[float],
             durations: Sequence[Sequence[float]], in_order: bool = True) -> list[float]:
    """Replay a whole workload and return each snapshot's verdict time.

    ``durations[j][n]`` is the run time of snapshot ``n`` at stage ``j``. With
    ``in_order=False`` a stage releases each verdict as soon as its run ends, so
    snapshots may overtake one another; the delay bound then no longer holds.
    """
    times = list(arrivals)
    for j, stage in enumerate(stages):
        free = [0.0] * stage.workers
        heapify(free)
        released = 0.0
        out = [0.0] * len(times)
        for n in sorted(range(len(times)), key=lambda i: (times[i], i)):
            start = max(times[n], heappop(free))
            end = start + min(durations[j][n], stage.timeout)
            heappush(free, end)
            if in_order:
                end = released = max(end, released)
            out[n] = end
        times = out
    return times
