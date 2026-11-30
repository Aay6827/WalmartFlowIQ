from datetime import datetime

from allocation_service.clients import UpstreamError
from fastapi.testclient import TestClient

from order_promise_service.app import create_app
from order_promise_service.engine import IST
from order_promise_service.service import PromiseService
from test_promise_service import FakeForecast, FakeInventory

AT = datetime(2026, 11, 30, 10, 0, tzinfo=IST).isoformat()


def make(stock, forecast=None, error=None):
    return TestClient(create_app(PromiseService(FakeInventory(stock, error),
                                                forecast or FakeForecast())))


def body(qty=10, pin="560001"):
    return {"item_id": "ITEM-001", "quantity": qty, "destination_pincode": pin,
            "requested_at": AT}


STOCK = {("ITEM-001", "DC-BLR"): 500}


def test_healthz():
    assert make({}).get("/healthz").json() == {"status": "ok"}


def test_quote_response_shape():
    r = make(STOCK).post("/v1/promise", json=body())
    assert r.status_code == 200
    data = r.json()
    assert data["promise_date"] == "2026-12-01" and data["node_id"] == "DC-BLR"
    assert data["mode"] == "ship_from_dc" and 0 < data["confidence"] <= 1
    assert data["shipments"][0]["node_id"] == "DC-BLR" and data["degraded"] is False


def test_insufficient_stock_is_409_with_available_units():
    r = make({("ITEM-001", "DC-BLR"): 3}).post("/v1/promise", json=body())
    assert r.status_code == 409
    assert r.json()["detail"] == {"message": "insufficient stock: 3 available, 10 requested",
                                  "available": 3}


def test_unserved_pincode_is_422():
    assert make(STOCK).post("/v1/promise", json=body(pin="900001")).status_code == 422


def test_malformed_pincode_is_422():
    assert make(STOCK).post("/v1/promise", json=body(pin="56001")).status_code == 422


def test_unknown_field_is_rejected():
    payload = body() | {"coupon": "x"}
    assert make(STOCK).post("/v1/promise", json=payload).status_code == 422


def test_inventory_outage_is_502():
    r = make({}, error=UpstreamError("refused")).post("/v1/promise", json=body())
    assert r.status_code == 502


def test_forecast_outage_still_quotes_and_is_counted():
    client = make(STOCK, FakeForecast(error=UpstreamError("down")))
    assert client.post("/v1/promise", json=body()).json()["degraded"] is True
    text = client.get("/metrics").text
    assert "flowiq_promise_degraded_total 1.0" in text
    assert 'flowiq_promise_quotes_total{outcome="quoted"} 1.0' in text


def test_metrics_count_outcomes_and_http():
    client = make({("ITEM-001", "DC-BLR"): 3})
    client.post("/v1/promise", json=body())
    text = client.get("/metrics").text
    assert 'flowiq_promise_quotes_total{outcome="insufficient_stock"} 1.0' in text
    assert "flowiq_http_requests_total" in text


def test_at_risk_and_rerouted_are_counted():
    stock = {("ITEM-001", "DC-BLR"): 55, ("ITEM-001", "DC-HYD"): 500}
    client = make(stock, FakeForecast(daily=50.0, spread=5.0))
    data = client.post("/v1/promise", json=body()).json()
    assert data["rerouted"] is True and data["at_risk"] is False
    assert "flowiq_promise_rerouted_total 1.0" in client.get("/metrics").text
    tight = make({("ITEM-001", "DC-BLR"): 12})
    assert tight.post("/v1/promise", json=body()).json()["at_risk"] is True
    assert "flowiq_promise_at_risk_total 1.0" in tight.get("/metrics").text
