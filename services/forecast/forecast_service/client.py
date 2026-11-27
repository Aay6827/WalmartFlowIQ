"""Client for the feature service."""
from __future__ import annotations

from datetime import date
from typing import Protocol

import httpx


class FeatureUnavailable(RuntimeError):
    pass


class FeatureRejected(RuntimeError):
    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


class FeatureClient(Protocol):
    def features(self, item_id: str, node_id: str, as_of: date, horizon_days: int) -> dict: ...


class HttpFeatureClient:
    def __init__(self, base_url: str, timeout: float = 10.0,
                 transport: httpx.BaseTransport | None = None) -> None:
        self._client = httpx.Client(base_url=base_url, timeout=timeout, transport=transport)

    def features(self, item_id: str, node_id: str, as_of: date, horizon_days: int) -> dict:
        try:
            r = self._client.get("/v1/features", params={
                "item_id": item_id, "node_id": node_id,
                "as_of": as_of.isoformat(), "horizon_days": horizon_days})
        except httpx.HTTPError as exc:
            raise FeatureUnavailable(str(exc)) from exc
        if 400 <= r.status_code < 500:
            try:
                detail = r.json().get("detail", r.text)
            except ValueError:
                detail = r.text
            raise FeatureRejected(str(detail))
        if r.status_code >= 400:
            raise FeatureUnavailable(f"HTTP {r.status_code}")
        return r.json()