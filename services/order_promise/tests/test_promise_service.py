from datetime import date, datetime, timedelta

import pytest

from allocation_service.clients import UpstreamError
from flowiq_common import PromiseRequest
from order_promise_service.engine import IST
from order_promise_service.service import PromiseError, PromiseService

MON_10AM = datetime(2026, 11, 30, 10, 0, tzinfo=IST)
MON_3PM = datetime(2026, 11, 30, 15, 0, tzinfo=IST)
SAT_3PM = datetime(2026, 11, 28, 15, 0, tzinfo=IST)


class FakeInventory:
    def __init__(self, stock, error=None):
        self.stock, self.error, self.calls = stock, error, []

    def latest(self, item_id, node_id, as_of):
        self.calls.append((item_id, node_id, as_of))
        if self.error:
            raise self.error
        qty = self.stock.get((item_id, node_id))
        return None if qty is None else {"available": qty}


class FakeForecast:
    def __init__(self, daily=10.0, spread=2.0, error=None, short=False):
        self.daily, self.spread, self.error, self.short = daily, spread, error, short
        self.calls = []

    def forecast(self, item_id, node_id, as_of, horizon_days):
        self.calls.append((item_id, node_id, as_of, horizon_days))
        if self.error:
            raise self.error
        n = horizon_days - 1 if self.short else horizon_days
        return {"points": [{"p10": self.daily - self.spread, "p50": self.daily,
                            "p90": self.daily + self.spread} for _ in range(n)]}


def req(qty=10, pin="560001", at=MON_10AM, item="ITEM-001"):
    return PromiseRequest(item_id=item, quantity=qty, destination_pincode=pin, requested_at=at)


def svc(stock, forecast=None, error=None):
    return PromiseService(FakeInventory(stock, error), forecast or FakeForecast())


def test_simple_quote_from_the_nearest_dc():
    q = svc({("ITEM-001", "DC-BLR"): 500}).quote(req())
    assert q.node_id == "DC-BLR" and q.destination_region == "south"
    assert q.ship_date == date(2026, 11, 30) and q.transit_days == 1
    assert q.promise_date == date(2026, 12, 1) and q.buffer_days == 0
    assert q.cost_to_serve == 40.0 + 2.0 * 10
    assert q.mode.value == "ship_from_dc" and q.degraded is False
    assert q.confidence == pytest.approx(0.98, abs=1e-3)


def test_order_after_cutoff_ships_next_day():
    q = svc({("ITEM-001", "DC-BLR"): 500}).quote(req(at=MON_3PM))
    assert q.ship_date == date(2026, 12, 1) and q.promise_date == date(2026, 12, 2)


def test_inventory_is_read_from_the_previous_day_snapshot():
    inv = FakeInventory({("ITEM-001", "DC-BLR"): 500})
    PromiseService(inv, FakeForecast()).quote(req())
    assert {c[2] for c in inv.calls} == {date(2026, 11, 29)}
    assert {c[1] for c in inv.calls} == {"DC-BLR", "DC-DEL", "DC-HYD", "DC-KOL", "DC-MUM"}


@pytest.mark.parametrize("at,days", [(MON_10AM, 1), (MON_3PM, 2), (SAT_3PM, 3)])
def test_forecast_horizon_covers_the_days_until_dispatch(at, days):
    fc = FakeForecast()
    svc({("ITEM-001", "DC-BLR"): 500}, fc).quote(req(at=at))
    (item, node, as_of, horizon), = fc.calls
    assert (item, node, horizon) == ("ITEM-001", "DC-BLR", days)
    assert as_of == at.astimezone(IST).date()  # forecast points start on the as_of day


def test_tight_stock_lowers_confidence_and_adds_a_buffer_day():
    q = svc({("ITEM-001", "DC-BLR"): 12}).quote(req(qty=10))
    assert q.stock_confidence < 0.01 and q.confidence < 0.8
    assert q.buffer_days == 1 and q.promise_date == date(2026, 12, 2)
    assert "buffer day" in q.reason


def test_more_stock_gives_higher_confidence():
    low = svc({("ITEM-001", "DC-BLR"): 20}).quote(req(qty=10))
    mid = svc({("ITEM-001", "DC-BLR"): 40}).quote(req(qty=10))
    high = svc({("ITEM-001", "DC-BLR"): 400}).quote(req(qty=10))
    assert low.confidence <= mid.confidence <= high.confidence
    assert high.confidence > low.confidence


def test_split_shipment_multiplies_confidence_and_uses_the_slowest_leg():
    stock = {("ITEM-001", "DC-BLR"): 100, ("ITEM-001", "DC-HYD"): 100}
    q = svc(stock, FakeForecast(daily=1.0, spread=0.2)).quote(req(qty=150))
    assert len(q.shipments) == 2 and sum(s.quantity for s in q.shipments) == 150
    assert q.delivery_confidence == pytest.approx(
        q.shipments[0].on_time_probability * q.shipments[1].on_time_probability, abs=1e-3)
    assert q.confidence == pytest.approx(q.stock_confidence * q.delivery_confidence, abs=1e-3)
    assert q.transit_days == max(s.transit_days for s in q.shipments)
    assert q.node_id == sorted(q.shipments, key=lambda s: (-s.quantity, s.node_id))[0].node_id


def test_insufficient_stock_reports_what_is_available():
    with pytest.raises(PromiseError) as exc:
        svc({("ITEM-001", "DC-BLR"): 5, ("ITEM-001", "DC-HYD"): 4}).quote(req(qty=10))
    assert exc.value.status == 409 and exc.value.available == 9


def test_unserved_pincode_is_rejected():
    with pytest.raises(PromiseError) as exc:
        svc({("ITEM-001", "DC-BLR"): 500}).quote(req(pin="900001"))
    assert exc.value.status == 422


def test_forecast_outage_degrades_instead_of_failing():
    fc = FakeForecast(error=UpstreamError("down"))
    q = svc({("ITEM-001", "DC-BLR"): 500}, fc).quote(req())
    assert q.degraded is True
    assert q.stock_confidence == 0.9 and q.confidence == pytest.approx(0.9 * 0.98, abs=1e-3)
    assert "forecast unavailable" in q.reason


def test_short_forecast_also_degrades():
    q = svc({("ITEM-001", "DC-BLR"): 500}, FakeForecast(short=True)).quote(req(at=MON_3PM))
    assert q.degraded is True


def test_inventory_outage_is_a_502():
    with pytest.raises(PromiseError) as exc:
        svc({}, error=UpstreamError("refused")).quote(req())
    assert exc.value.status == 502


def test_every_quote_stays_within_bounds():
    stock = {("ITEM-001", n): s for n, s in
             [("DC-BLR", 30), ("DC-DEL", 60), ("DC-HYD", 45), ("DC-KOL", 10), ("DC-MUM", 80)]}
    for pin in ("560001", "110001", "400001", "700001"):
        for qty in (1, 10, 40, 150):
            try:
                q = svc(stock).quote(req(qty=qty, pin=pin))
            except PromiseError:
                continue
            assert 0.0 <= q.confidence <= 1.0
            assert q.promise_date > q.ship_date >= date(2026, 11, 30)
            assert sum(s.quantity for s in q.shipments) == qty


def test_quote_with_comfortable_stock_is_not_at_risk_or_rerouted():
    q = svc({("ITEM-001", "DC-BLR"): 500}).quote(req())
    assert q.at_risk is False and q.rerouted is False


def test_very_low_confidence_is_flagged_at_risk():
    q = svc({("ITEM-001", "DC-BLR"): 12}).quote(req(qty=10))
    assert q.at_risk is True and "at risk" in q.reason


def test_routes_away_from_a_dc_that_will_sell_out():
    stock = {("ITEM-001", "DC-BLR"): 55, ("ITEM-001", "DC-HYD"): 500}
    fc = FakeForecast(daily=50.0, spread=5.0)
    plain = PromiseService(FakeInventory(stock), fc, reroute_on_risk=False).quote(req())
    smart = PromiseService(FakeInventory(stock), fc, reroute_on_risk=True).quote(req())
    assert plain.node_id == "DC-BLR" and plain.rerouted is False
    assert smart.node_id == "DC-HYD" and smart.rerouted is True
    assert smart.confidence > plain.confidence + 0.3
    assert "routed away" in smart.reason


def test_no_rerouting_when_other_dcs_cannot_cover_the_order():
    q = svc({("ITEM-001", "DC-BLR"): 55}, FakeForecast(daily=50.0, spread=5.0)).quote(req())
    assert q.node_id == "DC-BLR" and q.rerouted is False


def test_rerouting_never_changes_the_quantity_served():
    stock = {("ITEM-001", "DC-BLR"): 55, ("ITEM-001", "DC-HYD"): 500}
    q = svc(stock, FakeForecast(daily=50.0, spread=5.0)).quote(req(qty=10))
    assert sum(s.quantity for s in q.shipments) == 10


def test_rerouting_is_skipped_when_the_forecast_is_down():
    stock = {("ITEM-001", "DC-BLR"): 55, ("ITEM-001", "DC-HYD"): 500}
    q = svc(stock, FakeForecast(error=UpstreamError("down"))).quote(req())
    assert q.node_id == "DC-BLR" and q.rerouted is False and q.degraded is True
