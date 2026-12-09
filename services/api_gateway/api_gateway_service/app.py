"""api-gateway-service: the single entry point for the FlowIQ platform."""
from __future__ import annotations

import hmac
import re
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from typing import Annotated, Callable

import httpx
from fastapi import Body, FastAPI, Query, Request, Response
from fastapi.responses import JSONResponse
from prometheus_client import (
    CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Gauge, Histogram, generate_latest,
)

from .overview import build_overview
from .ratelimit import RateLimiter
from .upstream import Upstream, UpstreamResponse, UpstreamUnavailable

ID_PATTERN = r"^[A-Z0-9\-]+$"
NODE_PATTERN = r"^DC-[A-Z]{3}$"
REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._\-]{1,64}$")
OPEN_PATHS = {"/healthz", "/metrics"}
MAX_BODY_BYTES = 64 * 1024
BREAKER_VALUE = {"closed": 0, "half_open": 1, "open": 2}
REQUIRED_UPSTREAMS = ("inventory", "forecast", "replenishment", "allocation", "promise", "copilot")


def create_app(upstreams: dict[str, Upstream], health_targets: dict[str, str],
               health_client: httpx.Client | None = None, api_keys: set[str] | None = None,
               limiter: RateLimiter | None = None,
               today: Callable[[], date] = date.today) -> FastAPI:
    missing = [n for n in REQUIRED_UPSTREAMS if n not in upstreams]
    if missing:
        raise ValueError(f"missing upstreams: {missing}")
    api_keys = api_keys or set()
    health_client = health_client or httpx.Client(timeout=2.0)

    registry = CollectorRegistry()
    http_total = Counter("flowiq_gateway_requests", "Gateway requests",
                         ["method", "path", "status"], registry=registry)
    http_latency = Histogram("flowiq_gateway_request_duration_seconds", "Gateway latency",
                             ["method", "path"], registry=registry)
    upstream_calls = Counter("flowiq_gateway_upstream_calls", "Calls to upstream services",
                             ["upstream", "outcome"], registry=registry)
    upstream_latency = Histogram("flowiq_gateway_upstream_seconds", "Upstream latency",
                                 ["upstream"], registry=registry)
    breaker_state = Gauge("flowiq_gateway_breaker_state",
                          "Circuit breaker state (0 closed, 1 half-open, 2 open)", ["upstream"],
                          registry=registry)
    rejected = Counter("flowiq_gateway_rejected", "Requests rejected before routing", ["reason"],
                       registry=registry)
    degraded = Counter("flowiq_gateway_overview_degraded", "Overview responses with a failed "
                       "section", registry=registry)

    def observe_upstream(name: str, outcome: str, seconds: float) -> None:
        upstream_calls.labels(name, outcome).inc()
        if seconds:
            upstream_latency.labels(name).observe(seconds)

    for up in upstreams.values():
        up._observe = observe_upstream

    app = FastAPI(title="api-gateway-service", version="0.1.0")

    def error(status: int, detail: str, request_id: str, headers: dict | None = None):
        return JSONResponse({"detail": detail, "request_id": request_id}, status_code=status,
                            headers=headers)

    @app.middleware("http")
    async def edge(request: Request, call_next):
        started = time.perf_counter()
        incoming = request.headers.get("x-request-id", "")
        request_id = incoming if REQUEST_ID_RE.match(incoming) else uuid.uuid4().hex
        request.state.request_id = request_id
        path = request.url.path
        response = None
        if path not in OPEN_PATHS:
            key = request.headers.get("x-api-key", "")
            if api_keys and not any(hmac.compare_digest(key, k) for k in api_keys):
                rejected.labels("unauthorized").inc()
                response = error(401, "missing or invalid API key", request_id)
            elif int(request.headers.get("content-length") or 0) > MAX_BODY_BYTES:
                rejected.labels("too_large").inc()
                response = error(413, "request body too large", request_id)
            elif limiter is not None:
                ok, retry = limiter.allow(key or (request.client.host if request.client else "?"))
                if not ok:
                    rejected.labels("rate_limited").inc()
                    response = error(429, "rate limit exceeded", request_id,
                                     {"Retry-After": str(retry)})
        if response is None:
            response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        route = request.scope.get("route")
        label = route.path if route else "unmatched"
        http_total.labels(request.method, label, str(response.status_code)).inc()
        http_latency.labels(request.method, label).observe(time.perf_counter() - started)
        return response

    def forward(request: Request, upstream: str, method: str, path: str,
                json=None) -> Response:
        params = dict(request.query_params)
        try:
            r: UpstreamResponse = upstreams[upstream].request(
                method, path, params or None, json, request.state.request_id)
        except UpstreamUnavailable as exc:
            headers = {"X-Upstream": exc.upstream}
            if exc.retry_after:
                headers["Retry-After"] = str(exc.retry_after)
            return error(exc.status, exc.detail, request.state.request_id, headers)
        return Response(content=r.content, status_code=r.status, media_type=r.media_type,
                        headers={"X-Upstream": upstream})

    @app.get("/healthz")
    def healthz():
        return {"status": "ok"}

    @app.get("/metrics")
    def metrics():
        for name, up in upstreams.items():
            breaker_state.labels(name).set(BREAKER_VALUE[up.breaker.state])
        return Response(generate_latest(registry), media_type=CONTENT_TYPE_LATEST)

    @app.get("/v1/health/all")
    def health_all(request: Request):
        def probe(item):
            name, url = item
            try:
                r = health_client.get(f"{url}/healthz")
                return name, {"up": r.status_code == 200, "status": r.status_code}
            except httpx.HTTPError as exc:
                return name, {"up": False, "error": exc.__class__.__name__}

        with ThreadPoolExecutor(max_workers=max(len(health_targets), 1)) as pool:
            services = dict(pool.map(probe, health_targets.items()))
        breakers = {n: u.breaker.state for n, u in upstreams.items()}
        return {"request_id": request.state.request_id,
                "status": "ok" if all(s["up"] for s in services.values()) else "degraded",
                "services": services, "breakers": breakers}

    @app.get("/v1/inventory/latest")
    def inventory_latest(request: Request):
        return forward(request, "inventory", "GET", "/v1/inventory/latest")

    @app.get("/v1/forecast")
    def forecast(request: Request):
        return forward(request, "forecast", "GET", "/v1/forecast")

    @app.get("/v1/replenishment")
    def replenishment(request: Request):
        return forward(request, "replenishment", "GET", "/v1/replenishment")

    @app.post("/v1/promise")
    def promise(request: Request, payload: Annotated[dict, Body()]):
        return forward(request, "promise", "POST", "/v1/promise", payload)

    @app.post("/v1/ask")
    def ask(request: Request, payload: Annotated[dict, Body()]):
        return forward(request, "copilot", "POST", "/v1/ask", payload)

    @app.post("/v1/allocate")
    def allocate(request: Request, payload: Annotated[dict, Body()]):
        return forward(request, "allocation", "POST", "/v1/allocate", payload)

    @app.get("/v1/allocations/{order_id}")
    def get_allocation(request: Request, order_id: str):
        return forward(request, "allocation", "GET", f"/v1/allocations/{order_id}")

    @app.delete("/v1/allocations/{order_id}")
    def release_allocation(request: Request, order_id: str):
        return forward(request, "allocation", "DELETE", f"/v1/allocations/{order_id}")

    @app.get("/v1/overview")
    def overview(
        request: Request,
        item_id: Annotated[str, Query(pattern=ID_PATTERN)],
        node_id: Annotated[str, Query(pattern=NODE_PATTERN)],
        as_of: date | None = None,
        pincode: Annotated[str | None, Query(pattern=r"^\d{6}$")] = None,
        quantity: Annotated[int, Query(ge=1, le=1000)] = 1,
    ):
        body = build_overview(upstreams, item_id, node_id, as_of or today(), pincode, quantity,
                              request.state.request_id)
        if body["degraded"]:
            degraded.inc()
        if all(not s["ok"] for s in body["sections"].values()):
            return JSONResponse(body, status_code=502)
        return body

    return app
