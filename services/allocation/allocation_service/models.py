"""API models for the allocation service."""
from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

from flowiq_common import AllocationRequest, AllocationResult


class AllocationDecision(AllocationResult):
    destination_region: str
    status: Literal["full", "partial", "none"]
    split: bool
    shipments: int
    estimated_cost: float
    max_transit_days: int
    reason: str
    replayed: bool = False


class BatchAllocateRequest(BaseModel):
    as_of: date
    orders: list[AllocationRequest] = Field(min_length=1, max_length=500)


class BatchSummary(BaseModel):
    full: int
    partial: int
    none: int
    split_orders: int
    units: int
    total_cost: float
    replayed: int


class BatchAllocateResponse(BaseModel):
    as_of: date
    decisions: list[AllocationDecision]
    summary: BatchSummary
