import json
from datetime import date, timedelta

import pytest

from flowiq_features import (
    FEATURE_NAMES, DailyCounts, InsufficientHistory, PromoCalendar, build_features,
)

START = date(2026, 10, 1)  # a Thursday
AS_OF = START + timedelta(days=35)  # Thursday 2026-11-05
CAL = PromoCalendar(festive=((date(2026, 10, 28), date(2026, 11, 10)),),
                    promos={"ITEM-001": ((date(2026, 11, 4), date(2026, 11, 6)),)})
CALENDAR_ONLY = {"horizon_days", "dow", "is_weekend", "day_of_month", "is_festive", "is_promo"}


def history():
    return {START + timedelta(days=i): DailyCounts(search=100 * (i + 1), add_to_cart=10 * (i + 1),
                                                   order_placed=i + 1, order_cancelled=1)
            for i in range(35)}


def test_feature_values_on_known_history():
    f = build_features(history(), START, AS_OF, AS_OF, "ITEM-001", CAL)
    assert list(f) == list(FEATURE_NAMES)
    assert (f["orders_lag_1"], f["orders_lag_7"], f["orders_lag_14"]) == (35, 29, 22)
    assert f["orders_mean_7"] == pytest.approx(32)
    assert f["orders_mean_28"] == pytest.approx(21.5)
    assert f["orders_std_7"] == pytest.approx(2.0)
    assert f["carts_mean_7"] == pytest.approx(320)
    assert f["searches_mean_7"] == pytest.approx(3200)
    assert f["cancel_rate_7"] == pytest.approx(7 / 224)
    assert f["cart_to_order_7"] == pytest.approx(0.1)
    assert (f["dow"], f["is_weekend"], f["day_of_month"]) == (3, 0, 5)
    assert f["is_festive"] == 1 and f["is_promo"] == 1 and f["horizon_days"] == 0
    other = build_features(history(), START, AS_OF, AS_OF, "ITEM-002", CAL)
    assert other["is_promo"] == 0


def test_future_data_cannot_leak_into_features():
    target = AS_OF + timedelta(days=2)
    h = history()
    base = build_features(h, START, AS_OF, target, "ITEM-001", CAL)
    for k in range(5):
        h[AS_OF + timedelta(days=k)] = DailyCounts(10**6, 10**6, 10**6, 10**6)
    assert build_features(h, START, AS_OF, target, "ITEM-001", CAL) == base


def test_horizon_only_changes_calendar_features():
    f0 = build_features(history(), START, AS_OF, AS_OF, "ITEM-001", CAL)
    f3 = build_features(history(), START, AS_OF, AS_OF + timedelta(days=3), "ITEM-001", CAL)
    assert f3["horizon_days"] == 3 and f3["dow"] == 6 and f3["is_weekend"] == 1
    for name in FEATURE_NAMES:
        if name not in CALENDAR_ONLY:
            assert f3[name] == f0[name]


def test_target_before_as_of_or_too_far_ahead_is_rejected():
    with pytest.raises(ValueError, match="precede"):
        build_features(history(), START, AS_OF, AS_OF - timedelta(days=1), "ITEM-001", CAL)
    with pytest.raises(ValueError, match="maximum"):
        build_features(history(), START, AS_OF, AS_OF + timedelta(days=28), "ITEM-001", CAL)


def test_insufficient_history_is_rejected():
    with pytest.raises(InsufficientHistory):
        build_features(history(), AS_OF - timedelta(days=10), AS_OF, AS_OF, "ITEM-001", CAL)


def test_missing_days_count_as_zero():
    h = {AS_OF - timedelta(days=1): DailyCounts(add_to_cart=5, order_placed=10)}
    f = build_features(h, AS_OF - timedelta(days=60), AS_OF, AS_OF, "ITEM-001", CAL)
    assert f["orders_lag_1"] == 10 and f["orders_lag_7"] == 0
    assert f["orders_mean_7"] == pytest.approx(10 / 7)
    assert f["cart_to_order_7"] == pytest.approx(2.0)
    assert f["cancel_rate_7"] == 0.0


def test_calendar_from_promos_json(tmp_path):
    p = tmp_path / "promos.json"
    p.write_text(json.dumps([{"item_id": "ITEM-007", "start": "2026-09-05",
                              "end": "2026-09-11", "uplift": 1.5}]), encoding="utf-8")
    cal = PromoCalendar.from_promos_json(p, festive=[(date(2026, 10, 28), date(2026, 11, 10))])
    assert cal.is_promo("ITEM-007", date(2026, 9, 5)) and cal.is_promo("ITEM-007", date(2026, 9, 11))
    assert not cal.is_promo("ITEM-007", date(2026, 9, 12))
    assert not cal.is_promo("ITEM-001", date(2026, 9, 5))
    assert cal.is_festive(date(2026, 11, 10)) and not cal.is_festive(date(2026, 11, 11))