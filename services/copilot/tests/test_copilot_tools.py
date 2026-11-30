import json
from datetime import timezone

import httpx
import pytest

from copilot_service.planner import ToolCall
from copilot_service.tools import HttpTools


def tools(handler):
    return HttpTools("http://inv", "http://fc", "http://rep", "http://prom",
                     transport=httpx.MockTransport(handler))


def test_inventory_call_uses_the_snapshot_endpoint():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"available": 5})

    r = tools(handler).run(ToolCall("inventory", {"item_id": "ITEM-001", "node_id": "DC-BLR",
                                                  "as_of": "2026-11-27"}))
    assert r.ok and r.data == {"available": 5}
    assert seen[0].url.path == "/v1/inventory/latest" and seen[0].url.host == "inv"
    assert seen[0].url.params["as_of"] == "2026-11-27"


def test_promise_call_posts_ten_am_ist():
    body = {}

    def handler(request):
        body.update(json.loads(request.content))
        return httpx.Response(200, json={"promise_date": "2026-11-30"})

    r = tools(handler).run(ToolCall("promise", {"item_id": "ITEM-005", "quantity": 10,
                                                "destination_pincode": "560001",
                                                "as_of": "2026-11-28"}))
    assert r.ok and body["requested_at"] == "2026-11-28T10:00:00+05:30"
    assert body["quantity"] == 10 and body["destination_pincode"] == "560001"


def test_dict_detail_is_flattened_into_the_error():
    def handler(request):
        return httpx.Response(409, json={"detail": {"message": "insufficient stock: 3 available",
                                                    "available": 3}})

    r = tools(handler).run(ToolCall("promise", {"item_id": "I", "quantity": 1,
                                                "destination_pincode": "560001",
                                                "as_of": "2026-11-28"}))
    assert not r.ok and r.error["status"] == 409
    assert "insufficient stock: 3 available" in r.error["detail"] and "'available': 3" in r.error["detail"]


def test_404_and_5xx_are_captured_not_raised():
    r = tools(lambda request: httpx.Response(404)).run(
        ToolCall("inventory", {"item_id": "I", "node_id": "N", "as_of": "2026-11-27"}))
    assert not r.ok and r.error == {"status": 404, "detail": "no data found"}
    r = tools(lambda request: httpx.Response(502, json={"detail": "feature-service unavailable"})
              ).run(ToolCall("forecast", {"item_id": "I", "node_id": "N", "as_of": "2026-11-27",
                                          "horizon_days": 7}))
    assert not r.ok and r.error["status"] == 502 and "feature-service" in r.error["detail"]


def test_unreachable_service_becomes_a_503_result():
    def boom(request):
        raise httpx.ConnectError("refused")

    r = tools(boom).run(ToolCall("replenishment", {"item_id": "I", "node_id": "N",
                                                   "as_of": "2026-11-28"}))
    assert not r.ok and r.error["status"] == 503 and "unreachable" in r.error["detail"]


def test_unknown_tool_is_an_error_result():
    r = tools(lambda request: httpx.Response(200, json={})).run(ToolCall("shell", {}))
    assert not r.ok
