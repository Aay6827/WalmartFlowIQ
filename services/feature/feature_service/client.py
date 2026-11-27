"""Client for event-ingest daily aggregates."""
from __future__ import annotations

from datetime import date
from typing import Protocol

import httpx


class IngestUnavailable(RuntimeError):
    pass


class IngestClient(Protocol):
    def daily(self, item_id: str, node_id: str, start: date, end: date) -> list[dict]: ...


class HttpIngestClient:
    def __init__(self, base_url: str, timeout: float = 5.0,
                 transport: httpx.BaseTransport | None = None) -> None:
        self._client = httpx.Client(base_url=base_url, timeout=timeout, transport=transport)

    def daily(self, item_id: str, node_id: str, start: date, end: date) -> list[dict]:
        try:
            r = self._client.get("/v1/aggregates/daily", params={
                "item_id": item_id, "node_id": node_id,
                "start": start.isoformat(), "end": end.isoformat()})
            r.raise_for_status()
        except httpx.HTTPError as exc:
            raise IngestUnavailable(str(exc)) from exc
        return r.json()