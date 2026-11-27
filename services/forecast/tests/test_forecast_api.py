from datetime import date, timedelta

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient

from flowiq_features import FEATURE_NAMES
from forecast_service.app import create_app
from forecast_service.client import FeatureRejected, FeatureUnavailable, HttpFeatureClient
from forecast_service.modeling import MODEL_FEATURES, ModelBundle, fit_models, promote, save_bundle

AS_OF = date(2026, 11, 20)
PARAMS = {"item_id": "ITEM-001", "node_id": "DC-BLR", "as_of": AS_OF.isoformat()}
STAMP = "2026-11-28T00:00:00+00:00"


class Const:
    def __init__(self, v):
        self.v = v

    def predict(self, X):
        return np.full(len(X), self.v)


def const_bundle(version="v-test"):
    return ModelBundle(version, {0.1: Const(1.0), 0.5: Const(1.2), 0.9: Const(1.5)},
                       MODEL_FEATURES, {}, STAMP)


class FakeFeatures:
    def __init__(self, error=None):
        self.error = error

    def features(self, item_id, node_id, as_of, horizon_days):
        if self.error:
            raise self.error
        rows = []
        for step in range(horizon_days):
            f = {n: 0.0 for n in FEATURE_NAMES}
            f["orders_mean_28"] = 100.0
            f["horizon_days"] = float(step)
            rows.append({"target_date": (as_of + timedelta(days=step)).isoformat(), "features": f})
        return {"rows": rows}


def make(features=None, bundle=None, model_dir=None):
    return TestClient(create_app(features or FakeFeatures(), model_dir=model_dir,
                                 initial_bundle=bundle))


def test_healthz_reports_model_version():
    assert make(bundle=const_bundle()).get("/healthz").json() == {
        "status": "ok", "model_version": "v-test"}


def test_forecast_scales_ratios_by_recent_level():
    r = make(bundle=const_bundle()).get("/v1/forecast", params={**PARAMS, "horizon_days": 3})
    assert r.status_code == 200
    body = r.json()
    assert body["model_version"] == "v-test" and len(body["points"]) == 3
    assert body["points"][0] == {"target_date": "2026-11-20", "p10": 100.0, "p50": 120.0, "p90": 150.0}


def test_no_promoted_model_returns_503():
    r = make().get("/v1/forecast", params=PARAMS)
    assert r.status_code == 503


def test_feature_rejection_is_passed_through_as_422():
    client = make(FakeFeatures(FeatureRejected("insufficient history")), bundle=const_bundle())
    r = client.get("/v1/forecast", params=PARAMS)
    assert r.status_code == 422 and r.json()["detail"] == "insufficient history"


def test_feature_service_outage_returns_502():
    client = make(FakeFeatures(FeatureUnavailable("down")), bundle=const_bundle())
    r = client.get("/v1/forecast", params=PARAMS)
    assert r.status_code == 502 and "feature-service unavailable" in r.json()["detail"]


@pytest.mark.parametrize("h", [0, 29])
def test_horizon_bounds(h):
    client = make(bundle=const_bundle())
    assert client.get("/v1/forecast", params={**PARAMS, "horizon_days": h}).status_code == 422


def test_reload_picks_up_newly_promoted_model(tmp_path):
    client = make(model_dir=tmp_path)
    assert client.get("/v1/forecast", params=PARAMS).status_code == 503
    rng = np.random.default_rng(0)
    X = rng.random((80, len(MODEL_FEATURES)))
    y = rng.random(80) + 0.5
    bundle = ModelBundle("v-real", fit_models(X, y, max_iter=10, min_samples_leaf=5),
                         MODEL_FEATURES, {}, STAMP)
    save_bundle(bundle, tmp_path)
    promote(tmp_path, "v-real")
    assert client.post("/v1/model/reload").json() == {"model_version": "v-real"}
    r = client.get("/v1/forecast", params={**PARAMS, "horizon_days": 2})
    assert r.status_code == 200 and r.json()["model_version"] == "v-real"
    assert all(p["p10"] <= p["p50"] <= p["p90"] for p in r.json()["points"])


def test_metrics_count_points_served():
    client = make(bundle=const_bundle())
    client.get("/v1/forecast", params={**PARAMS, "horizon_days": 3})
    text = client.get("/metrics").text
    assert "flowiq_forecast_points_total 3.0" in text
    assert 'flowiq_forecast_model_loaded{version="v-test"} 1.0' in text


def test_http_feature_client_maps_status_codes():
    def mk(handler):
        return HttpFeatureClient("http://features", transport=httpx.MockTransport(handler))

    with pytest.raises(FeatureRejected, match="insufficient history"):
        mk(lambda req: httpx.Response(422, json={"detail": "insufficient history"})).features(
            "ITEM-001", "DC-BLR", AS_OF, 3)
    with pytest.raises(FeatureUnavailable):
        mk(lambda req: httpx.Response(500)).features("ITEM-001", "DC-BLR", AS_OF, 3)

    def boom(request):
        raise httpx.ConnectError("boom", request=request)

    with pytest.raises(FeatureUnavailable):
        mk(boom).features("ITEM-001", "DC-BLR", AS_OF, 3)