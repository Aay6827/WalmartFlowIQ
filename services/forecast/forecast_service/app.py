"""forecast-service: quantile demand forecasts from the promoted model."""
from __future__ import annotations

import threading
import time
from datetime import date
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, HTTPException, Query, Request, Response
from prometheus_client import (
    CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Gauge, Histogram, generate_latest,
)

from flowiq_common import ForecastPoint, ForecastResponse

from .client import FeatureClient, FeatureRejected, FeatureUnavailable
from .modeling import ModelBundle, load_current, predict_rows

ID_PATTERN = r"^[A-Z0-9\-]+$"


class _Holder:
    def __init__(self, model_dir: Path | None, bundle: ModelBundle | None) -> None:
        self._dir = model_dir
        self._lock = threading.Lock()
        self._bundle = bundle

    def get(self) -> ModelBundle | None:
        with self._lock:
            return self._bundle

    def reload(self) -> ModelBundle | None:
        if self._dir is not None:
            fresh = load_current(self._dir)
            if fresh is not None:
                with self._lock:
                    self._bundle = fresh
        return self.get()


def create_app(features: FeatureClient, model_dir: str | Path | None = None,
               initial_bundle: ModelBundle | None = None) -> FastAPI:
    directory = Path(model_dir) if model_dir is not None else None
    if initial_bundle is None and directory is not None:
        initial_bundle = load_current(directory)
    holder = _Holder(directory, initial_bundle)

    registry = CollectorRegistry()
    points_served = Counter("flowiq_forecast_points", "Forecast points served", registry=registry)
    upstream_errors = Counter("flowiq_forecast_upstream_errors", "feature-service failures",
                              registry=registry)
    no_model = Counter("flowiq_forecast_no_model", "Requests served while no model is promoted",
                       registry=registry)
    model_loaded = Gauge("flowiq_forecast_model_loaded", "Currently loaded model", ["version"],
                         registry=registry)
    http_total = Counter("flowiq_http_requests", "HTTP requests", ["method", "path", "status"],
                         registry=registry)
    http_latency = Histogram("flowiq_http_request_duration_seconds", "HTTP latency",
                             ["method", "path"], registry=registry)

    def mark_loaded(bundle: ModelBundle | None) -> None:
        model_loaded.clear()
        if bundle is not None:
            model_loaded.labels(bundle.version).set(1)

    mark_loaded(initial_bundle)
    app = FastAPI(title="forecast-service", version="0.1.0")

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
        bundle = holder.get()
        return {"status": "ok", "model_version": bundle.version if bundle else None}

    @app.get("/metrics")
    def metrics():
        return Response(generate_latest(registry), media_type=CONTENT_TYPE_LATEST)

    @app.post("/v1/model/reload")
    def reload_model():
        bundle = holder.reload()
        mark_loaded(bundle)
        return {"model_version": bundle.version if bundle else None}

    @app.get("/v1/forecast", response_model=ForecastResponse)
    def forecast(
        item_id: Annotated[str, Query(pattern=ID_PATTERN)],
        node_id: Annotated[str, Query(pattern=ID_PATTERN)],
        as_of: date,
        horizon_days: Annotated[int, Query(ge=1, le=28)] = 14,
    ):
        bundle = holder.get()
        if bundle is None:
            no_model.inc()
            raise HTTPException(status_code=503, detail="no model has been promoted yet")
        try:
            payload = features.features(item_id, node_id, as_of, horizon_days)
        except FeatureRejected as exc:
            raise HTTPException(status_code=422, detail=exc.detail)
        except FeatureUnavailable as exc:
            upstream_errors.inc()
            raise HTTPException(status_code=502, detail=f"feature-service unavailable: {exc}")

        rows = payload["rows"]
        preds = predict_rows(bundle, [r["features"] for r in rows])
        points = [
            ForecastPoint(target_date=date.fromisoformat(r["target_date"]), p10=p10, p50=p50, p90=p90)
            for r, (p10, p50, p90) in zip(rows, preds)
        ]
        points_served.inc(len(points))
        return ForecastResponse(item_id=item_id, node_id=node_id,
                                model_version=bundle.version, points=points)

    return app