from datetime import date, timedelta

import numpy as np
import pytest

from flowiq_features import FEATURE_NAMES, DailyCounts, PromoCalendar
from forecast_service.modeling import (
    MODEL_FEATURES, ModelBundle, fit_models, load_bundle, predict_quantiles, predict_ratios,
    predict_rows, save_bundle,
)
from forecast_service.training import build_dataset, calibrate_margin, evaluate, split_three_way

DATA_START = date(2026, 9, 1)
DAYS = 84
LAST_DAY = DATA_START + timedelta(days=DAYS - 1)
C1, C2 = LAST_DAY - timedelta(days=28), LAST_DAY - timedelta(days=14)
CAL = PromoCalendar()
WEEKLY = [0.6, 0.7, 0.8, 0.9, 1.1, 1.5, 1.4]
KEYS = [("ITEM-001", "DC-BLR"), ("ITEM-002", "DC-DEL"), ("ITEM-003", "DC-MUM"), ("ITEM-004", "DC-HYD")]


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


def fitted():
    ds = build_dataset(make_histories(), DATA_START, LAST_DAY, CAL)
    train, cal, test = split_three_way(ds, C1, C2)
    models = fit_models(ds.X[train], ds.y_ratio[train], max_iter=100, min_samples_leaf=20)
    return ds, models, cal, test


def test_margin_widens_interval_but_not_median():
    models = {0.1: Const(0.8), 0.5: Const(1.0), 0.9: Const(1.2)}
    X = np.zeros((1, len(MODEL_FEATURES)))
    out = predict_quantiles(models, X, np.array([100.0]), margin=0.3)
    assert out.round(6).tolist() == [[50.0, 100.0, 150.0]]
    clipped = predict_quantiles(models, X, np.array([100.0]), margin=2.0)
    assert clipped[0, 0] == 0.0 and clipped[0, 1] == 100.0


def test_conformal_margin_guarantees_calibration_coverage():
    ds, models, cal, _ = fitted()
    m = calibrate_margin(models, ds, cal, alpha=0.2)
    ratios = predict_ratios(models, ds.X[cal])
    y = ds.y_ratio[cal]
    covered = (y >= ratios[:, 0] - m) & (y <= ratios[:, 2] + m)
    assert m >= 0.0 and covered.mean() >= 0.8


def test_three_way_split_never_overlaps_in_time():
    ds = build_dataset(make_histories(), DATA_START, LAST_DAY, CAL)
    train, cal, test = split_three_way(ds, C1, C2)
    assert ds.target[train].max() <= C1.toordinal()
    assert ds.as_of[cal].min() > C1.toordinal() and ds.target[cal].max() <= C2.toordinal()
    assert ds.as_of[test].min() > C2.toordinal()
    assert not (set(train) & set(cal)) and not (set(cal) & set(test))
    with pytest.raises(ValueError):
        split_three_way(ds, C2, C1)


def test_calibration_never_reduces_test_coverage_and_keeps_the_median():
    ds, models, cal, test = fitted()
    m = calibrate_margin(models, ds, cal, alpha=0.2)
    raw = evaluate(models, ds, test)
    calibrated = evaluate(models, ds, test, margin=m)
    assert calibrated["coverage_p10_p90"] >= raw["coverage_p10_p90"]
    assert calibrated["wape_model"] == raw["wape_model"]


def test_bundle_keeps_interval_margin(tmp_path):
    ds = build_dataset(make_histories(), DATA_START, LAST_DAY, CAL)
    models = fit_models(ds.X, ds.y_ratio, max_iter=20, min_samples_leaf=20)
    stamp = "2026-11-28T00:00:00+00:00"
    wide = ModelBundle("v-wide", models, MODEL_FEATURES, {}, stamp, interval_margin=0.25)
    tight = ModelBundle("v-tight", models, MODEL_FEATURES, {}, stamp)
    save_bundle(wide, tmp_path)
    loaded = load_bundle(tmp_path, "v-wide")
    row = {name: 0.0 for name in FEATURE_NAMES}
    row.update(orders_mean_28=100.0, orders_lag_1=100.0, orders_mean_7=100.0)
    assert loaded.interval_margin == 0.25
    wide_p10, wide_p50, wide_p90 = predict_rows(loaded, [row])[0]
    tight_p10, tight_p50, tight_p90 = predict_rows(tight, [row])[0]
    assert wide_p90 > tight_p90 and wide_p10 <= tight_p10 and wide_p50 == tight_p50