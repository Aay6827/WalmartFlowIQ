"""replenishment-service: (s, S) replenishment decisions from calibrated quantile forecasts."""
from __future__ import annotations

import time
from datetime import date, timedelta
from typing import Annotated, Literal

from fastapi import FastAPI, HTTPException, Query, Request, Response
from prometheus_client import (
    CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Histogram, generate_latest,
)
from pydantic import BaseModel, Field

from flowiq_common import ReplenishmentRecommendation

from .clients import ForecastClient, InventoryClient, UpstreamError, UpstreamRejected
from .policy import InsufficientForecast, PolicyParams, Position, compute

ID_PATTERN = r"^[A-Z0-9\-]+$"


class Recommendation(ReplenishmentRecommendation):
    as_of: date
    action: Literal["order", "hold"]
    inventory_position: int
    order_up_to: int
    lead_time_days: int
    review_period_days: int
    mean_daily_demand: float
    days_of_cover: float | None
    forecast_model_version: str


class Pair(BaseModel):
    item_id: Annotated[str, Field(pattern=ID_PATTERN)]
    node_id: Annotated[str, Field(pattern=ID_PATTERN)]


class BatchRequest(BaseModel):
    as_of: date
    pairs: list[Pair] = Field(min_length=1, max_length=500)
    service_level: float = Field(default=0.95, ge=0.5, le=0.999)
    lead_time_days: int = Field(default=4, ge=1, le=21)
    review_period_days: int = Field(default=1, ge=1, le=7)
    lead_time_std_days: float | None = Field(default=None, ge=0, le=10)
    pack_size: int = Field(default=1, ge=1)
    moq: int = Field(default=0, ge=0)


class BatchError(BaseModel):
    item_id: str
    node_id: str
    status: int
    detail: str


class BatchResponse(BaseModel):
    as_of: date
    recommendations: list[Recommendation]
    errors: list[BatchError]
    orders: int
    holds: int
    total_order_units: int


class RecommendError(Exception):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


def create_app(forecast: ForecastClient, inventory: InventoryClient, correlation: float = 0.3,
               default_lead_time_std: float = 0.82) -> FastAPI:
    registry = CollectorRegistry()
    recs_total = Counter("flowiq_replenishment_recommendations", "Recommendations produced",
                         ["action"], registry=registry)
    order_units = Counter("flowiq_replenishment_order_units", "Units recommended for purchase",
                          registry=registry)
    upstream_errors = Counter("flowiq_replenishment_upstream_errors", "Upstream failures",
                              ["upstream"], registry=registry)
    http_total = Counter("flowiq_http_requests", "HTTP requests", ["method", "path", "status"],
                         registry=registry)
    http_latency = Histogram("flowiq_http_request_duration_seconds", "HTTP latency",
                             ["method", "path"], registry=registry)

    app = FastAPI(title="replenishment-service", version="0.1.0")

    @app.middleware("http")
    async def observe(request: Request, call_next):
        started = time.perf_counter()
        response = await call_next(request)
        route = request.scope.get("route")
        path = route.path if route else "unmatched"
        http_total.labels(request.method, path, str(response.status_code)).inc()
        http_latency.labels(request.method, path).observe(time.perf_counter() - started)
        return response

    def make_params(service_level, lead_time_days, review_period_days, lead_time_std_days,
                    pack_size, moq) -> PolicyParams:
        return PolicyParams(
            lead_time_days=lead_time_days, review_period_days=review_period_days,
            service_level=service_level,
            lead_time_std_days=default_lead_time_std if lead_time_std_days is None else lead_time_std_days,
            correlation=correlation, pack_size=pack_size, moq=moq)

    def recommend(item_id: str, node_id: str, as_of: date, params: PolicyParams) -> Recommendation:
        try:
            snap = inventory.latest(item_id, node_id, as_of - timedelta(days=1))
        except UpstreamRejected as exc:
            raise RecommendError(422, f"inventory rejected the request: {exc.detail}")
        except UpstreamError as exc:
            upstream_errors.labels("inventory").inc()
            raise RecommendError(502, f"inventory unavailable: {exc}")
        if snap is None:
            raise RecommendError(404, "no inventory snapshot on or before the day before as_of")

        horizon = params.lead_time_days + params.review_period_days
        try:
            fc = forecast.forecast(item_id, node_id, as_of, horizon)
        except UpstreamRejected as exc:
            raise RecommendError(422, exc.detail)
        except UpstreamError as exc:
            upstream_errors.labels("forecast").inc()
            raise RecommendError(502, f"forecast unavailable: {exc}")

        points = [(p["p10"], p["p50"], p["p90"]) for p in fc["points"]]
        try:
            res = compute(points, Position(snap["on_hand"], snap["in_transit"], snap["reserved"]),
                          params)
        except InsufficientForecast as exc:
            upstream_errors.labels("forecast").inc()
            raise RecommendError(502, f"forecast unusable: {exc}")

        recs_total.labels(res.action).inc()
        order_units.inc(res.order_qty)
        return Recommendation(
            item_id=item_id, node_id=node_id, service_level=params.service_level,
            safety_stock=res.safety_stock, reorder_point=res.reorder_point,
            order_qty=res.order_qty, reason=res.reason, as_of=as_of, action=res.action,
            inventory_position=res.inventory_position, order_up_to=res.order_up_to,
            lead_time_days=params.lead_time_days, review_period_days=params.review_period_days,
            mean_daily_demand=round(res.mean_daily_demand, 2),
            days_of_cover=None if res.days_of_cover is None else round(res.days_of_cover, 2),
            forecast_model_version=str(fc.get("model_version", "unknown")))

    @app.get("/healthz")
    def healthz():
        return {"status": "ok"}

    @app.get("/metrics")
    def metrics():
        return Response(generate_latest(registry), media_type=CONTENT_TYPE_LATEST)

    @app.get("/v1/replenishment", response_model=Recommendation)
    def replenishment(
        item_id: Annotated[str, Query(pattern=ID_PATTERN)],
        node_id: Annotated[str, Query(pattern=ID_PATTERN)],
        as_of: date,
        service_level: Annotated[float, Query(ge=0.5, le=0.999)] = 0.95,
        lead_time_days: Annotated[int, Query(ge=1, le=21)] = 4,
        review_period_days: Annotated[int, Query(ge=1, le=7)] = 1,
        lead_time_std_days: Annotated[float | None, Query(ge=0, le=10)] = None,
        pack_size: Annotated[int, Query(ge=1)] = 1,
        moq: Annotated[int, Query(ge=0)] = 0,
    ):
        params = make_params(service_level, lead_time_days, review_period_days,
                             lead_time_std_days, pack_size, moq)
        try:
            return recommend(item_id, node_id, as_of, params)
        except RecommendError as exc:
            raise HTTPException(status_code=exc.status, detail=exc.detail)

    @app.post("/v1/replenishment/batch", response_model=BatchResponse)
    def replenishment_batch(req: BatchRequest):
        params = make_params(req.service_level, req.lead_time_days, req.review_period_days,
                             req.lead_time_std_days, req.pack_size, req.moq)
        recs: list[Recommendation] = []
        errors: list[BatchError] = []
        for pair in req.pairs:
            try:
                recs.append(recommend(pair.item_id, pair.node_id, req.as_of, params))
            except RecommendError as exc:
                errors.append(BatchError(item_id=pair.item_id, node_id=pair.node_id,
                                         status=exc.status, detail=exc.detail))
        orders = sum(1 for r in recs if r.action == "order")
        return BatchResponse(as_of=req.as_of, recommendations=recs, errors=errors, orders=orders,
                             holds=len(recs) - orders,
                             total_order_units=sum(r.order_qty for r in recs))

    return app