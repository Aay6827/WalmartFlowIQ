"""Token-bucket rate limiter, one bucket per client key."""
from __future__ import annotations

import math
import threading
import time
from typing import Callable


class RateLimiter:
    def __init__(self, rate_per_second: float, burst: int,
                 clock: Callable[[], float] = time.monotonic, max_keys: int = 10_000) -> None:
        if rate_per_second <= 0 or burst < 1:
            raise ValueError("rate_per_second must be > 0 and burst >= 1")
        self._rate, self._burst, self._clock, self._max_keys = rate_per_second, burst, clock, max_keys
        self._lock = threading.Lock()
        self._buckets: dict[str, tuple[float, float]] = {}  # key -> (tokens, last_seen)

    def allow(self, key: str) -> tuple[bool, int]:
        """Return (allowed, retry_after_seconds). One token per request."""
        with self._lock:
            now = self._clock()
            tokens, last = self._buckets.get(key, (float(self._burst), now))
            tokens = min(float(self._burst), tokens + (now - last) * self._rate)
            if tokens >= 1.0:
                self._buckets[key] = (tokens - 1.0, now)
                self._evict(now)
                return True, 0
            self._buckets[key] = (tokens, now)
            return False, max(1, math.ceil((1.0 - tokens) / self._rate))

    def _evict(self, now: float) -> None:
        if len(self._buckets) <= self._max_keys:
            return
        full_after = self._burst / self._rate
        stale = [k for k, (_, seen) in self._buckets.items() if now - seen >= full_after]
        for k in stale:
            del self._buckets[k]
