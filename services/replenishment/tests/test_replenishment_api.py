from datetime import date, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from replenishment_service.app import create_app
from replenishment_service.clients import (
    HttpForecastClient, HttpInventoryClient, UpstreamError, UpstreamRejected,
)

AS_OF = date(2026, 11, 28)
PARAMS = {"item_id": "ITEM-001", "node_id": "DC-BLR", "as_of": AS_OF.isoformat()}
SNAP = {"on_hand": 260, "in_transit": 50, "reserved": 10}  # inventory position 300


class FakeForecast:
    def __init__(self, error=None, n_points=None):
        self.calls, self.error, self.n_points = [], error, n_points

    def forecast(self, item_id, node_id, as_of, horizon_days):
        self.calls.append((item_id, node_id, as_of, horizon_days))
        if self.error:
            raise self.error
        n = self.n_points if self.n_points is not None else horizon_days
        return {"model_version": "v-test", "points": [
            {"target_date": (as_of + timedelta(days=i)).isoformat(),
             "p10": 80.0, "p50": 100.0, "p90": 120.0} for i in range(n)]}


class FakeInventory:
    def __init__(self, by_node=None, error=None):
        self.calls, self.by_node, self.error = [], by_node or {}, error

    def latest(self, item_id, node_id, as_of):
        self.calls.append((item_id, node_id, as_of))
        if self.error:
            raise self.error
        return self.by_node.get(node_id, SNAP)


def make(forecast=None, inventory=None):
    fc, inv = forecast or FakeForecast(), inventory or FakeInventory()
    app = create_app(fc, inv, correlation=0.0, default_lead_time_std=0.0)
    return TestClient(app), fc, inv


def test_healthz():
    client, _, _ = make()
    assert client.get("/healthz").json() == {"status": "ok"}


def test_recommendation_values_and_contract_fields():
    client, _, _ = make()
    r = client.get("/v1/replenishment", params=PARAMS)
    assert r.status_code == 200
    body = r.json()
    assert (body["safety_stock"], body["reorder_point"], body["order_up_to"]) == (58, 458, 558)
    assert body["action"] == "order" and body["order_qty"] == 258
    assert body["inventory_position"] == 300 and body["days_of_cover"] == 3.0
    assert body["mean_daily_demand"] == 100.0 and body["service_level"] == 0.95
    assert body["forecast_model_version"] == "v-test" and "order 258" in body["reason"]


def test_inventory_read_as_of_previous_day_and_horizon_is_lead_plus_review():
    client, fc, inv = make()
    client.get("/v1/replenishment", params=PARAMS)
    assert inv.calls == [("ITEM-001", "DC-BLR", date(2026, 11, 27))]
    assert fc.calls[0] == ("ITEM-001", "DC-BLR", AS_OF, 5)
    client.get("/v1/replenishment", params={**PARAMS, "lead_time_days": 6, "review_period_days": 2})
    assert fc.calls[1][3] == 8


def test_missing_inventory_returns_404():
    client, _, _ = make(inventory=FakeInventory(by_node={"DC-BLR": None}))
    assert client.get("/v1/replenishment", params=PARAMS).status_code == 404


def test_inventory_outage_returns_502():
    client, _, _ = make(inventory=FakeInventory(error=UpstreamError("down")))
    r = client.get("/v1/replenishment", params=PARAMS)
    assert r.status_code == 502 and "inventory unavailable" in r.json()["detail"]


def test_forecast_rejection_is_passed_through_as_422():
    client, _, _ = make(forecast=FakeForecast(error=UpstreamRejected("insufficient history")))
    r = client.get("/v1/replenishment", params=PARAMS)
    assert r.status_code == 422 and r.json()["detail"] == "insufficient history"


def test_forecast_outage_returns_502():
    client, _, _ = make(forecast=FakeForecast(error=UpstreamError("down")))
    r = client.get("/v1/replenishment", params=PARAMS)
    assert r.status_code == 502 and "forecast unavailable" in r.json()["detail"]


def test_forecast_with_too_few_points_returns_502():
    client, _, _ = make(forecast=FakeForecast(n_points=2))
    r = client.get("/v1/replenishment", params=PARAMS)
    assert r.status_code == 502 and "need 5" in r.json()["detail"]


@pytest.mark.parametrize("override", [{"service_level": 1.0}, {"pack_size": 0},
                                      {"lead_time_days": 22}])
def test_parameter_bounds_are_enforced(override):
    client, _, _ = make()
    assert client.get("/v1/replenishment", params={**PARAMS, **override}).status_code == 422


def test_batch_reports_orders_holds_and_per_pair_errors():
    inv = FakeInventory(by_node={"DC-HYD": None,
                                 "DC-DEL": {"on_hand": 900, "in_transit": 0, "reserved": 0}})
    client, _, _ = make(inventory=inv)
    body = {"as_of": AS_OF.isoformat(), "pairs": [
        {"item_id": "ITEM-001", "node_id": "DC-BLR"},
        {"item_id": "ITEM-001", "node_id": "DC-HYD"},
        {"item_id": "ITEM-001", "node_id": "DC-DEL"}]}
    out = client.post("/v1/replenishment/batch", json=body).json()
    assert (out["orders"], out["holds"], out["total_order_units"]) == (1, 1, 258)
    assert len(out["errors"]) == 1
    assert out["errors"][0]["node_id"] == "DC-HYD" and out["errors"][0]["status"] == 404


def test_metrics_count_recommendations_and_order_units():
    client, _, _ = make()
    client.get("/v1/replenishment", params=PARAMS)
    text = client.get("/metrics").text
    assert 'flowiq_replenishment_recommendations_total{action="order"} 1.0' in text
    assert "flowiq_replenishment_order_units_total 258.0" in text


def test_inventory_client_maps_status_codes():
    def mk(handler):
        return HttpInventoryClient("http://ingest", transport=httpx.MockTransport(handler))

    ok = mk(lambda r: httpx.Response(200, json={"on_hand": 1}))
    assert ok.latest("ITEM-001", "DC-BLR", AS_OF)["on_hand"] == 1
    assert mk(lambda r: httpx.Response(404, json={"detail": "none"})).latest(
        "ITEM-001", "DC-BLR", AS_OF) is None
    with pytest.raises(UpstreamError):
        mk(lambda r: httpx.Response(500)).latest("ITEM-001", "DC-BLR", AS_OF)


def test_forecast_client_maps_status_codes():
    def mk(handler):
        return HttpForecastClient("http://forecast", transport=httpx.MockTransport(handler))

    with pytest.raises(UpstreamRejected, match="insufficient history"):
        mk(lambda r: httpx.Response(422, json={"detail": "insufficient history"})).forecast(
            "ITEM-001", "DC-BLR", AS_OF, 5)
    with pytest.raises(UpstreamError):
        mk(lambda r: httpx.Response(503, json={"detail": "no model"})).forecast(
            "ITEM-001", "DC-BLR", AS_OF, 5)

    def boom(request):
        raise httpx.ConnectError("boom", request=request)

    with pytest.raises(UpstreamError):
        mk(boom).forecast("ITEM-001", "DC-BLR", AS_OF, 5)