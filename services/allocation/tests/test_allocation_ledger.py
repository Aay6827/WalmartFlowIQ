from datetime import date

from allocation_service.ledger import Ledger

D1, D2 = date(2026, 11, 28), date(2026, 11, 29)


def test_commit_then_get_and_reserved_totals():
    ledger = Ledger()
    assert ledger.commit("o1", D1, "fp1", '{"x": 1}',
                         [("ITEM-001", "DC-BLR", 5), ("ITEM-002", "DC-HYD", 3)]) is True
    assert ledger.get("o1") == {"as_of": D1.isoformat(), "fingerprint": "fp1", "decision": '{"x": 1}'}
    assert ledger.reserved(D1, ["ITEM-001", "ITEM-002"]) == {
        ("ITEM-001", "DC-BLR"): 5, ("ITEM-002", "DC-HYD"): 3}


def test_duplicate_order_id_is_rejected_without_double_reserving():
    ledger = Ledger()
    assert ledger.commit("o1", D1, "fp1", "{}", [("ITEM-001", "DC-BLR", 5)]) is True
    assert ledger.commit("o1", D1, "fp1", "{}", [("ITEM-001", "DC-BLR", 5)]) is False
    assert ledger.reserved(D1, ["ITEM-001"]) == {("ITEM-001", "DC-BLR"): 5}


def test_reserved_units_are_scoped_to_the_order_day():
    ledger = Ledger()
    ledger.commit("o1", D1, "fp1", "{}", [("ITEM-001", "DC-BLR", 5)])
    assert ledger.reserved(D2, ["ITEM-001"]) == {}


def test_release_removes_the_order_and_its_reservations():
    ledger = Ledger()
    ledger.commit("o1", D1, "fp1", "{}", [("ITEM-001", "DC-BLR", 5)])
    assert ledger.release("o1") is True
    assert ledger.get("o1") is None and ledger.reserved(D1, ["ITEM-001"]) == {}
    assert ledger.release("o1") is False
