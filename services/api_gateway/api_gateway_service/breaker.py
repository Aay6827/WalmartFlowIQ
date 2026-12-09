"""Circuit breaker: stop calling an upstream that keeps failing, then probe it again."""
from __future__ import annotations

import math
import threading
import time
from typing import Callable


class CircuitBreaker:
    """closed -> open after N consecutive failures -> half_open after reset_timeout.

    In half_open exactly one probe call is let through. Its success closes the breaker,
    its failure re-opens it for another reset_timeout.
    """

    def __init__(self, failure_threshold: int = 5, reset_timeout: float = 10.0,
                 clock: Callable[[], float] = time.monotonic) -> None:
        if failure_threshold < 1 or reset_timeout <= 0:
            raise ValueError("failure_threshold must be >= 1 and reset_timeout > 0")
        self._threshold, self._reset, self._clock = failure_threshold, reset_timeout, clock
        self._lock = threading.Lock()
        self._failures = 0
        self._opened_at: float | None = None
        self._probe_in_flight = False

    def _state(self) -> str:
        if self._opened_at is None:
            return "closed"
        if self._clock() - self._opened_at >= self._reset:
            return "half_open"
        return "open"

    @property
    def state(self) -> str:
        with self._lock:
            return self._state()

    def allow(self) -> bool:
        with self._lock:
            state = self._state()
            if state == "closed":
                return True
            if state == "open" or self._probe_in_flight:
                return False
            self._probe_in_flight = True
            return True

    def record_success(self) -> None:
        with self._lock:
            self._failures, self._opened_at, self._probe_in_flight = 0, None, False

    def record_failure(self) -> None:
        with self._lock:
            self._probe_in_flight = False
            if self._opened_at is not None:      # a failed half-open probe
                self._opened_at = self._clock()
                return
            self._failures += 1
            if self._failures >= self._threshold:
                self._opened_at = self._clock()

    def retry_after(self) -> int:
        with self._lock:
            if self._opened_at is None:
                return 0
            return max(1, math.ceil(self._reset - (self._clock() - self._opened_at)))
