"""allocation-service: cost-aware, idempotent, no-oversell order allocation."""
from __future__ import annotations

import time
from datetime import date

from fastapi import FastAPI, HTTPException, Request, Response
from prometheus_client import (
    CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Histogram, generate_latest,
)

from flowiq_common import AllocationRequest
from flowiq_common.network import REGIONS

from .models import (
    AllocationDecision, BatchAllocateRequest, BatchAllocateResponse, BatchSummary,
)
from .service import AllocationError, AllocationService, IdempotencyConflict


def create_app(service: AllocationService) -> FastAPI:
    registry = CollectorRegistry()
    orders_total = Counter("flowiq_allocation_orders", "Allocation decisions", ["status"],
                           registry=registry)
    replays = Counter("flowiq_allocation_replays", "Idempotent replays", registry=registry)
    split_orders = Counter("flowiq_allocation_split_orders", "Orders shipped from several DCs",
                           registry=registry)
    units = Counter("flowiq_allocation_units", "Units reserved", registry=registry)
    est_cost = Counter("flowiq_allocation_estimated_cost", "Estimated cost of new allocations",
                       registry=registry)
    upstream_errors = Counter("flowiq_allocation_upstream_errors", "Inventory failures",
                              registry=registry)
    http_total = Counter("flowiq_http_requests", "HTTP requests", ["method", "path", "status"],
                         registry=registry)
    http_latency = Histogram("flowiq_http_request_duration_seconds", "HTTP latency",
                             ["method", "path"], registry=registry)

    app = FastAPI(title="allocation-service", version="0.1.0")

    @app.middleware("http")
    async def observe(request: Request, call_next):
        started = time.perf_counter()
        response = await call_next(request)
        route = request.scope.get("route")
        path = route.path if route else "unmatched"
        http_total.labels(request.method, path, str(response.status_code)).inc()
        http_latency.labels(request.method, path).observe(time.perf_counter() - started)
        return response

    def check_region(order: AllocationRequest) -> None:
        if order.destination_region not in REGIONS:
            raise HTTPException(
                status_code=422,
                detail=f"unknown destination_region {order.destination_region!r}; "
                       f"expected one of {list(REGIONS)}")

    def run(fn):
        try:
            return fn()
        except IdempotencyConflict as exc:
            raise HTTPException(status_code=409,
                                detail=f"order_id {exc} was already used with a different request")
        except AllocationError as exc:
            if exc.status == 502:
                upstream_errors.inc()
            raise HTTPException(status_code=exc.status, detail=exc.detail)

    def record(d: AllocationDecision) -> None:
        if d.replayed:
            replays.inc()
            return
        orders_total.labels(d.status).inc()
        units.inc(sum(a.quantity for a in d.allocations))
        est_cost.inc(d.estimated_cost)
        if d.split:
            split_orders.inc()

    @app.get("/healthz")
    def healthz():
        return {"status": "ok"}

    @app.get("/metrics")
    def metrics():
        return Response(generate_latest(registry), media_type=CONTENT_TYPE_LATEST)

    @app.post("/v1/allocate", response_model=AllocationDecision, status_code=201)
    def allocate(order: AllocationRequest, as_of: date, response: Response):
        check_region(order)
        decision = run(lambda: service.allocate(order, as_of))
        record(decision)
        if decision.replayed:
            response.status_code = 200
        return decision

    @app.post("/v1/allocate/batch", response_model=BatchAllocateResponse)
    def allocate_batch(req: BatchAllocateRequest):
        ids = [o.order_id for o in req.orders]
        if len(ids) != len(set(ids)):
            raise HTTPException(status_code=422, detail="duplicate order_id in batch")
        for order in req.orders:
            check_region(order)
        decisions = run(lambda: service.allocate_batch(req.orders, req.as_of))
        for d in decisions:
            record(d)
        summary = BatchSummary(
            full=sum(d.status == "full" for d in decisions),
            partial=sum(d.status == "partial" for d in decisions),
            none=sum(d.status == "none" for d in decisions),
            split_orders=sum(d.split for d in decisions),
            units=sum(a.quantity for d in decisions for a in d.allocations),
            total_cost=round(sum(d.estimated_cost for d in decisions), 2),
            replayed=sum(d.replayed for d in decisions))
        return BatchAllocateResponse(as_of=req.as_of, decisions=decisions, summary=summary)

    @app.get("/v1/allocations/{order_id}", response_model=AllocationDecision)
    def get_allocation(order_id: str):
        decision = service.get(order_id)
        if decision is None:
            raise HTTPException(status_code=404, detail="unknown order_id")
        return decision

    @app.delete("/v1/allocations/{order_id}", status_code=204)
    def release_allocation(order_id: str):
        if not service.release(order_id):
            raise HTTPException(status_code=404, detail="unknown order_id")
        return Response(status_code=204)

    return app
