from datetime import date, datetime, timezone

import pytest
from pydantic import ValidationError

from flowiq_common import (
    Allocation, AllocationLine, AllocationRequest, AllocationResult, DemandEvent,
    EventType, ForecastPoint, ForecastRequest, ForecastResponse, FulfilmentMode,
    InventorySnapshot, NodeType, PromiseRequest, ReplenishmentRecommendation,
)

NOW = datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc)


def point(d, p10=1, p50=2, p90=3):
    return ForecastPoint(target_date=d, p10=p10, p50=p50, p90=p90)


def test_demand_event_valid_and_generated_id():
    e = DemandEvent(event_type=EventType.ORDER_PLACED, item_id="ITEM-001", region="south", ts=NOW)
    assert e.event_id.startswith("evt_")
    assert e.quantity == 1


def test_naive_datetime_rejected():
    with pytest.raises(ValidationError):
        DemandEvent(event_type=EventType.SEARCH, item_id="ITEM-001", region="south",
                    ts=datetime(2026, 11, 27, 12, 0))


def test_extra_field_forbidden():
    with pytest.raises(ValidationError):
        DemandEvent(event_type=EventType.SEARCH, item_id="ITEM-001", region="south",
                    ts=NOW, surprise=1)


def test_lowercase_item_id_rejected():
    with pytest.raises(ValidationError):
        DemandEvent(event_type=EventType.SEARCH, item_id="item-001", region="south", ts=NOW)


def test_inventory_reserved_cannot_exceed_on_hand():
    with pytest.raises(ValidationError):
        InventorySnapshot(item_id="ITEM-001", node_id="DC-BLR", node_type=NodeType.DC,
                          on_hand=5, reserved=6, ts=NOW)


def test_inventory_available():
    s = InventorySnapshot(item_id="ITEM-001", node_id="DC-BLR", node_type=NodeType.DC,
                          on_hand=10, reserved=4, ts=NOW)
    assert s.available == 6


def test_forecast_quantiles_must_be_ordered():
    with pytest.raises(ValidationError):
        point(date(2026, 11, 28), p10=5, p50=2, p90=3)


def test_forecast_dates_must_increase():
    with pytest.raises(ValidationError):
        ForecastResponse(item_id="ITEM-001", node_id="DC-BLR", model_version="v1",
                         points=[point(date(2026, 11, 29)), point(date(2026, 11, 28))])


@pytest.mark.parametrize("h", [0, 29])
def test_forecast_horizon_bounds(h):
    with pytest.raises(ValidationError):
        ForecastRequest(item_id="ITEM-001", node_id="DC-BLR", horizon_days=h)


def test_forecast_json_roundtrip():
    r = ForecastResponse(item_id="ITEM-001", node_id="DC-BLR", model_version="v1",
                         points=[point(date(2026, 11, 28)), point(date(2026, 11, 29))])
    assert ForecastResponse.model_validate_json(r.model_dump_json()) == r


def test_reorder_point_must_cover_safety_stock():
    with pytest.raises(ValidationError):
        ReplenishmentRecommendation(item_id="ITEM-001", node_id="DC-BLR", service_level=0.95,
                                    safety_stock=20, reorder_point=10, order_qty=50, reason="x")


def test_allocation_request_rejects_duplicate_items():
    with pytest.raises(ValidationError):
        AllocationRequest(order_id="o1", destination_region="south",
                          lines=[AllocationLine(item_id="ITEM-001", quantity=1),
                                 AllocationLine(item_id="ITEM-001", quantity=2)])


def test_allocation_result_is_split():
    split = AllocationResult(order_id="o1", allocations=[
        Allocation(item_id="ITEM-001", node_id="DC-BLR", quantity=1),
        Allocation(item_id="ITEM-002", node_id="ST-0042", quantity=1)])
    single = AllocationResult(order_id="o2", allocations=[
        Allocation(item_id="ITEM-001", node_id="DC-BLR", quantity=1)])
    assert split.is_split and not single.is_split


def test_promise_request_pincode_must_be_six_digits():
    with pytest.raises(ValidationError):
        PromiseRequest(item_id="ITEM-001", quantity=1, destination_pincode="5600")
    ok = PromiseRequest(item_id="ITEM-001", quantity=1, destination_pincode="560100")
    assert ok.destination_pincode == "560100"


def test_node_id_is_optional_and_validated():
    ok = DemandEvent(event_type=EventType.SEARCH, item_id="ITEM-001", region="south", ts=NOW)
    assert ok.node_id is None
    with_node = DemandEvent(event_type=EventType.SEARCH, item_id="ITEM-001", region="south",
                            node_id="DC-BLR", ts=NOW)
    assert with_node.node_id == "DC-BLR"
    with pytest.raises(ValidationError):
        DemandEvent(event_type=EventType.SEARCH, item_id="ITEM-001", region="south",
                    node_id="dc-blr", ts=NOW)
