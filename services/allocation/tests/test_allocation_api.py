import httpx
import pytest
from fastapi.testclient import TestClient

from allocation_service.app import create_app
from allocation_service.clients import HttpInventoryClient, UpstreamError
from allocation_service.ledger import Ledger
from allocation_service.service import AllocationService

AS_OF = "2026-11-28"
STOCK = {("ITEM-001", "DC-BLR"): 100, ("ITEM-002", "DC-BLR"): 100,
         ("ITEM-001", "DC-HYD"): 100, ("ITEM-002", "DC-HYD"): 100}


class FakeInventory:
    def __init__(self, stock=None, error=None):
        self.stock, self.error = stock or {}, error

    def latest(self, item_id, node_id, as_of):
        if self.error:
            raise self.error
        qty = self.stock.get((item_id, node_id))
        return None if qty is None else {"available": qty}


def make(stock=None, error=None):
    service = AllocationService(FakeInventory(stock, error), Ledger())
    return TestClient(create_app(service))


def order(order_id="o1", region="south", lines=(("ITEM-001", 10), ("ITEM-002", 5))):
    return {"order_id": order_id, "destination_region": region,
            "lines": [{"item_id": i, "quantity": q} for i, q in lines]}


def test_healthz():
    assert make().get("/healthz").json() == {"status": "ok"}


def test_new_order_is_created_and_replay_is_acknowledged():
    client = make(STOCK)
    first = client.post("/v1/allocate", params={"as_of": AS_OF}, json=order())
    assert first.status_code == 201
    body = first.json()
    assert body["status"] == "full" and body["shipments"] == 1 and body["split"] is False
    assert body["estimated_cost"] == 85.0 and body["replayed"] is False
    assert body["allocations"] == [
        {"item_id": "ITEM-001", "node_id": "DC-BLR", "quantity": 10},
        {"item_id": "ITEM-002", "node_id": "DC-BLR", "quantity": 5}]
    again = client.post("/v1/allocate", params={"as_of": AS_OF}, json=order())
    assert again.status_code == 200 and again.json()["replayed"] is True


def test_reusing_an_order_id_with_different_content_returns_409():
    client = make(STOCK)
    client.post("/v1/allocate", params={"as_of": AS_OF}, json=order())
    changed = order(lines=(("ITEM-001", 11), ("ITEM-002", 5)))
    assert client.post("/v1/allocate", params={"as_of": AS_OF}, json=changed).status_code == 409


def test_unknown_region_and_duplicate_batch_ids_are_rejected():
    client = make(STOCK)
    assert client.post("/v1/allocate", params={"as_of": AS_OF},
                       json=order(region="mars")).status_code == 422
    dup = {"as_of": AS_OF, "orders": [order("o1"), order("o1")]}
    assert client.post("/v1/allocate/batch", json=dup).status_code == 422


def test_inventory_outage_returns_502_and_stores_nothing():
    client = make(error=UpstreamError("down"))
    r = client.post("/v1/allocate", params={"as_of": AS_OF}, json=order())
    assert r.status_code == 502 and "inventory unavailable" in r.json()["detail"]
    assert client.get("/v1/allocations/o1").status_code == 404


def test_batch_applies_orders_in_sequence_and_summarises():
    client = make({("ITEM-001", "DC-BLR"): 10, ("ITEM-001", "DC-HYD"): 10})
    body = {"as_of": AS_OF, "orders": [
        order("o1", lines=(("ITEM-001", 10),)),
        order("o2", lines=(("ITEM-001", 10),)),
        order("o3", lines=(("ITEM-001", 5),))]}
    out = client.post("/v1/allocate/batch", json=body).json()
    s = out["summary"]
    assert (s["full"], s["partial"], s["none"], s["split_orders"], s["units"], s["replayed"]) == (
        2, 0, 1, 0, 20, 0)
    assert out["decisions"][0]["allocations"][0]["node_id"] == "DC-BLR"
    assert out["decisions"][1]["allocations"][0]["node_id"] == "DC-HYD"
    assert out["decisions"][2]["status"] == "none"


def test_allocation_can_be_read_and_released():
    client = make(STOCK)
    client.post("/v1/allocate", params={"as_of": AS_OF}, json=order())
    assert client.get("/v1/allocations/o1").json()["order_id"] == "o1"
    assert client.delete("/v1/allocations/o1").status_code == 204
    assert client.get("/v1/allocations/o1").status_code == 404
    assert client.delete("/v1/allocations/o1").status_code == 404


def test_metrics_count_decisions_units_and_replays():
    client = make(STOCK)
    client.post("/v1/allocate", params={"as_of": AS_OF}, json=order())
    client.post("/v1/allocate", params={"as_of": AS_OF}, json=order())
    text = client.get("/metrics").text
    assert 'flowiq_allocation_orders_total{status="full"} 1.0' in text
    assert "flowiq_allocation_units_total 15.0" in text
    assert "flowiq_allocation_replays_total 1.0" in text


def test_inventory_client_maps_status_codes():
    def mk(handler):
        return HttpInventoryClient("http://ingest", transport=httpx.MockTransport(handler))

    from datetime import date
    day = date(2026, 11, 27)
    assert mk(lambda r: httpx.Response(200, json={"available": 7})).latest(
        "ITEM-001", "DC-BLR", day)["available"] == 7
    assert mk(lambda r: httpx.Response(404, json={"detail": "none"})).latest(
        "ITEM-001", "DC-BLR", day) is None
    with pytest.raises(UpstreamError):
        mk(lambda r: httpx.Response(500)).latest("ITEM-001", "DC-BLR", day)
