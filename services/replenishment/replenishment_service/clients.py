"""Clients for the forecast service and the inventory snapshot API (event-ingest)."""
from __future__ import annotations

from datetime import date
from typing import Protocol

import httpx


class UpstreamError(RuntimeError):
    """Transport failure or 5xx from an upstream service."""


class UpstreamRejected(RuntimeError):
    """The upstream rejected the request (4xx)."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


class ForecastClient(Protocol):
    def forecast(self, item_id: str, node_id: str, as_of: date, horizon_days: int) -> dict: ...


class InventoryClient(Protocol):
    def latest(self, item_id: str, node_id: str, as_of: date) -> dict | None: ...


def _detail(r: httpx.Response) -> str:
    try:
        return str(r.json().get("detail", r.text))
    except ValueError:
        return r.text


class HttpForecastClient:
    def __init__(self, base_url: str, timeout: float = 15.0,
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
            raise UpstreamRejected(_detail(r))
        if r.status_code >= 500:
            raise UpstreamError(f"HTTP {r.status_code}: {_detail(r)}")
        return r.json()


class HttpInventoryClient:
    def __init__(self, base_url: str, timeout: float = 10.0,
                 transport: httpx.BaseTransport | None = None) -> None:
        self._client = httpx.Client(base_url=base_url, timeout=timeout, transport=transport)

    def latest(self, item_id: str, node_id: str, as_of: date) -> dict | None:
        try:
            r = self._client.get("/v1/inventory/latest", params={
                "item_id": item_id, "node_id": node_id, "as_of": as_of.isoformat()})
        except httpx.HTTPError as exc:
            raise UpstreamError(str(exc)) from exc
        if r.status_code == 404:
            return None
        if 400 <= r.status_code < 500:
            raise UpstreamRejected(_detail(r))
        if r.status_code >= 500:
            raise UpstreamError(f"HTTP {r.status_code}: {_detail(r)}")
        return r.json()