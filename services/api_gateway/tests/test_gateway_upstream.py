import httpx
import pytest

from api_gateway_service.breaker import CircuitBreaker
from api_gateway_service.upstream import Upstream, UpstreamUnavailable


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def make(handler, threshold=3, reset=10.0, clock=None):
    events = []
    up = Upstream("forecast", "http://svc", 1.0,
                  CircuitBreaker(threshold, reset, clock or Clock()),
                  transport=httpx.MockTransport(handler),
                  observer=lambda name, outcome, seconds: events.append(outcome))
    return up, events


def test_success_passes_status_and_body_through():
    up, events = make(lambda r: httpx.Response(200, json={"a": 1}))
    r = up.request("GET", "/x", {"q": "1"}, request_id="rid-1")
    assert r.status == 200 and r.json() == {"a": 1} and events == ["ok"]


def test_request_id_and_params_are_forwarded():
    seen = []
    up, _ = make(lambda r: (seen.append(r), httpx.Response(200, json={}))[1])
    up.request("GET", "/x", {"q": "1"}, request_id="rid-1")
    assert seen[0].headers["x-request-id"] == "rid-1" and seen[0].url.params["q"] == "1"


def test_client_errors_pass_through_and_do_not_trip_the_breaker():
    up, events = make(lambda r: httpx.Response(409, json={"detail": "conflict"}), threshold=1)
    assert up.request("POST", "/x", json={}).status == 409
    assert up.breaker.state == "closed" and events == ["client_error"]


def test_get_is_retried_once_after_a_server_error():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(503) if len(calls) == 1 else httpx.Response(200, json={"ok": 1})

    up, events = make(handler)
    assert up.request("GET", "/x").status == 200
    assert len(calls) == 2 and events == ["server_error", "ok"]
    assert up.breaker.state == "closed"


def test_post_is_never_retried():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(503)

    up, _ = make(handler)
    assert up.request("POST", "/x", json={}).status == 503
    assert len(calls) == 1


def test_persistent_server_error_returns_the_last_response():
    up, _ = make(lambda r: httpx.Response(502, json={"detail": "bad gateway"}))
    r = up.request("GET", "/x")
    assert r.status == 502 and r.detail() == "bad gateway"


def test_timeout_raises_and_counts():
    def handler(request):
        raise httpx.ReadTimeout("slow")

    up, events = make(handler)
    with pytest.raises(UpstreamUnavailable) as exc:
        up.request("GET", "/x")
    assert exc.value.kind == "timeout" and exc.value.status == 504
    assert events == ["timeout", "timeout"]          # the read was retried once


def test_connection_failure_raises_unreachable():
    def handler(request):
        raise httpx.ConnectError("refused")

    up, _ = make(handler)
    with pytest.raises(UpstreamUnavailable) as exc:
        up.request("POST", "/x", json={})
    assert exc.value.kind == "unreachable" and exc.value.status == 502


def test_breaker_opens_and_short_circuits_without_calling_the_upstream():
    calls = []

    def handler(request):
        calls.append(1)
        raise httpx.ConnectError("refused")

    up, events = make(handler, threshold=3)
    for _ in range(3):
        with pytest.raises(UpstreamUnavailable):
            up.request("POST", "/x", json={})
    n = len(calls)
    with pytest.raises(UpstreamUnavailable) as exc:
        up.request("POST", "/x", json={})
    assert exc.value.kind == "circuit_open" and exc.value.status == 503
    assert exc.value.retry_after == 10 and len(calls) == n and events[-1] == "circuit_open"


def test_recovery_through_a_half_open_probe():
    clock = Clock()
    state = {"fail": True}

    def handler(request):
        if state["fail"]:
            raise httpx.ConnectError("refused")
        return httpx.Response(200, json={"ok": 1})

    up, _ = make(handler, threshold=1, reset=10, clock=clock)
    with pytest.raises(UpstreamUnavailable):
        up.request("POST", "/x", json={})
    assert up.breaker.state == "open"
    state["fail"] = False
    clock.t += 11
    assert up.request("POST", "/x", json={}).status == 200
    assert up.breaker.state == "closed"


def test_a_failed_first_attempt_is_not_masked_by_the_open_breaker_on_retry():
    up, _ = make(lambda r: httpx.Response(503, json={"detail": "down"}), threshold=1)
    r = up.request("GET", "/x")           # first attempt opens the breaker, retry is denied
    assert r.status == 503


def test_detail_extraction():
    up, _ = make(lambda r: httpx.Response(409, json={"detail": {"message": "insufficient", "available": 3}}))
    assert up.request("POST", "/x", json={}).detail() == "insufficient"
