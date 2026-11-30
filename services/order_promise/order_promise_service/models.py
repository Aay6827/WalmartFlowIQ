from __future__ import annotations

from datetime import date

from pydantic import Field

from flowiq_common import PromiseResponse
from flowiq_common.models import FlowModel


class ShipmentQuote(FlowModel):
    node_id: str
    quantity: int = Field(gt=0)
    transit_days: int = Field(ge=1)
    ship_cost: float = Field(ge=0)
    stock_confidence: float = Field(ge=0, le=1)
    on_time_probability: float = Field(ge=0, le=1)


class PromiseQuote(PromiseResponse):
    item_id: str
    quantity: int
    destination_region: str
    ship_date: date
    transit_days: int
    buffer_days: int = Field(ge=0)
    stock_confidence: float = Field(ge=0, le=1)
    delivery_confidence: float = Field(ge=0, le=1)
    shipments: list[ShipmentQuote]
    degraded: bool
    at_risk: bool
    rerouted: bool
    reason: str
