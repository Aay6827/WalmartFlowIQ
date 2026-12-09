"""Aggregate view: stock, forecast, replenishment and (optionally) a delivery promise."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

from .upstream import Upstream, UpstreamUnavailable

IST = timezone(timedelta(hours=5, minutes=30))
FORECAST_DAYS = 7


def _section(call) -> dict:
    try:
        r = call()
    except UpstreamUnavailable as exc:
        return {"ok": False, "error": {"status": exc.status, "detail": exc.detail}}
    if r.status == 200:
        return {"ok": True, "data": r.json()}
    return {"ok": False, "error": {"status": r.status, "detail": r.detail()}}


def build_overview(upstreams: dict[str, Upstream], item_id: str, node_id: str, as_of: date,
                   pincode: str | None, quantity: int, request_id: str) -> dict:
    snapshot_day = (as_of - timedelta(days=1)).isoformat()
    requested_at = datetime(as_of.year, as_of.month, as_of.day, 10, 0, tzinfo=IST).isoformat()
    jobs = {
        "inventory": lambda: upstreams["inventory"].request(
            "GET", "/v1/inventory/latest", {"item_id": item_id, "node_id": node_id,
                                            "as_of": snapshot_day}, request_id=request_id),
        "forecast": lambda: upstreams["forecast"].request(
            "GET", "/v1/forecast", {"item_id": item_id, "node_id": node_id,
                                    "as_of": as_of.isoformat(), "horizon_days": FORECAST_DAYS},
            request_id=request_id),
        "replenishment": lambda: upstreams["replenishment"].request(
            "GET", "/v1/replenishment", {"item_id": item_id, "node_id": node_id,
                                         "as_of": as_of.isoformat()}, request_id=request_id),
    }
    if pincode:
        jobs["promise"] = lambda: upstreams["promise"].request(
            "POST", "/v1/promise", json={"item_id": item_id, "quantity": quantity,
                                         "destination_pincode": pincode,
                                         "requested_at": requested_at}, request_id=request_id)
    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        futures = {name: pool.submit(_section, job) for name, job in jobs.items()}
        sections = {name: f.result() for name, f in futures.items()}
    return {"request_id": request_id, "item_id": item_id, "node_id": node_id,
            "as_of": as_of.isoformat(),
            "degraded": any(not s["ok"] for s in sections.values()),
            "sections": sections}
