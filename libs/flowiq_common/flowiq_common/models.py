"""Shared contracts for WalmartFlowIQ services (Pydantic v2)."""
from __future__ import annotations

from datetime import date, datetime, timezone
from enum import Enum
from typing import Annotated
from uuid import uuid4

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex[:12]}"


ItemId = Annotated[str, Field(min_length=1, max_length=40, pattern=r"^[A-Z0-9\-]+$")]
NodeId = Annotated[str, Field(min_length=1, max_length=40, pattern=r"^[A-Z0-9\-]+$")]


class FlowModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class EventType(str, Enum):
    SEARCH = "search"
    ADD_TO_CART = "add_to_cart"
    ORDER_PLACED = "order_placed"
    ORDER_CANCELLED = "order_cancelled"


class NodeType(str, Enum):
    DC = "dc"
    FC = "fc"
    STORE = "store"


class FulfilmentMode(str, Enum):
    SHIP_FROM_DC = "ship_from_dc"
    SHIP_FROM_STORE = "ship_from_store"
    PICKUP = "pickup"


class DemandEvent(FlowModel):
    event_id: str = Field(default_factory=lambda: new_id("evt"))
    event_type: EventType
    item_id: ItemId
    region: str = Field(min_length=2, max_length=40)
    node_id: NodeId | None = None
    ts: AwareDatetime
    quantity: int = Field(default=1, ge=1, le=1000)


class InventorySnapshot(FlowModel):
    item_id: ItemId
    node_id: NodeId
    node_type: NodeType
    on_hand: int = Field(ge=0)
    in_transit: int = Field(default=0, ge=0)
    reserved: int = Field(default=0, ge=0)
    ts: AwareDatetime

    @model_validator(mode="after")
    def _reserved_within_on_hand(self) -> "InventorySnapshot":
        if self.reserved > self.on_hand:
            raise ValueError("reserved cannot exceed on_hand")
        return self

    @property
    def available(self) -> int:
        return self.on_hand - self.reserved


class ForecastRequest(FlowModel):
    item_id: ItemId
    node_id: NodeId
    horizon_days: int = Field(default=14, ge=1, le=28)


class ForecastPoint(FlowModel):
    target_date: date
    p10: float = Field(ge=0)
    p50: float = Field(ge=0)
    p90: float = Field(ge=0)

    @model_validator(mode="after")
    def _quantiles_ordered(self) -> "ForecastPoint":
        if not (self.p10 <= self.p50 <= self.p90):
            raise ValueError("quantiles must satisfy p10 <= p50 <= p90")
        return self


class ForecastResponse(FlowModel):
    item_id: ItemId
    node_id: NodeId
    model_version: str = Field(min_length=1)
    generated_at: AwareDatetime = Field(default_factory=utcnow)
    points: list[ForecastPoint] = Field(min_length=1)

    @model_validator(mode="after")
    def _dates_increasing(self) -> "ForecastResponse":
        dates = [p.target_date for p in self.points]
        if any(b <= a for a, b in zip(dates, dates[1:])):
            raise ValueError("forecast dates must be strictly increasing")
        return self


class ReplenishmentRecommendation(FlowModel):
    item_id: ItemId
    node_id: NodeId
    service_level: float = Field(gt=0, lt=1)
    safety_stock: int = Field(ge=0)
    reorder_point: int = Field(ge=0)
    order_qty: int = Field(ge=0)
    reason: str = Field(min_length=1)

    @model_validator(mode="after")
    def _rop_covers_safety_stock(self) -> "ReplenishmentRecommendation":
        if self.reorder_point < self.safety_stock:
            raise ValueError("reorder_point must be >= safety_stock")
        return self


class AllocationLine(FlowModel):
    item_id: ItemId
    quantity: int = Field(gt=0, le=1000)


class AllocationRequest(FlowModel):
    order_id: str = Field(min_length=1)
    destination_region: str = Field(min_length=2, max_length=40)
    lines: list[AllocationLine] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique_items(self) -> "AllocationRequest":
        ids = [line.item_id for line in self.lines]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate item_id in lines")
        return self


class Allocation(FlowModel):
    item_id: ItemId
    node_id: NodeId
    quantity: int = Field(gt=0)


class AllocationResult(FlowModel):
    order_id: str
    allocations: list[Allocation]
    unfulfilled: list[AllocationLine] = Field(default_factory=list)

    @property
    def is_split(self) -> bool:
        return len({a.node_id for a in self.allocations}) > 1


class PromiseRequest(FlowModel):
    item_id: ItemId
    quantity: int = Field(gt=0, le=1000)
    destination_pincode: str = Field(pattern=r"^\d{6}$")
    requested_at: AwareDatetime = Field(default_factory=utcnow)


class PromiseResponse(FlowModel):
    promise_date: date
    mode: FulfilmentMode
    node_id: NodeId
    cost_to_serve: float = Field(ge=0)
    confidence: float = Field(ge=0, le=1)