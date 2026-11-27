"""feature-service: point-in-time demand features served from event-ingest aggregates."""
from __future__ import annotations

import time
from datetime import date, timedelta
from typing import Annotated

from fastapi import FastAPI, HTTPException, Query, Request, Response
from prometheus_client import (
    CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Histogram, generate_latest,
)
from pydantic import BaseModel

from flowiq_features import (
    FEATURE_NAMES, MAX_HORIZON_DAYS, MIN_HISTORY_DAYS, DailyCounts, InsufficientHistory,
    PromoCalendar, build_features,
)

from .client import IngestClient, IngestUnavailable

ID_PATTERN = r"^[A-Z0-9\-]+$"


class FeatureRow(BaseModel):
    target_date: date
    features: dict[str, float]


class FeatureResponse(BaseModel):
    item_id: str
    node_id: str
    as_of: date
    feature_names: list[str]
    rows: list[FeatureRow]


def create_app(ingest: IngestClient, calendar: PromoCalendar, data_start: date) -> FastAPI:
    registry = CollectorRegistry()
    rows_served = Counter("flowiq_feature_rows", "Feature rows served", registry=registry)
    upstream_errors = Counter("flowiq_feature_upstream_errors", "event-ingest failures",
                              registry=registry)
    http_total = Counter("flowiq_http_requests", "HTTP requests", ["method", "path", "status"],
                         registry=registry)
    http_latency = Histogram("flowiq_http_request_duration_seconds", "HTTP latency",
                             ["method", "path"], registry=registry)

    app = FastAPI(title="feature-service", version="0.1.0")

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

    @app.get("/v1/features", response_model=FeatureResponse)
    def features(
        item_id: Annotated[str, Query(pattern=ID_PATTERN)],
        node_id: Annotated[str, Query(pattern=ID_PATTERN)],
        as_of: date,
        horizon_days: Annotated[int, Query(ge=1, le=MAX_HORIZON_DAYS)] = 14,
    ):
        if (as_of - data_start).days < MIN_HISTORY_DAYS:
            raise HTTPException(
                status_code=422,
                detail=f"insufficient history: need {MIN_HISTORY_DAYS} days before {as_of}, "
                       f"data starts {data_start}")
        try:
            raw = ingest.daily(item_id, node_id, as_of - timedelta(days=MIN_HISTORY_DAYS),
                               as_of - timedelta(days=1))
        except IngestUnavailable as exc:
            upstream_errors.inc()
            raise HTTPException(status_code=502, detail=f"event-ingest unavailable: {exc}")

        history = {
            date.fromisoformat(r["day"]): DailyCounts(
                search=r["search"], add_to_cart=r["add_to_cart"],
                order_placed=r["order_placed"], order_cancelled=r["order_cancelled"])
            for r in raw
        }
        try:
            rows = [
                FeatureRow(target_date=as_of + timedelta(days=step),
                           features=build_features(history, data_start, as_of,
                                                   as_of + timedelta(days=step), item_id, calendar))
                for step in range(horizon_days)
            ]
        except InsufficientHistory as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        rows_served.inc(len(rows))
        return FeatureResponse(item_id=item_id, node_id=node_id, as_of=as_of,
                               feature_names=list(FEATURE_NAMES), rows=rows)

    return app