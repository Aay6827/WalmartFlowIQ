"""Client for the forecast service. Inventory reuses the allocation service's client."""
from __future__ import annotations

from datetime import date
from typing import Protocol

import httpx

from allocation_service.clients import (  # noqa: F401  (re-exported for callers)
    HttpInventoryClient, InventoryClient, UpstreamError, UpstreamRejected,
)


class ForecastClient(Protocol):
    def forecast(self, item_id: str, node_id: str, as_of: date, horizon_days: int) -> dict: ...


class HttpForecastClient:
    def __init__(self, base_url: str, timeout: float = 5.0,
                 transport: httpx.BaseTransport | None = None) -> None:
        self._client = httpx.Client(base_url=base_url, timeout=timeout, transport=transport)

    def forecast(self, item_id: str, node_id: str, as_of: date, horizon_days: int) -> dict:
        try:
            r = self._client.get("/v1/forecast", params={
                "item_id": item_id, "node_id": node_id,
                "as_of": as_of.isoformat(), "horizon_days": horizon_days})
        except httpx.HTTPError as exc:
            raise UpstreamError(str(exc)) from exc
        if 400 <= r.status_code < 500:
            raise UpstreamRejected(r.text)
        if r.status_code >= 500:
            raise UpstreamError(f"HTTP {r.status_code}")
        return r.json()
