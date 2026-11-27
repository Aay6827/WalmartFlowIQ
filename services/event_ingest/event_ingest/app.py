"""event-ingest: validated, idempotent ingestion of eCommerce demand events."""
from __future__ import annotations

import time
from datetime import date
from typing import Annotated, Any

from fastapi import FastAPI, HTTPException, Query, Request, Response
from prometheus_client import (
    CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Histogram, generate_latest,
)
from pydantic import BaseModel, ValidationError

from flowiq_common import DemandEvent, InventorySnapshot

from .store import EventStore

DEFAULT_MAX_BATCH = 5000
MAX_RANGE_DAYS = 366


class RejectedItem(BaseModel):
    index: int
    error: str


class BatchResult(BaseModel):
    accepted: int
    duplicates: int
    rejected: list[RejectedItem]


class SingleResult(BaseModel):
    event_id: str
    duplicate: bool


class DailyAggregate(BaseModel):
    day: date
    search: int = 0
    add_to_cart: int = 0
    order_placed: int = 0
    order_cancelled: int = 0


class InventoryView(BaseModel):
    item_id: str
    node_id: str
    node_type: str
    day: date
    on_hand: int
    in_transit: int
    reserved: int
    available: int


def create_app(db_path: str = ":memory:", max_batch: int = DEFAULT_MAX_BATCH) -> FastAPI:
    store = EventStore(db_path)
    registry = CollectorRegistry()
    ingested = Counter("flowiq_ingest_events", "Events accepted", ["event_type"], registry=registry)
    duplicates = Counter("flowiq_ingest_duplicates", "Duplicate events ignored", registry=registry)
    rejected_total = Counter("flowiq_ingest_rejected", "Events rejected by validation", registry=registry)
    http_total = Counter("flowiq_http_requests", "HTTP requests", ["method", "path", "status"],
                         registry=registry)
    http_latency = Histogram("flowiq_http_request_duration_seconds", "HTTP latency",
                             ["method", "path"], registry=registry)

    app = FastAPI(title="event-ingest", version="0.1.0")
    app.state.store = store
    app.state.registry = registry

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
        return {"status": "ok", "events": store.count()}

    @app.get("/metrics")
    def metrics():
        return Response(generate_latest(registry), media_type=CONTENT_TYPE_LATEST)

    @app.post("/v1/events", response_model=SingleResult, status_code=201)
    def ingest_one(event: DemandEvent, response: Response):
        (inserted,) = store.insert_many([event])
        if inserted:
            ingested.labels(event.event_type.value).inc()
        else:
            duplicates.inc()
            response.status_code = 200
        return SingleResult(event_id=event.event_id, duplicate=not inserted)

    @app.post("/v1/events/batch", response_model=BatchResult)
    def ingest_batch(payload: list[dict[str, Any]]):
        if len(payload) > max_batch:
            raise HTTPException(status_code=413, detail=f"batch exceeds {max_batch} events")
        valid: list[DemandEvent] = []
        rejected: list[RejectedItem] = []
        for i, raw in enumerate(payload):
            try:
                valid.append(DemandEvent.model_validate(raw))
            except ValidationError as exc:
                err = exc.errors()[0]
                loc = ".".join(str(p) for p in err["loc"])
                rejected.append(RejectedItem(index=i, error=f"{loc}: {err['msg']}"))
        flags = store.insert_many(valid)
        accepted = 0
        for event, inserted in zip(valid, flags):
            if inserted:
                accepted += 1
                ingested.labels(event.event_type.value).inc()
        dup = len(valid) - accepted
        if dup:
            duplicates.inc(dup)
        if rejected:
            rejected_total.inc(len(rejected))
        return BatchResult(accepted=accepted, duplicates=dup, rejected=rejected)

    @app.get("/v1/aggregates/daily", response_model=list[DailyAggregate])
    def daily(
        item_id: Annotated[str, Query(pattern=r"^[A-Z0-9\-]+$")],
        start: date,
        end: date,
        region: Annotated[str | None, Query(min_length=2, max_length=40)] = None,
        node_id: Annotated[str | None, Query(pattern=r"^[A-Z0-9\-]+$")] = None,
    ):
        if end < start:
            raise HTTPException(status_code=422, detail="end must be on or after start")
        if (end - start).days + 1 > MAX_RANGE_DAYS:
            raise HTTPException(status_code=422, detail=f"range exceeds {MAX_RANGE_DAYS} days")
        return store.daily(item_id, start, end, region, node_id)

    @app.post("/v1/inventory/snapshots", response_model=BatchResult)
    def ingest_inventory(payload: list[dict[str, Any]]):
        if len(payload) > max_batch:
            raise HTTPException(status_code=413, detail=f"batch exceeds {max_batch} snapshots")
        valid: list[InventorySnapshot] = []
        rejected: list[RejectedItem] = []
        for i, raw in enumerate(payload):
            try:
                valid.append(InventorySnapshot.model_validate(raw))
            except ValidationError as exc:
                err = exc.errors()[0]
                loc = ".".join(str(p) for p in err["loc"])
                rejected.append(RejectedItem(index=i, error=f"{loc}: {err['msg']}"))
        applied = store.upsert_inventory(valid)
        return BatchResult(accepted=applied, duplicates=len(valid) - applied, rejected=rejected)

    @app.get("/v1/inventory/latest", response_model=InventoryView)
    def latest_inventory(
        item_id: Annotated[str, Query(pattern=r"^[A-Z0-9\-]+$")],
        node_id: Annotated[str, Query(pattern=r"^[A-Z0-9\-]+$")],
        as_of: date,
    ):
        row = store.latest_inventory(item_id, node_id, as_of)
        if row is None:
            raise HTTPException(status_code=404, detail="no inventory snapshot on or before as_of")
        return row

    return app