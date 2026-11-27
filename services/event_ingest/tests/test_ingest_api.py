from datetime import date

import pytest
from fastapi.testclient import TestClient

from event_ingest.app import create_app
from flowiq_datagen import GenConfig, generate


def ev(event_id="evt_1", etype="order_placed", item="ITEM-001", region="south",
       ts="2026-11-27T10:00:00+00:00", qty=1):
    return {"event_id": event_id, "event_type": etype, "item_id": item,
            "region": region, "ts": ts, "quantity": qty}


@pytest.fixture
def client():
    return TestClient(create_app(":memory:", max_batch=5))


def test_healthz(client):
    r = client.get("/healthz")
    assert r.status_code == 200 and r.json() == {"status": "ok", "events": 0}


def test_single_event_then_duplicate(client):
    first = client.post("/v1/events", json=ev("e1"))
    again = client.post("/v1/events", json=ev("e1"))
    assert first.status_code == 201 and first.json()["duplicate"] is False
    assert again.status_code == 200 and again.json()["duplicate"] is True


def test_batch_mixed_valid_duplicate_and_invalid(client):
    body = [ev("e1"), ev("e1"), ev("e2", item="bad-item"), ev("e3", qty=2)]
    r = client.post("/v1/events/batch", json=body)
    assert r.status_code == 200
    out = r.json()
    assert out["accepted"] == 2 and out["duplicates"] == 1
    assert len(out["rejected"]) == 1
    assert out["rejected"][0]["index"] == 2
    assert out["rejected"][0]["error"].startswith("item_id")


def test_batch_too_large_returns_413(client):
    r = client.post("/v1/events/batch", json=[ev(f"e{i}") for i in range(6)])
    assert r.status_code == 413


def test_naive_timestamp_is_rejected_per_item(client):
    r = client.post("/v1/events/batch", json=[ev("e9", ts="2026-11-27T10:00:00")])
    out = r.json()
    assert out["accepted"] == 0
    assert out["rejected"][0]["error"].startswith("ts")


def test_daily_aggregates_and_region_filter(client):
    client.post("/v1/events/batch", json=[
        ev("e1", qty=3), ev("e2", region="north", qty=2), ev("e3", etype="search", qty=10),
        ev("e4", ts="2026-11-28T09:00:00+00:00"),
    ])
    params = {"item_id": "ITEM-001", "start": "2026-11-27", "end": "2026-11-28"}
    rows = client.get("/v1/aggregates/daily", params=params).json()
    assert rows[0] == {"day": "2026-11-27", "search": 10, "add_to_cart": 0,
                       "order_placed": 5, "order_cancelled": 0}
    assert rows[1]["day"] == "2026-11-28" and rows[1]["order_placed"] == 1
    south = client.get("/v1/aggregates/daily", params={**params, "region": "south"}).json()
    assert south[0]["order_placed"] == 3


def test_day_bucket_uses_utc(client):
    client.post("/v1/events", json=ev("e1", ts="2026-11-27T23:30:00-05:00", qty=4))
    params = {"item_id": "ITEM-001", "start": "2026-11-28", "end": "2026-11-28"}
    rows = client.get("/v1/aggregates/daily", params=params).json()
    assert rows[0]["order_placed"] == 4


def test_daily_rejects_inverted_range(client):
    r = client.get("/v1/aggregates/daily",
                   params={"item_id": "ITEM-001", "start": "2026-11-28", "end": "2026-11-27"})
    assert r.status_code == 422


def test_metrics_expose_ingest_counters(client):
    client.post("/v1/events/batch", json=[ev("e1"), ev("e2"), ev("e2")])
    text = client.get("/metrics").text
    assert 'flowiq_ingest_events_total{event_type="order_placed"} 2.0' in text
    assert "flowiq_ingest_duplicates_total 1.0" in text


def test_generated_dataset_round_trip():
    client = TestClient(create_app(":memory:"))
    ds = generate(GenConfig(n_items=2, days=10))
    payload = [e.model_dump(mode="json") for e in ds.events]
    accepted = duplicates = 0
    for i in range(0, len(payload), 5000):
        out = client.post("/v1/events/batch", json=payload[i:i + 5000]).json()
        accepted += out["accepted"]
    for i in range(0, len(payload), 5000):
        duplicates += client.post("/v1/events/batch", json=payload[i:i + 5000]).json()["duplicates"]
    assert accepted == len(payload) and duplicates == len(payload)

    expected = sum(e.quantity for e in ds.events
                   if e.item_id == "ITEM-001" and e.event_type.value == "order_placed")
    rows = client.get("/v1/aggregates/daily", params={
        "item_id": "ITEM-001", "start": "2026-08-30", "end": "2026-09-08"}).json()
    assert sum(r["order_placed"] for r in rows) == expected


def test_daily_node_filter(client):
    client.post("/v1/events/batch", json=[
        {**ev("n1", qty=3), "node_id": "DC-BLR"},
        {**ev("n2", qty=5), "node_id": "DC-HYD"},
    ])
    params = {"item_id": "ITEM-001", "start": "2026-11-27", "end": "2026-11-27"}
    both = client.get("/v1/aggregates/daily", params=params).json()
    blr = client.get("/v1/aggregates/daily", params={**params, "node_id": "DC-BLR"}).json()
    assert both[0]["order_placed"] == 8 and blr[0]["order_placed"] == 3
