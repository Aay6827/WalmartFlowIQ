import json
from datetime import date, datetime, timezone

import pytest

from flowiq_common import EventType
from flowiq_datagen import NODE_WEIGHTS, NODES, GenConfig, generate, write_dataset


@pytest.fixture(scope="module")
def ds():
    return generate(GenConfig(n_items=10))


def _ratios(ds, pred):
    base = {i.item_id: i for i in ds.items}
    vals = []
    for r in ds.demand:
        item = base[r["item_id"]]
        if pred(r, item):
            vals.append(r["demand"] / (item.base_demand * NODE_WEIGHTS[r["node_id"]]))
    return sum(vals) / len(vals)


def test_same_seed_is_deterministic_and_different_seed_differs():
    a = generate(GenConfig(seed=7, n_items=5, days=30))
    b = generate(GenConfig(seed=7, n_items=5, days=30))
    c = generate(GenConfig(seed=8, n_items=5, days=30))
    assert a.demand == b.demand
    assert a.demand != c.demand


def test_row_counts(ds):
    assert len(ds.demand) == 10 * len(NODES) * 90
    assert len(ds.inventory) == len(ds.demand)


def test_sales_are_censored_by_stock(ds):
    assert all(0 <= r["units_sold"] <= r["demand"] for r in ds.demand)
    assert all(r["stockout"] == int(r["units_sold"] < r["demand"]) for r in ds.demand)


def test_weekends_sell_more_than_midweek(ds):
    def dow(r):
        return date.fromisoformat(r["date"]).weekday()
    plain = lambda r: not r["promo"] and not r["festive"]
    weekend = _ratios(ds, lambda r, i: plain(r) and dow(r) in (5, 6))
    midweek = _ratios(ds, lambda r, i: plain(r) and dow(r) in (1, 2))
    assert weekend > midweek * 1.15


def test_promo_uplift(ds):
    promo = _ratios(ds, lambda r, i: r["promo"] and not r["festive"])
    plain = _ratios(ds, lambda r, i: not r["promo"] and not r["festive"])
    assert promo > plain * 1.2


def test_festive_uplift_for_electronics(ds):
    fest = _ratios(ds, lambda r, i: i.category == "electronics" and r["festive"] and not r["promo"])
    plain = _ratios(ds, lambda r, i: i.category == "electronics" and not r["festive"] and not r["promo"])
    assert fest > plain * 1.4


def test_inventory_snapshots_are_valid(ds):
    assert all(s.reserved <= s.on_hand and s.on_hand >= 0 and s.in_transit >= 0 for s in ds.inventory)


def test_events_sorted_and_inside_window(ds):
    ts = [e.ts for e in ds.events]
    assert ts == sorted(ts)
    lo = datetime(2026, 8, 30, tzinfo=timezone.utc)
    hi = datetime(2026, 11, 28, tzinfo=timezone.utc)
    assert lo <= ts[0] and ts[-1] < hi


def test_funnel_shape(ds):
    total = {t: 0 for t in EventType}
    for e in ds.events:
        total[e.event_type] += e.quantity
    assert total[EventType.SEARCH] > total[EventType.ADD_TO_CART] > total[EventType.ORDER_PLACED]


def test_cancellations_cover_lost_sales(ds):
    lost = sum(r["demand"] - r["units_sold"] for r in ds.demand)
    cancelled = sum(e.quantity for e in ds.events if e.event_type == EventType.ORDER_CANCELLED)
    assert lost > 0
    assert cancelled >= lost


def test_write_dataset_creates_consistent_files(tmp_path):
    small = generate(GenConfig(n_items=3, days=20))
    counts = write_dataset(small, tmp_path)
    assert (tmp_path / "demand.csv").read_text(encoding="utf-8").count("\n") == counts["demand"] + 1
    assert len((tmp_path / "events.jsonl").read_text(encoding="utf-8").splitlines()) == counts["events"]
    assert len((tmp_path / "inventory.jsonl").read_text(encoding="utf-8").splitlines()) == counts["inventory"]
    assert len(json.loads((tmp_path / "catalog.json").read_text(encoding="utf-8"))) == 3


def test_events_carry_node_matching_region(ds):
    region_of = dict(NODES)
    assert all(e.node_id in region_of and region_of[e.node_id] == e.region for e in ds.events)
