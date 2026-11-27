from datetime import date, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from feature_service.app import create_app
from feature_service.client import HttpIngestClient, IngestUnavailable
from flowiq_features import FEATURE_NAMES, PromoCalendar

DATA_START = date(2026, 9, 1)
AS_OF = date(2026, 11, 1)
PARAMS = {"item_id": "ITEM-001", "node_id": "DC-BLR", "as_of": AS_OF.isoformat()}


def rows_between(start, end):
    out, d = [], start
    while d <= end:
        out.append({"day": d.isoformat(), "search": 100, "add_to_cart": 10,
                    "order_placed": 5, "order_cancelled": 1})
        d += timedelta(days=1)
    return out


class FakeIngest:
    def __init__(self, fail=False):
        self.calls, self.fail = [], fail

    def daily(self, item_id, node_id, start, end):
        self.calls.append((item_id, node_id, start, end))
        if self.fail:
            raise IngestUnavailable("down")
        return rows_between(max(start, DATA_START), end)


def make(fake=None, data_start=DATA_START):
    fake = fake or FakeIngest()
    return TestClient(create_app(fake, PromoCalendar(), data_start)), fake


def test_healthz():
    client, _ = make()
    assert client.get("/healthz").json() == {"status": "ok"}


def test_feature_rows_and_ingest_only_asked_for_past_days():
    client, fake = make()
    r = client.get("/v1/features", params={**PARAMS, "horizon_days": 3})
    assert r.status_code == 200
    body = r.json()
    assert body["feature_names"] == list(FEATURE_NAMES)
    assert [row["target_date"] for row in body["rows"]] == ["2026-11-01", "2026-11-02", "2026-11-03"]
    assert body["rows"][0]["features"]["orders_lag_1"] == 5
    assert body["rows"][2]["features"]["horizon_days"] == 2
    assert fake.calls == [("ITEM-001", "DC-BLR", AS_OF - timedelta(days=28), AS_OF - timedelta(days=1))]


def test_insufficient_history_returns_422_without_calling_ingest():
    client, fake = make(data_start=AS_OF - timedelta(days=10))
    r = client.get("/v1/features", params=PARAMS)
    assert r.status_code == 422 and "insufficient history" in r.json()["detail"]
    assert fake.calls == []


def test_upstream_failure_returns_502():
    client, _ = make(FakeIngest(fail=True))
    r = client.get("/v1/features", params=PARAMS)
    assert r.status_code == 502 and "event-ingest unavailable" in r.json()["detail"]


@pytest.mark.parametrize("h", [0, 29])
def test_horizon_bounds(h):
    client, _ = make()
    assert client.get("/v1/features", params={**PARAMS, "horizon_days": h}).status_code == 422


def test_metrics_count_rows_served():
    client, _ = make()
    client.get("/v1/features", params={**PARAMS, "horizon_days": 3})
    assert "flowiq_feature_rows_total 3.0" in client.get("/metrics").text


def test_http_client_sends_expected_query():
    seen = {}

    def handler(request):
        seen["params"] = dict(request.url.params)
        return httpx.Response(200, json=[{"day": "2026-10-01", "order_placed": 1}])

    c = HttpIngestClient("http://ingest", transport=httpx.MockTransport(handler))
    out = c.daily("ITEM-001", "DC-BLR", date(2026, 10, 1), date(2026, 10, 28))
    assert out[0]["order_placed"] == 1
    assert seen["params"] == {"item_id": "ITEM-001", "node_id": "DC-BLR",
                              "start": "2026-10-01", "end": "2026-10-28"}


def test_http_client_maps_connection_error():
    def handler(request):
        raise httpx.ConnectError("boom", request=request)

    c = HttpIngestClient("http://ingest", transport=httpx.MockTransport(handler))
    with pytest.raises(IngestUnavailable):
        c.daily("ITEM-001", "DC-BLR", date(2026, 10, 1), date(2026, 10, 28))


def test_http_client_maps_server_error():
    c = HttpIngestClient("http://ingest",
                         transport=httpx.MockTransport(lambda request: httpx.Response(500)))
    with pytest.raises(IngestUnavailable):
        c.daily("ITEM-001", "DC-BLR", date(2026, 10, 1), date(2026, 10, 28))