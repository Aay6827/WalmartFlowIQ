import pytest

from api_gateway_service.breaker import CircuitBreaker
from api_gateway_service.ratelimit import RateLimiter


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def breaker(threshold=3, reset=10.0):
    clock = Clock()
    return CircuitBreaker(threshold, reset, clock), clock


def test_starts_closed_and_allows():
    b, _ = breaker()
    assert b.state == "closed" and b.allow()


def test_opens_after_consecutive_failures():
    b, _ = breaker(3)
    for _ in range(2):
        b.record_failure()
    assert b.state == "closed"
    b.record_failure()
    assert b.state == "open" and not b.allow()


def test_success_resets_the_failure_count():
    b, _ = breaker(3)
    b.record_failure(); b.record_failure(); b.record_success()
    b.record_failure(); b.record_failure()
    assert b.state == "closed"


def test_half_open_after_the_reset_timeout_lets_one_probe_through():
    b, clock = breaker(1, 10)
    b.record_failure()
    clock.t += 9.9
    assert b.state == "open" and not b.allow()
    clock.t += 0.2
    assert b.state == "half_open"
    assert b.allow() is True
    assert b.allow() is False        # only one probe at a time


def test_successful_probe_closes_the_breaker():
    b, clock = breaker(1, 10)
    b.record_failure(); clock.t += 11
    assert b.allow()
    b.record_success()
    assert b.state == "closed" and b.allow()


def test_failed_probe_reopens_for_a_full_timeout():
    b, clock = breaker(1, 10)
    b.record_failure(); clock.t += 11
    assert b.allow()
    b.record_failure()
    assert b.state == "open"
    clock.t += 9
    assert b.state == "open"
    clock.t += 2
    assert b.state == "half_open"


def test_retry_after_counts_down():
    b, clock = breaker(1, 10)
    assert b.retry_after() == 0
    b.record_failure()
    assert b.retry_after() == 10
    clock.t += 4
    assert b.retry_after() == 6


def test_invalid_configuration_is_rejected():
    with pytest.raises(ValueError):
        CircuitBreaker(0)
    with pytest.raises(ValueError):
        CircuitBreaker(1, 0)


# --- rate limiter ----------------------------------------------------------------------

def limiter(rate=2.0, burst=3):
    clock = Clock()
    return RateLimiter(rate, burst, clock), clock


def test_burst_is_allowed_then_blocked():
    rl, _ = limiter()
    assert [rl.allow("a")[0] for _ in range(4)] == [True, True, True, False]


def test_retry_after_reflects_the_refill_rate():
    rl, _ = limiter(rate=2.0, burst=1)
    rl.allow("a")
    ok, retry = rl.allow("a")
    assert not ok and retry == 1


def test_tokens_refill_over_time_up_to_the_burst():
    rl, clock = limiter(rate=2.0, burst=3)
    for _ in range(3):
        rl.allow("a")
    assert not rl.allow("a")[0]
    clock.t += 0.5                     # one token
    assert rl.allow("a")[0] and not rl.allow("a")[0]
    clock.t += 100                     # long idle never exceeds the burst
    assert [rl.allow("a")[0] for _ in range(4)] == [True, True, True, False]


def test_clients_have_separate_buckets():
    rl, _ = limiter(burst=1)
    assert rl.allow("a")[0] and not rl.allow("a")[0]
    assert rl.allow("b")[0]


def test_stale_buckets_are_evicted():
    clock = Clock()
    rl = RateLimiter(1.0, 1, clock, max_keys=2)
    for key in ("a", "b"):
        rl.allow(key)
    clock.t += 10
    rl.allow("c")
    assert set(rl._buckets) == {"c"}


def test_invalid_limiter_configuration_is_rejected():
    with pytest.raises(ValueError):
        RateLimiter(0, 1)
    with pytest.raises(ValueError):
        RateLimiter(1, 0)
