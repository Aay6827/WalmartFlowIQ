import httpx
import pytest

from api_gateway_service.app import create_app
from gateway_fakes import NAMES, gateway, refuse, slow

PROMISE = {"item_id": "ITEM-005", "quantity": 10, "destination_pincode": "560001"}


def json_response(status, body):
    return lambda request: httpx.Response(status, json=body)


# --- proxying ---------------------------------------------------------------------------

def test_get_is_proxied_with_query_status_body_and_headers():
    client, rec, _ = gateway({"forecast": json_response(200, {"points": [1]})})
    r = client.get("/v1/forecast", params={"item_id": "ITEM-001", "node_id": "DC-BLR"})
    assert r.status_code == 200 and r.json() == {"points": [1]}
    assert r.headers["x-upstream"] == "forecast" and r.headers["x-request-id"]
    assert rec["forecast"].requests[0].url.params["item_id"] == "ITEM-001"


def test_post_body_is_forwarded_and_upstream_errors_pass_through():
    body = {"detail": {"message": "insufficient stock: 3 available, 10 requested", "available": 3}}
    client, rec, _ = gateway({"promise": json_response(409, body)})
    r = client.post("/v1/promise", json=PROMISE)
    assert r.status_code == 409 and r.json() == body
    assert rec["promise"].requests[0].content and b"ITEM-005" in rec["promise"].requests[0].content


@pytest.mark.parametrize("method,path,upstream", [
    ("get", "/v1/inventory/latest", "inventory"), ("get", "/v1/replenishment", "replenishment"),
    ("post", "/v1/ask", "copilot"), ("post", "/v1/allocate", "allocation"),
    ("get", "/v1/allocations/ORD-1", "allocation")])
def test_each_route_reaches_its_service(method, path, upstream):
    client, rec, _ = gateway()
    kwargs = {"json": {"question": "stock of ITEM-001"}} if method == "post" else {}
    assert getattr(client, method)(path, **kwargs).status_code == 200
    assert len(rec[upstream].requests) == 1
    assert sum(len(v.requests) for v in rec.values()) == 1


def test_release_allocation_passes_204_through():
    client, rec, _ = gateway({"allocation": lambda request: httpx.Response(204)})
    r = client.delete("/v1/allocations/ORD-1")
    assert r.status_code == 204 and r.content == b""
    assert rec["allocation"].requests[0].method == "DELETE"


def test_non_object_body_is_rejected_by_the_gateway():
    client, rec, _ = gateway()
    assert client.post("/v1/promise", json=[1, 2]).status_code == 422
    assert rec["promise"].requests == []


def test_unknown_route_is_404():
    assert gateway()[0].get("/v1/nope").status_code == 404


# --- request ids ------------------------------------------------------------------------

def test_request_id_is_generated_and_forwarded():
    client, rec, _ = gateway()
    r = client.get("/v1/forecast")
    rid = r.headers["x-request-id"]
    assert len(rid) == 32 and rec["forecast"].requests[0].headers["x-request-id"] == rid


def test_valid_request_id_is_kept():
    client, rec, _ = gateway()
    r = client.get("/v1/forecast", headers={"X-Request-ID": "trace-123"})
    assert r.headers["x-request-id"] == "trace-123"
    assert rec["forecast"].requests[0].headers["x-request-id"] == "trace-123"


@pytest.mark.parametrize("bad", ["has space", "x" * 65, "a;b", "line\tbreak"])
def test_unsafe_request_id_is_replaced(bad):
    client, _, _ = gateway()
    r = client.get("/v1/forecast", headers={"X-Request-ID": bad})
    assert r.headers["x-request-id"] != bad and len(r.headers["x-request-id"]) == 32


# --- auth, rate limit, body size ---------------------------------------------------------

def test_api_key_is_required_when_configured():
    client, rec, _ = gateway(api_keys={"k1", "k2"})
    assert client.get("/v1/forecast").status_code == 401
    assert client.get("/v1/forecast", headers={"X-API-Key": "wrong"}).status_code == 401
    assert rec["forecast"].requests == []
    assert client.get("/v1/forecast", headers={"X-API-Key": "k2"}).status_code == 200
    body = client.get("/v1/forecast").json()
    assert body["detail"] == "missing or invalid API key" and body["request_id"]


def test_health_and_metrics_stay_open_without_a_key():
    client, _, _ = gateway(api_keys={"k1"})
    assert client.get("/healthz").status_code == 200
    assert client.get("/metrics").status_code == 200


def test_rate_limit_returns_429_with_retry_after():
    from api_gateway_service.ratelimit import RateLimiter
    client, rec, _ = gateway(limiter=RateLimiter(1.0, 2))
    assert [client.get("/v1/forecast").status_code for _ in range(3)] == [200, 200, 429]
    r = client.get("/v1/forecast")
    assert r.status_code == 429 and int(r.headers["retry-after"]) >= 1
    assert len(rec["forecast"].requests) == 2
    assert client.get("/healthz").status_code == 200       # not rate limited


def test_rate_limit_is_per_api_key():
    from api_gateway_service.ratelimit import RateLimiter
    client, _, _ = gateway(limiter=RateLimiter(1.0, 1), api_keys={"a", "b"})
    assert client.get("/v1/forecast", headers={"X-API-Key": "a"}).status_code == 200
    assert client.get("/v1/forecast", headers={"X-API-Key": "a"}).status_code == 429
    assert client.get("/v1/forecast", headers={"X-API-Key": "b"}).status_code == 200


def test_oversized_body_is_rejected_before_routing():
    client, rec, _ = gateway()
    r = client.post("/v1/ask", content=b"x" * 70_000, headers={"content-type": "application/json"})
    assert r.status_code == 413 and rec["copilot"].requests == []


# --- upstream failures ------------------------------------------------------------------

def test_unreachable_upstream_is_502_then_circuit_opens_with_503():
    client, rec, ups = gateway({"forecast": refuse})
    first = client.get("/v1/forecast")
    assert first.status_code == 502 and first.json()["detail"] == "forecast is unreachable"
    statuses = [client.get("/v1/forecast").status_code for _ in range(3)]
    assert 503 in statuses and statuses[-1] == 503
    calls = len(rec["forecast"].requests)
    r = client.get("/v1/forecast")
    assert r.status_code == 503 and r.headers["retry-after"] == "10" and r.headers["x-upstream"] == "forecast"
    assert len(rec["forecast"].requests) == calls         # short-circuited
    assert ups["forecast"].breaker.state == "open"
    assert client.get("/v1/replenishment").status_code == 200   # other services unaffected


def test_timeout_is_504():
    client, _, _ = gateway({"promise": slow})
    r = client.post("/v1/promise", json=PROMISE)
    assert r.status_code == 504 and "timed out" in r.json()["detail"]


def test_upstream_server_error_is_passed_through():
    client, _, _ = gateway({"forecast": json_response(502, {"detail": "feature-service unavailable"})})
    r = client.get("/v1/forecast")
    assert r.status_code == 502 and r.json() == {"detail": "feature-service unavailable"}


# --- overview ---------------------------------------------------------------------------

def test_overview_combines_four_sections():
    client, rec, _ = gateway()
    r = client.get("/v1/overview", params={"item_id": "ITEM-001", "node_id": "DC-BLR",
                                           "pincode": "560001", "quantity": 4})
    body = r.json()
    assert r.status_code == 200 and body["degraded"] is False and body["as_of"] == "2026-11-28"
    assert set(body["sections"]) == {"inventory", "forecast", "replenishment", "promise"}
    assert all(s["ok"] for s in body["sections"].values())
    assert body["request_id"] == r.headers["x-request-id"]


def test_overview_sends_the_right_dates_to_each_service():
    client, rec, _ = gateway()
    client.get("/v1/overview", params={"item_id": "ITEM-001", "node_id": "DC-BLR",
                                       "pincode": "560001", "quantity": 4})
    assert rec["inventory"].requests[0].url.params["as_of"] == "2026-11-27"
    f = rec["forecast"].requests[0].url.params
    assert f["as_of"] == "2026-11-28" and f["horizon_days"] == "7"
    assert rec["replenishment"].requests[0].url.params["as_of"] == "2026-11-28"
    import json
    sent = json.loads(rec["promise"].requests[0].content)
    assert sent["requested_at"] == "2026-11-28T10:00:00+05:30" and sent["quantity"] == 4


def test_overview_without_a_pincode_skips_the_promise():
    client, rec, _ = gateway()
    body = client.get("/v1/overview", params={"item_id": "ITEM-001", "node_id": "DC-BLR"}).json()
    assert set(body["sections"]) == {"inventory", "forecast", "replenishment"}
    assert rec["promise"].requests == []


def test_one_failed_section_degrades_the_overview_but_still_answers():
    client, _, _ = gateway({"forecast": refuse})
    r = client.get("/v1/overview", params={"item_id": "ITEM-001", "node_id": "DC-BLR",
                                           "pincode": "560001"})
    body = r.json()
    assert r.status_code == 200 and body["degraded"] is True
    assert body["sections"]["forecast"] == {"ok": False, "error": {
        "status": 502, "detail": "forecast is unreachable"}}
    assert body["sections"]["inventory"]["ok"] and body["sections"]["promise"]["ok"]
    assert "flowiq_gateway_overview_degraded_total 1.0" in client.get("/metrics").text


def test_an_upstream_error_status_becomes_a_section_error():
    client, _, _ = gateway({"inventory": json_response(404, {"detail": "no data found"})})
    body = client.get("/v1/overview", params={"item_id": "ITEM-001", "node_id": "DC-BLR"}).json()
    assert body["sections"]["inventory"]["error"] == {"status": 404, "detail": "no data found"}


def test_overview_is_502_only_when_every_section_fails():
    client, _, _ = gateway({n: refuse for n in ("inventory", "forecast", "replenishment")})
    r = client.get("/v1/overview", params={"item_id": "ITEM-001", "node_id": "DC-BLR"})
    assert r.status_code == 502 and r.json()["degraded"] is True


@pytest.mark.parametrize("params", [
    {"item_id": "item 1", "node_id": "DC-BLR"}, {"item_id": "ITEM-001", "node_id": "BLR"},
    {"item_id": "ITEM-001", "node_id": "DC-BLR", "pincode": "5600"},
    {"item_id": "ITEM-001", "node_id": "DC-BLR", "quantity": 0},
    {"item_id": "ITEM-001", "node_id": "DC-BLR", "quantity": 1001},
    {"item_id": "ITEM-001", "node_id": "DC-BLR", "as_of": "yesterday"}, {"node_id": "DC-BLR"}])
def test_overview_validates_its_parameters(params):
    client, rec, _ = gateway()
    assert client.get("/v1/overview", params=params).status_code == 422
    assert all(not v.requests for v in rec.values())


# --- health and metrics -----------------------------------------------------------------

def test_health_all_reports_every_service():
    client, _, _ = gateway()
    body = client.get("/v1/health/all").json()
    assert body["status"] == "ok" and set(body["services"]) == set(NAMES) | {"feature"}
    assert all(s["up"] for s in body["services"].values())
    assert set(body["breakers"]) == set(NAMES) and set(body["breakers"].values()) == {"closed"}


def test_health_all_flags_a_down_service():
    def down(request):
        raise httpx.ConnectError("refused")

    client, _, _ = gateway(health={"copilot": down, "feature": lambda r: httpx.Response(503)})
    body = client.get("/v1/health/all").json()
    assert body["status"] == "degraded"
    assert body["services"]["copilot"] == {"up": False, "error": "ConnectError"}
    assert body["services"]["feature"] == {"up": False, "status": 503}
    assert body["services"]["forecast"]["up"] is True


def test_metrics_expose_breaker_state_and_upstream_outcomes():
    client, _, _ = gateway({"forecast": refuse})
    for _ in range(5):
        client.get("/v1/forecast")
    client.get("/v1/replenishment")
    text = client.get("/metrics").text
    assert 'flowiq_gateway_breaker_state{upstream="forecast"} 2.0' in text
    assert 'flowiq_gateway_breaker_state{upstream="replenishment"} 0.0' in text
    assert 'flowiq_gateway_upstream_calls_total{outcome="unreachable",upstream="forecast"}' in text
    assert 'flowiq_gateway_upstream_calls_total{outcome="circuit_open",upstream="forecast"}' in text
    assert 'flowiq_gateway_upstream_calls_total{outcome="ok",upstream="replenishment"} 1.0' in text
    assert 'flowiq_gateway_requests_total{method="GET",path="/v1/forecast",status="503"}' in text


def test_rejections_are_counted():
    client, _, _ = gateway(api_keys={"k"})
    client.get("/v1/forecast")
    assert 'flowiq_gateway_rejected_total{reason="unauthorized"} 1.0' in client.get("/metrics").text


def test_all_required_upstreams_must_be_configured():
    with pytest.raises(ValueError):
        create_app({}, {})
