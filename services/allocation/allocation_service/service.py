"""Allocation domain service: availability = inventory snapshot - ledger reservations."""
from __future__ import annotations

import hashlib
import json
import threading
from datetime import date, timedelta
from typing import Sequence

from flowiq_common import Allocation, AllocationLine, AllocationRequest
from flowiq_common.network import NODE_REGION

from .allocator import DEFAULT_NETWORK, Decision, NetworkModel, allocate_order
from .clients import InventoryClient, UpstreamError, UpstreamRejected
from .ledger import Ledger
from .models import AllocationDecision


class AllocationError(Exception):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


class IdempotencyConflict(Exception):
    """The order_id was already used with different content."""


def _fingerprint(order: AllocationRequest) -> str:
    payload = {"region": order.destination_region,
               "lines": sorted((line.item_id, line.quantity) for line in order.lines)}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


class AllocationService:
    def __init__(self, inventory: InventoryClient, ledger: Ledger,
                 network: NetworkModel = DEFAULT_NETWORK) -> None:
        self._inventory = inventory
        self._ledger = ledger
        self._network = network
        self._nodes = sorted(NODE_REGION)
        self._lock = threading.RLock()

    def _availability(self, order: AllocationRequest, as_of: date) -> dict[tuple[str, str], int]:
        items = [line.item_id for line in order.lines]
        reserved = self._ledger.reserved(as_of, items)
        availability: dict[tuple[str, str], int] = {}
        for item in items:
            for node in self._nodes:
                try:
                    snap = self._inventory.latest(item, node, as_of - timedelta(days=1))
                except UpstreamRejected as exc:
                    raise AllocationError(422, f"inventory rejected the request: {exc.detail}")
                except UpstreamError as exc:
                    raise AllocationError(502, f"inventory unavailable: {exc}")
                available = 0 if snap is None else int(snap["available"])
                availability[(item, node)] = max(available - reserved.get((item, node), 0), 0)
        return availability

    @staticmethod
    def _to_model(order: AllocationRequest, d: Decision) -> AllocationDecision:
        if not d.allocations:
            status = "none"
        else:
            status = "partial" if d.unfulfilled else "full"
        shipments = len(d.nodes_used)
        if status == "none":
            reason = "no available stock for any line"
        else:
            how = "1 shipment" if shipments == 1 else f"{shipments} shipments"
            reason = (f"{how} from {', '.join(d.nodes_used)}, estimated cost {d.cost:.0f}, "
                      f"up to {d.max_transit_days}d transit")
            if status == "partial":
                short = ", ".join(f"{item} x{qty}" for item, qty in d.unfulfilled)
                reason += f"; short on {short}"
        return AllocationDecision(
            order_id=order.order_id,
            allocations=[Allocation(item_id=i, node_id=n, quantity=q) for i, n, q in d.allocations],
            unfulfilled=[AllocationLine(item_id=i, quantity=q) for i, q in d.unfulfilled],
            destination_region=order.destination_region, status=status, split=shipments > 1,
            shipments=shipments, estimated_cost=d.cost, max_transit_days=d.max_transit_days,
            reason=reason)

    def allocate(self, order: AllocationRequest, as_of: date) -> AllocationDecision:
        fingerprint = _fingerprint(order)
        with self._lock:
            existing = self._ledger.get(order.order_id)
            if existing is not None:
                if existing["fingerprint"] != fingerprint:
                    raise IdempotencyConflict(order.order_id)
                stored = AllocationDecision.model_validate_json(existing["decision"])
                return stored.model_copy(update={"replayed": True})

            availability = self._availability(order, as_of)
            decision = allocate_order(
                order.order_id, order.destination_region,
                [(line.item_id, line.quantity) for line in order.lines],
                availability, self._nodes, self._network)
            model = self._to_model(order, decision)
            self._ledger.commit(order.order_id, as_of, fingerprint, model.model_dump_json(),
                                decision.allocations)
            return model

    def allocate_batch(self, orders: Sequence[AllocationRequest],
                       as_of: date) -> list[AllocationDecision]:
        with self._lock:
            return [self.allocate(order, as_of) for order in orders]

    def get(self, order_id: str) -> AllocationDecision | None:
        row = self._ledger.get(order_id)
        if row is None:
            return None
        return AllocationDecision.model_validate_json(row["decision"])

    def release(self, order_id: str) -> bool:
        with self._lock:
            return self._ledger.release(order_id)
