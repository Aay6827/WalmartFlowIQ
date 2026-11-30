import math
from datetime import date, datetime, timedelta, timezone

import pytest

from order_promise_service import engine
from order_promise_service.regions import pincode_region

IST = engine.IST


def at(y, m, d, h, mi=0, tz=IST):
    return datetime(y, m, d, h, mi, tzinfo=tz)


def test_before_cutoff_ships_same_day():
    assert engine.ship_date(at(2026, 11, 30, 10)) == date(2026, 11, 30)  # Monday


def test_at_cutoff_ships_next_day():
    assert engine.ship_date(at(2026, 11, 30, 14)) == date(2026, 12, 1)


def test_saturday_after_cutoff_skips_sunday():
    assert engine.ship_date(at(2026, 11, 28, 15)) == date(2026, 11, 30)


def test_sunday_order_ships_monday():
    assert engine.ship_date(at(2026, 11, 29, 10)) == date(2026, 11, 30)


def test_cutoff_is_evaluated_in_ist_not_utc():
    utc = timezone.utc
    assert engine.ship_date(at(2026, 11, 30, 8, 29, utc)) == date(2026, 11, 30)  # 13:59 IST
    assert engine.ship_date(at(2026, 11, 30, 8, 30, utc)) == date(2026, 12, 1)   # 14:00 IST


def test_order_date_uses_ist():
    assert engine.order_date(at(2026, 11, 29, 20, 0, timezone.utc)) == date(2026, 11, 30)


def test_normal_cdf_anchors():
    assert engine.normal_cdf(0) == pytest.approx(0.5)
    assert engine.normal_cdf(1.2815515655446004) == pytest.approx(0.9, abs=1e-6)


def test_stock_probability_edges():
    assert engine.stock_probability(5, 10, 0, 1) == 0.0           # cannot cover the order
    assert engine.stock_probability(110, 10, 100, 0) == 1.0       # deterministic and covered
    assert engine.stock_probability(110, 10, 120, 0) == 0.0       # deterministic and short
    assert engine.stock_probability(110, 10, 90, 10) == pytest.approx(0.8413, abs=1e-3)
    assert engine.stock_probability(110, 10, 90, 1) > 0.999


def test_more_stock_never_lowers_probability():
    probs = [engine.stock_probability(a, 10, 40, 8) for a in range(10, 120, 5)]
    assert probs == sorted(probs)


def test_demand_until_dispatch_adds_means_and_variances():
    pts = [{"p10": 8, "p50": 10, "p90": 12}, {"p10": 8, "p50": 10, "p90": 12}]
    mean, sigma = engine.demand_until_dispatch(pts)
    day = 4 / (2 * engine.Z_P90)
    assert mean == 20
    assert sigma == pytest.approx(math.sqrt(2) * day)


def test_on_time_probability_falls_with_transit():
    assert engine.on_time_probability(1) > engine.on_time_probability(2) > engine.on_time_probability(3)
    assert engine.on_time_probability(5) == engine.ON_TIME_DEFAULT


def test_fallback_probability():
    assert engine.fallback_stock_probability(100, 10) == engine.FALLBACK_COMFORT_P
    assert engine.fallback_stock_probability(30, 10) == engine.FALLBACK_TIGHT_P
    assert engine.fallback_stock_probability(5, 10) == 0.0


@pytest.mark.parametrize("pin,region", [
    ("560001", "south"), ("600001", "south"), ("500001", "south"),
    ("110001", "north"), ("226001", "north"),
    ("400001", "west"), ("380001", "west"),
    ("700001", "east"), ("800001", "east")])
def test_pincode_regions(pin, region):
    assert pincode_region(pin) == region


@pytest.mark.parametrize("pin", ["900001", "000001", "56001", "abcdef", ""])
def test_unserved_pincodes(pin):
    assert pincode_region(pin) is None
