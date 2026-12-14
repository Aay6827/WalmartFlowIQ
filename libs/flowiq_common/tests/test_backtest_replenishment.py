"""Logic of the replenishment backtest on synthetic series (no stack needed)."""
import importlib.util
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "backtest_replenishment.py"
spec = importlib.util.spec_from_file_location("backtest_replenishment_script", SCRIPT)
bt = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = bt
spec.loader.exec_module(bt)

D0 = date(2026, 1, 1)


def days(n):
    return [D0 + timedelta(days=i) for i in range(n)]


def flat(n, value):
    return {d: value for d in days(n)}


def test_wilson_interval_is_sensible():
    lo, hi = bt.wilson(95, 100)
    assert 0.88 < lo < 0.90 and 0.97 < hi < 0.99
    assert bt.wilson(0, 0) == (0.0, 0.0)
    lo, hi = bt.wilson(100, 100)
    assert hi == pytest.approx(1.0) and lo > 0.95


def test_verdict_uses_the_interval():
    assert bt.verdict(940, 1000, 0.95) == "consistent with the target"
    assert bt.verdict(800, 1000, 0.95) == "below the target (under-protected)"
    assert bt.verdict(995, 1000, 0.95) == "above the target (more stock than needed)"


def test_pick_days_leaves_room_for_the_protection_interval():
    last = date(2026, 3, 31)
    d = bt.pick_days(last, 10, 5)
    assert len(d) == 10 and d == sorted(d)
    assert d[-1] + timedelta(days=4) == last


def test_naive_levels_for_constant_demand_have_no_safety_stock():
    assert bt.naive_levels([10.0] * 14, lead=4, review=1, service_level=0.95) == (40, 50)


def test_naive_levels_add_safety_stock_when_demand_varies():
    s, big_s = bt.naive_levels([5.0, 15.0] * 7, lead=4, review=1, service_level=0.95)
    assert s > 40 and big_s > 50 and big_s > s


def test_simulation_with_ample_levels_never_stocks_out():
    n = 40
    demand = flat(n, 10.0)
    levels = {d: (60, 100) for d in days(n)}
    sim = bt.simulate(days(n), demand, levels, init_on_hand=60, lead_time=4, lt_std=0.0, seed_key="a", warmup=7)
    assert sim.stockout_days == 0 and sim.sold == sim.demand
    assert bt.summarise(sim)["fill_rate"] == 1.0 and sim.orders > 0


def test_simulation_without_orders_runs_dry():
    n = 40
    sim = bt.simulate(days(n), flat(n, 10.0), {d: (-1, 0) for d in days(n)}, init_on_hand=50, lead_time=4,
                      lt_std=0.0, seed_key="a", warmup=7)
    assert sim.orders == 0
    assert bt.summarise(sim)["fill_rate"] < 0.2 and sim.stockout_days > 20


def test_lead_time_draw_is_reproducible_and_shared():
    n = 40
    kw = dict(init_on_hand=30, lead_time=4, lt_std=0.82, seed_key="ITEM-001|DC-BLR", warmup=7)
    levels = {d: (45, 80) for d in days(n)}
    a = bt.simulate(days(n), flat(n, 10.0), levels, **kw)
    b = bt.simulate(days(n), flat(n, 10.0), levels, **kw)
    assert a == b


def test_warmup_days_are_not_counted():
    n = 20
    sim = bt.simulate(days(n), flat(n, 10.0), {d: (60, 100) for d in days(n)}, init_on_hand=60, lead_time=4,
                      lt_std=0.0, seed_key="a", warmup=7)
    assert sim.days == n - 7


def test_policy_levels_match_the_service_policy():
    policy = pytest.importorskip("replenishment_service.policy")
    params = policy.PolicyParams(lead_time_days=4, review_period_days=1, service_level=0.95)
    points = [(8.0, 10.0, 12.0)] * 5
    s, big_s = bt.policy_levels(points, params)
    assert s >= 40 and big_s >= 50 and big_s >= s
    res = policy.compute(points, policy.Position(0, 0, 0), params)
    assert (s, big_s) == (res.reorder_point, res.order_up_to)


def test_on_hand_interpolation():
    curve = [(0.90, 50.0), (0.96, 80.0), (0.99, 110.0)]
    assert bt.on_hand_at(curve, 0.93) == pytest.approx(65.0)
    assert bt.on_hand_at(curve, 0.96) == pytest.approx(80.0)
    assert bt.on_hand_at(curve, 0.85) is None and bt.on_hand_at(curve, 0.995) is None
    assert bt.on_hand_at([], 0.9) is None
