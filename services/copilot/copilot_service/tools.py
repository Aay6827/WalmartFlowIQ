"""Tool execution: HTTP calls to the platform services, with errors captured as data."""
from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Protocol

import httpx

from .planner import ToolCall

IST = timezone(timedelta(hours=5, minutes=30))


class ToolError(Exception):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


@dataclass
class ToolResult:
    call: ToolCall
    ok: bool
    data: dict | None = None
    error: dict | None = None
    seconds: float = 0.0


class Tools(Protocol):
    def run(self, call: ToolCall) -> ToolResult: ...


def _raise(r: httpx.Response) -> None:
    try:
        body = r.json()
        detail = body.get("detail", r.text) if isinstance(body, dict) else r.text
    except ValueError:
        detail = r.text
    raise ToolError(r.status_code, detail if isinstance(detail, str) else _compact(detail))


def _compact(detail) -> str:
    if isinstance(detail, dict) and "message" in detail:
        extra = {k: v for k, v in detail.items() if k != "message"}
        return detail["message"] + (f" ({extra})" if extra else "")
    return str(detail)


class HttpTools:
    def __init__(self, inventory_url: str, forecast_url: str, replenishment_url: str,
                 promise_url: str, timeout: float = 20.0,
                 transport: httpx.BaseTransport | None = None) -> None:
        self._urls = {"inventory": inventory_url, "forecast": forecast_url,
                      "replenishment": replenishment_url, "promise": promise_url}
        self._client = httpx.Client(timeout=timeout, transport=transport)

    def _call(self, call: ToolCall) -> dict:
        a = call.args
        if call.name not in self._urls:
            raise ToolError(400, f"unknown tool {call.name}")
        base = self._urls[call.name]
        try:
            if call.name == "inventory":
                r = self._client.get(f"{base}/v1/inventory/latest", params=a)
            elif call.name == "forecast":
                r = self._client.get(f"{base}/v1/forecast", params=a)
            elif call.name == "replenishment":
                r = self._client.get(f"{base}/v1/replenishment", params=a)
            elif call.name == "promise":
                day = date.fromisoformat(a["as_of"])
                at = datetime(day.year, day.month, day.day, 10, 0, tzinfo=IST)
                r = self._client.post(f"{base}/v1/promise", json={
                    "item_id": a["item_id"], "quantity": a["quantity"],
                    "destination_pincode": a["destination_pincode"],
                    "requested_at": at.isoformat()})
            else:
                raise ToolError(400, f"unknown tool {call.name}")
        except httpx.HTTPError as exc:
            raise ToolError(503, f"{call.name} unreachable: {exc.__class__.__name__}") from exc
        if r.status_code == 404:
            raise ToolError(404, "no data found")
        if r.status_code >= 400:
            _raise(r)
        return r.json()

    def run(self, call: ToolCall) -> ToolResult:
        started = time.perf_counter()
        try:
            data = self._call(call)
            return ToolResult(call, True, data=data, seconds=time.perf_counter() - started)
        except ToolError as exc:
            return ToolResult(call, False, error={"status": exc.status, "detail": exc.detail},
                              seconds=time.perf_counter() - started)
