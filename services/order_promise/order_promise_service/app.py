"""order-promise-service: delivery date and confidence for checkout."""
from __future__ import annotations

import time

from fastapi import FastAPI, HTTPException, Request, Response
from prometheus_client import (
    CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Histogram, generate_latest,
)

from flowiq_common import PromiseRequest

from .models import PromiseQuote
from .service import PromiseError, PromiseService


def create_app(service: PromiseService) -> FastAPI:
    registry = CollectorRegistry()
    quotes = Counter("flowiq_promise_quotes", "Promise quotes", ["outcome"], registry=registry)
    degraded = Counter("flowiq_promise_degraded", "Quotes made without a forecast",
                       registry=registry)
    buffered = Counter("flowiq_promise_buffer_days", "Quotes with a buffer day",
                       registry=registry)
    at_risk = Counter("flowiq_promise_at_risk", "Quotes flagged at risk", registry=registry)
    rerouted = Counter("flowiq_promise_rerouted", "Quotes routed away from at-risk stock",
                       registry=registry)
    upstream_errors = Counter("flowiq_promise_upstream_errors", "Inventory failures",
                              registry=registry)
    confidence = Histogram("flowiq_promise_confidence", "Quote confidence",
                           buckets=(0.5, 0.6, 0.7, 0.8, 0.85, 0.9, 0.95, 0.99, 1.0),
                           registry=registry)
    http_total = Counter("flowiq_http_requests", "HTTP requests", ["method", "path", "status"],
                         registry=registry)
    http_latency = Histogram("flowiq_http_request_duration_seconds", "HTTP latency",
                             ["method", "path"], registry=registry)

    app = FastAPI(title="order-promise-service", version="0.1.0")

    @app.middleware("http")
    async def observe(request: Request, call_next):
        started = time.perf_counter()
        response = await call_next(request)
        route = request.scope.get("route")
        path = route.path if route else "unmatched"
        http_total.labels(request.method, path, str(response.status_code)).inc()
        http_latency.labels(request.method, path).observe(time.perf_counter() - started)
        return response

    @app.get("/healthz")
    def healthz():
        return {"status": "ok"}

    @app.get("/metrics")
    def metrics():
        return Response(generate_latest(registry), media_type=CONTENT_TYPE_LATEST)

    @app.post("/v1/promise", response_model=PromiseQuote)
    def promise(req: PromiseRequest):
        try:
            quote = service.quote(req)
        except PromiseError as exc:
            if exc.status == 502:
                upstream_errors.inc()
            quotes.labels("insufficient_stock" if exc.status == 409 else "rejected").inc()
            if exc.status == 409:
                raise HTTPException(status_code=409, detail={
                    "message": exc.detail, "available": exc.available})
            raise HTTPException(status_code=exc.status, detail=exc.detail)
        quotes.labels("quoted").inc()
        confidence.observe(quote.confidence)
        if quote.degraded:
            degraded.inc()
        if quote.buffer_days:
            buffered.inc()
        if quote.at_risk:
            at_risk.inc()
        if quote.rerouted:
            rerouted.inc()
        return quote

    return app
