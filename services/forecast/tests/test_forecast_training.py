from datetime import date, timedelta

import httpx
import numpy as np

from flowiq_features import FEATURE_NAMES, DailyCounts, PromoCalendar
from forecast_service.modeling import (
    MODEL_FEATURES, ModelBundle, fit_models, load_bundle, load_current, predict_quantiles,
    predict_rows, promote, read_current, save_bundle, to_model_row,
)
from forecast_service.sources import fetch_histories
from forecast_service.training import build_dataset, evaluate, should_promote, split_by_cutoff

DATA_START = date(2026, 9, 1)
DAYS = 70
LAST_DAY = DATA_START + timedelta(days=DAYS - 1)
CAL = PromoCalendar()
WEEKLY = [0.6, 0.7, 0.8, 0.9, 1.1, 1.5, 1.4]
KEYS = [("ITEM-001", "DC-BLR"), ("ITEM-002", "DC-DEL"), ("ITEM-003", "DC-MUM"), ("ITEM-004", "DC-HYD")]


def feats(**over):
    base = {name: 0.0 for name in FEATURE_NAMES}
    base.update(over)
    return base


def make_histories(seed=0):
    rng = np.random.default_rng(seed)
    out = {}
    for i, key in enumerate(KEYS):
        base = 150 + 100 * i
        hist = {}
        for t in range(DAYS):
            d = DATA_START + timedelta(days=t)
            lam = base * WEEKLY[d.weekday()]
            orders = int(rng.poisson(rng.gamma(30, lam / 30)))
            hist[d] = DailyCounts(search=orders * 20, add_to_cart=orders * 3,
                                  order_placed=orders, order_cancelled=int(orders * 0.02))
        out[key] = hist
    return out


class Const:
    def __init__(self, v):
        self.v = v

    def predict(self, X):
        return np.full(len(X), self.v)


def test_to_model_row_scales_by_28_day_mean_with_floor():
    row, scale = to_model_row(feats(orders_mean_28=50.0, orders_lag_1=100.0, orders_mean_7=25.0))
    assert scale == 50.0 and len(row) == len(MODEL_FEATURES)
    assert row[MODEL_FEATURES.index("lag1_ratio")] == 2.0
    assert row[MODEL_FEATURES.index("mean7_ratio")] == 0.5
    row0, scale0 = to_model_row(feats(orders_lag_1=3.0))
    assert scale0 == 1.0 and row0[MODEL_FEATURES.index("lag1_ratio")] == 3.0


def test_quantiles_are_sorted_and_clipped():
    models = {0.1: Const(1.5), 0.5: Const(0.8), 0.9: Const(-0.2)}
    out = predict_quantiles(models, np.zeros((2, len(MODEL_FEATURES))), np.array([10.0, 20.0]))
    assert out.tolist() == [[0.0, 8.0, 15.0], [0.0, 16.0, 30.0]]


def test_dataset_rows_never_target_the_past_or_beyond_last_day():
    ds = build_dataset(make_histories(), DATA_START, LAST_DAY, CAL)
    assert ds.X.shape[1] == len(MODEL_FEATURES)
    assert (ds.target >= ds.as_of).all() and (ds.target <= LAST_DAY.toordinal()).all()
    assert (ds.target - ds.as_of).max() == 13
    assert ds.as_of.min() == (DATA_START + timedelta(days=28)).toordinal()


def test_features_ignore_days_at_or_after_as_of():
    h1 = make_histories()
    h2 = {k: dict(v) for k, v in h1.items()}
    for hist in h2.values():
        for t in range(65, DAYS):
            hist[DATA_START + timedelta(days=t)] = DailyCounts(10**6, 10**6, 10**6, 10**6)
    a = build_dataset(h1, DATA_START, LAST_DAY, CAL)
    b = build_dataset(h2, DATA_START, LAST_DAY, CAL)
    mask = a.as_of <= (DATA_START + timedelta(days=64)).toordinal()
    assert np.array_equal(a.X[mask], b.X[mask])
    assert not np.array_equal(a.y, b.y)


def test_model_beats_seasonal_naive_on_time_split_with_embargo():
    ds = build_dataset(make_histories(), DATA_START, LAST_DAY, CAL)
    cutoff = LAST_DAY - timedelta(days=14)
    train, test = split_by_cutoff(ds, cutoff)
    assert ds.target[train].max() <= cutoff.toordinal()
    assert ds.as_of[test].min() > cutoff.toordinal()
    models = fit_models(ds.X[train], ds.y_ratio[train], max_iter=100, min_samples_leaf=20)
    m = evaluate(models, ds, test)
    assert m["wape_model"] < m["wape_baseline"]
    assert 0.5 <= m["coverage_p10_p90"] <= 0.99


def test_bundle_roundtrip_preserves_predictions(tmp_path):
    ds = build_dataset(make_histories(), DATA_START, LAST_DAY, CAL)
    models = fit_models(ds.X, ds.y_ratio, max_iter=30, min_samples_leaf=20)
    bundle = ModelBundle("v-test", models, MODEL_FEATURES, {"wape_model": 0.3},
                         "2026-11-28T00:00:00+00:00")
    save_bundle(bundle, tmp_path)
    loaded = load_bundle(tmp_path, "v-test")
    rows = [feats(orders_mean_28=100.0, orders_lag_1=90.0, orders_mean_7=95.0, dow=2.0)]
    assert predict_rows(loaded, rows) == predict_rows(bundle, rows)
    assert (tmp_path / "v-test" / "metrics.json").exists()


def test_promotion_pointer_is_atomic_and_optional(tmp_path):
    assert read_current(tmp_path) is None and load_current(tmp_path) is None
    promote(tmp_path, "v1")
    promote(tmp_path, "v2")
    assert read_current(tmp_path) == "v2"
    assert [p.name for p in tmp_path.iterdir()] == ["current.txt"]


def test_promotion_gate():
    assert should_promote(0.30, 0.40, 0.05)
    assert not should_promote(0.39, 0.40, 0.05)
    assert not should_promote(0.50, 0.40, 0.0)


def test_fetch_histories_maps_ingest_rows():
    calls = []

    def handler(request):
        calls.append(dict(request.url.params))
        return httpx.Response(200, json=[{"day": "2026-10-01", "search": 9, "add_to_cart": 3,
                                          "order_placed": 2, "order_cancelled": 1}])

    client = httpx.Client(base_url="http://ingest", transport=httpx.MockTransport(handler))
    keys = [("ITEM-001", "DC-BLR"), ("ITEM-002", "DC-DEL")]
    out = fetch_histories("http://ingest", keys, date(2026, 10, 1), date(2026, 10, 28), client=client)
    assert set(out) == set(keys) and len(calls) == 2
    assert out[keys[0]][date(2026, 10, 1)] == DailyCounts(9, 3, 2, 1)
    assert calls[1]["item_id"] == "ITEM-002" and calls[1]["node_id"] == "DC-DEL"