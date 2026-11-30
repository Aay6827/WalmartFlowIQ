import threading
from datetime import date

import pytest

from allocation_service.clients import UpstreamError
from allocation_service.ledger import Ledger
from allocation_service.service import AllocationError, AllocationService, IdempotencyConflict
from flowiq_common import AllocationLine, AllocationRequest

D1, D2 = date(2026, 11, 28), date(2026, 11, 29)


class FakeInventory:
    def __init__(self, stock=None, error=None):
        self.stock, self.error = stock or {}, error

    def latest(self, item_id, node_id, as_of):
        if self.error:
            raise self.error
        qty = self.stock.get((item_id, node_id))
        return None if qty is None else {"available": qty}


def req(order_id, qty, item="ITEM-001", region="south"):
    return AllocationRequest(order_id=order_id, destination_region=region,
                             lines=[AllocationLine(item_id=item, quantity=qty)])


def make(stock, error=None):
    ledger = Ledger()
    return AllocationService(FakeInventory(stock, error), ledger), ledger


def test_allocation_reserves_stock_in_the_ledger():
    service, ledger = make({("ITEM-001", "DC-BLR"): 50})
    d = service.allocate(req("o1", 12), D1)
    assert d.status == "full" and d.replayed is False
    assert ledger.reserved(D1, ["ITEM-001"]) == {("ITEM-001", "DC-BLR"): 12}


def test_later_orders_see_earlier_reservations_across_separate_calls():
    service, _ = make({("ITEM-001", "DC-BLR"): 10, ("ITEM-001", "DC-HYD"): 10})
    d1, d2, d3 = (service.allocate(req(f"o{i}", q), D1) for i, q in ((1, 10), (2, 10), (3, 5)))
    assert [a.node_id for a in d1.allocations] == ["DC-BLR"]
    assert [a.node_id for a in d2.allocations] == ["DC-HYD"]
    assert d3.status == "none" and d3.unfulfilled[0].quantity == 5


def test_replaying_an_order_returns_the_stored_decision_without_consuming_stock():
    service, ledger = make({("ITEM-001", "DC-BLR"): 20})
    first = service.allocate(req("o1", 10), D1)
    second = service.allocate(req("o1", 10), D1)
    assert first.replayed is False and second.replayed is True
    assert second.allocations == first.allocations
    assert ledger.reserved(D1, ["ITEM-001"]) == {("ITEM-001", "DC-BLR"): 10}
    assert service.allocate(req("o2", 10), D1).status == "full"


def test_reusing_an_order_id_with_different_content_is_a_conflict():
    service, _ = make({("ITEM-001", "DC-BLR"): 50})
    service.allocate(req("o1", 10), D1)
    with pytest.raises(IdempotencyConflict):
        service.allocate(req("o1", 11), D1)


def test_releasing_an_order_returns_its_stock():
    service, _ = make({("ITEM-001", "DC-BLR"): 10})
    assert service.allocate(req("o1", 10), D1).status == "full"
    assert service.allocate(req("o2", 10), D1).status == "none"
    assert service.release("o1") is True
    assert service.allocate(req("o3", 10), D1).status == "full"
    assert service.release("nope") is False


def test_reservations_only_apply_to_their_own_order_day():
    service, _ = make({("ITEM-001", "DC-BLR"): 10})
    assert service.allocate(req("o1", 10), D1).status == "full"
    assert service.allocate(req("o2", 10), D2).status == "full"


def test_concurrent_orders_never_oversell():
    service, ledger = make({("ITEM-001", "DC-BLR"): 20})
    results = []

    def worker(i):
        results.append(service.allocate(req(f"o{i}", 3), D1))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    allocated = sum(a.quantity for d in results for a in d.allocations)
    assert len(results) == 16 and allocated == 20
    assert ledger.reserved(D1, ["ITEM-001"]) == {("ITEM-001", "DC-BLR"): 20}


def test_inventory_outage_raises_and_writes_nothing():
    service, ledger = make({}, error=UpstreamError("down"))
    with pytest.raises(AllocationError) as exc:
        service.allocate(req("o1", 5), D1)
    assert exc.value.status == 502
    assert service.get("o1") is None and ledger.reserved(D1, ["ITEM-001"]) == {}


def test_partial_fulfilment_is_recorded_with_its_shortfall():
    service, ledger = make({("ITEM-001", "DC-BLR"): 6})
    d = service.allocate(req("o1", 10), D1)
    assert d.status == "partial" and d.allocations[0].quantity == 6
    assert d.unfulfilled[0].quantity == 4
    assert ledger.reserved(D1, ["ITEM-001"]) == {("ITEM-001", "DC-BLR"): 6}
