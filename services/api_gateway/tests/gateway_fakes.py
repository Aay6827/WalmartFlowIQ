"""Helpers: a gateway wired to in-memory fake upstreams."""
import httpx
from fastapi.testclient import TestClient

from api_gateway_service.app import REQUIRED_UPSTREAMS, create_app
from api_gateway_service.breaker import CircuitBreaker
from api_gateway_service.upstream import Upstream
from datetime import date

NAMES = list(REQUIRED_UPSTREAMS)


class Recorder:
    """Per-upstream handler that records requests and answers from a canned function."""

    def __init__(self, name, respond=None):
        self.name, self.requests = name, []
        self.respond = respond or (lambda request: httpx.Response(200, json={"from": name}))

    def __call__(self, request):
        self.requests.append(request)
        return self.respond(request)


def refuse(request):
    raise httpx.ConnectError("refused")


def slow(request):
    raise httpx.ReadTimeout("slow")


def gateway(responders=None, threshold=3, health=None, **kw):
    responders = responders or {}
    recorders = {n: Recorder(n, responders.get(n)) for n in NAMES}
    upstreams = {n: Upstream(n, f"http://{n}", 1.0, CircuitBreaker(threshold, 10.0),
                             transport=httpx.MockTransport(recorders[n])) for n in NAMES}
    targets = {n: f"http://{n}" for n in NAMES + ["feature"]}

    def health_handler(request):
        name = request.url.host
        if health and name in health:
            return health[name](request)
        return httpx.Response(200, json={"status": "ok"})

    app = create_app(upstreams, targets, httpx.Client(transport=httpx.MockTransport(health_handler)),
                     today=lambda: date(2026, 11, 28), **kw)
    return TestClient(app), recorders, upstreams
