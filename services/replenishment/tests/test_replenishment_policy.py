from dataclasses import replace

import pytest

from replenishment_service.policy import (
    InsufficientForecast, PolicyParams, Position, compute, sigma_from_interval, swanson_mean,
)

POINTS = [(80.0, 100.0, 120.0)] * 5
FLAT = PolicyParams(lead_time_days=4, review_period_days=1, service_level=0.95,
                    lead_time_std_days=0.0, correlation=0.0)


def pos(on_hand=260, in_transit=50, reserved=10):
    return Position(on_hand, in_transit, reserved)


def test_swanson_mean_and_interval_sigma():
    assert swanson_mean(80, 100, 120) == pytest.approx(100.0)
    assert sigma_from_interval(80, 120) == pytest.approx(15.606, abs=1e-3)
    assert sigma_from_interval(120, 80) == 0.0


def test_safety_stock_reorder_point_and_order_up_to_levels():
    r = compute(POINTS, pos(), FLAT)
    assert (r.safety_stock, r.reorder_point, r.order_up_to) == (58, 458, 558)
    assert r.mean_daily_demand == pytest.approx(100.0)


def test_orders_up_to_level_when_position_is_at_or_below_reorder_point():
    r = compute(POINTS, pos(), FLAT)
    assert r.inventory_position == 300 and r.action == "order" and r.order_qty == 258
    assert r.days_of_cover == pytest.approx(3.0)
    assert "order 258" in r.reason


def test_holds_when_position_is_above_reorder_point():
    r = compute(POINTS, pos(on_hand=700, in_transit=0, reserved=0), FLAT)
    assert r.action == "hold" and r.order_qty == 0 and "hold" in r.reason


def test_pack_size_and_moq_rounding():
    assert compute(POINTS, pos(), replace(FLAT, pack_size=100)).order_qty == 300
    assert compute(POINTS, pos(), replace(FLAT, moq=400)).order_qty == 400
    assert compute(POINTS, pos(), replace(FLAT, pack_size=100, moq=450)).order_qty == 500


def test_reserved_units_reduce_the_inventory_position():
    held = compute(POINTS, pos(on_hand=500, in_transit=0, reserved=0), FLAT)
    ordered = compute(POINTS, pos(on_hand=500, in_transit=0, reserved=100), FLAT)
    assert held.action == "hold"
    assert ordered.action == "order" and ordered.order_qty == 158


def test_more_uncertainty_or_higher_service_level_raises_safety_stock():
    base = compute(POINTS, pos(), FLAT).safety_stock
    assert compute(POINTS, pos(), replace(FLAT, correlation=0.3)).safety_stock > base
    assert compute(POINTS, pos(), replace(FLAT, lead_time_std_days=1.0)).safety_stock > base
    assert compute(POINTS, pos(), replace(FLAT, service_level=0.99)).safety_stock > base


def test_too_few_forecast_points_is_rejected():
    with pytest.raises(InsufficientForecast, match="need 5"):
        compute(POINTS[:4], pos(), FLAT)


def test_zero_forecast_holds_with_no_cover_figure():
    r = compute([(0.0, 0.0, 0.0)] * 5, pos(), FLAT)
    assert r.action == "hold" and r.order_qty == 0 and r.order_up_to == 0
    assert r.days_of_cover is None


@pytest.mark.parametrize("override", [{"lead_time_days": 0}, {"service_level": 0.4},
                                      {"pack_size": 0}])
def test_invalid_parameters_are_rejected(override):
    with pytest.raises(ValueError):
        compute(POINTS, pos(), replace(FLAT, **override))