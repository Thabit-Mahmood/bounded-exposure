import random

import pytest

from bounded_exposure import Pipeline, Stage, TokenBucket, delay_bound, simulate


def shaped_arrivals(rng, count, burst, rate):
    """Arrival times that conform to a token bucket, with random idle gaps."""
    bucket = TokenBucket(burst, rate)
    now, arrivals = 0.0, []
    while len(arrivals) < count:
        if bucket.consume(now):
            arrivals.append(now)
            if rng.random() < 0.15:
                now += rng.random() * 3 * burst / rate
        else:
            now += 1.0 / (4 * rate)
    return arrivals


@pytest.mark.parametrize("seed", range(300))
def test_every_verdict_arrives_within_the_delay_bound(seed):
    rng = random.Random(seed)
    stages = [Stage(rng.randint(1, 5), rng.choice([0.5, 1.0, 2.0, 3.0, 7.0]))
              for _ in range(rng.randint(1, 4))]
    burst = rng.randint(1, 6)
    rate = min(s.rate for s in stages) * rng.choice([1.0, 0.9, 0.6])
    arrivals = shaped_arrivals(rng, 80, burst, rate)
    early = rng.choice([0.0, 0.05, 0.2, 0.5, 0.9])
    durations = [[s.timeout if rng.random() >= early else s.timeout * rng.random() * rng.choice([0, 1])
                  for _ in arrivals] for s in stages]
    bound = delay_bound([(s.workers, s.timeout) for s in stages], burst)

    verdicts = simulate(stages, arrivals, durations, in_order=True)
    assert max(v - a for v, a in zip(verdicts, arrivals)) <= bound + 1e-9

    pipeline = Pipeline(stages)
    online = [pipeline.submit(a, [durations[j][n] for j in range(len(stages))])[0]
              for n, a in enumerate(arrivals)]
    assert online == pytest.approx(verdicts)


def test_a_run_longer_than_the_timeout_is_cut_and_rejected():
    pipeline = Pipeline([Stage(1, 2.0), Stage(1, 3.0)])
    verdict_at, timed_out = pipeline.submit(0.0, [5.0, 1.0])
    assert timed_out and verdict_at == 2.0
    verdict_at, timed_out = pipeline.submit(0.0, [1.0, 1.0])
    assert not timed_out and verdict_at == 4.0


@pytest.mark.parametrize("seed", range(20))
def test_token_bucket_conforms_to_its_envelope(seed):
    rng = random.Random(seed)
    burst, rate = rng.randint(1, 5), rng.choice([0.25, 0.5, 1.0, 2.0])
    arrivals = shaped_arrivals(rng, 60, burst, rate)
    for i, start in enumerate(arrivals):
        for j in range(i, len(arrivals)):
            assert j - i + 1 <= burst + rate * (arrivals[j] - start) + 1e-9
