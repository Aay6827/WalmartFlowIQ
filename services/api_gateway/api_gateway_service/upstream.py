"""One upstream service: timeout, one retry for reads, circuit breaker, request-id forwarding."""
from __future__ import annotations

import json as jsonlib
import time
from dataclasses import dataclass
from typing import Callable

import httpx

from .breaker import CircuitBreaker


@dataclass
class UpstreamResponse:
    status: int
    content: bytes
    media_type: str

    def json(self):
        return jsonlib.loads(self.content)

    def detail(self) -> str:
        try:
            body = self.json()
        except ValueError:
            return self.content.decode("utf-8", "replace")[:200]
        if isinstance(body, dict) and "detail" in body:
            d = body["detail"]
            if isinstance(d, dict) and "message" in d:
                return str(d["message"])
            return d if isinstance(d, str) else jsonlib.dumps(d)
        return jsonlib.dumps(body)[:200]


class UpstreamUnavailable(Exception):
    """The upstream could not be reached (kind: circuit_open, timeout or unreachable)."""

    STATUS = {"circuit_open": 503, "timeout": 504, "unreachable": 502}

    def __init__(self, upstream: str, kind: str, retry_after: int | None = None) -> None:
        super().__init__(f"{upstream}: {kind}")
        self.upstream, self.kind, self.retry_after = upstream, kind, retry_after

    @property
    def status(self) -> int:
        return self.STATUS[self.kind]

    @property
    def detail(self) -> str:
        if self.kind == "circuit_open":
            return f"{self.upstream} is temporarily unavailable (circuit open)"
        if self.kind == "timeout":
            return f"{self.upstream} timed out"
        return f"{self.upstream} is unreachable"


class Upstream:
    def __init__(self, name: str, base_url: str, timeout: float, breaker: CircuitBreaker,
                 transport: httpx.BaseTransport | None = None,
                 observer: Callable[[str, str, float], None] | None = None) -> None:
        self.name, self.breaker = name, breaker
        self._client = httpx.Client(base_url=base_url, timeout=timeout, transport=transport)
        self._observe = observer or (lambda upstream, outcome, seconds: None)

    def request(self, method: str, path: str, params: dict | None = None, json=None,
                request_id: str | None = None) -> UpstreamResponse:
        """HTTP status codes come back as responses; only transport failures raise.

        5xx responses and transport errors count against the breaker. Reads (GET) get one
        retry. Writes are never retried.
        """
        headers = {"X-Request-ID": request_id} if request_id else {}
        attempts = 2 if method == "GET" else 1
        last_response: UpstreamResponse | None = None
        last_error: UpstreamUnavailable | None = None
        for attempt in range(attempts):
            if not self.breaker.allow():
                if attempt == 0:
                    self._observe(self.name, "circuit_open", 0.0)
                    raise UpstreamUnavailable(self.name, "circuit_open", self.breaker.retry_after())
                break
            started = time.perf_counter()
            try:
                r = self._client.request(method, path, params=params, json=json, headers=headers)
            except httpx.TimeoutException:
                self.breaker.record_failure()
                self._observe(self.name, "timeout", time.perf_counter() - started)
                last_error = UpstreamUnavailable(self.name, "timeout")
                continue
            except httpx.HTTPError:
                self.breaker.record_failure()
                self._observe(self.name, "unreachable", time.perf_counter() - started)
                last_error = UpstreamUnavailable(self.name, "unreachable")
                continue
            response = UpstreamResponse(r.status_code, r.content,
                                        r.headers.get("content-type", "application/json"))
            seconds = time.perf_counter() - started
            if r.status_code >= 500:
                self.breaker.record_failure()
                self._observe(self.name, "server_error", seconds)
                last_response, last_error = response, None
                continue
            self.breaker.record_success()
            self._observe(self.name, "ok" if r.status_code < 400 else "client_error", seconds)
            return response
        if last_response is not None:
            return last_response
        assert last_error is not None
        raise last_error
