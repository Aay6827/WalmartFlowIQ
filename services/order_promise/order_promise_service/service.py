"""Order-promise domain service: a read-only quote for one item at checkout.

The quote reuses the allocation planner on the latest inventory snapshot, then turns the
plan into a delivery date and a confidence. Confidence is P(stock still available when the
order is picked) times P(each shipment arrives on its promised day). Stock risk comes from
the forecast: demand between the snapshot and dispatch is what can eat the spare stock,
including orders that have not yet reached the allocation ledger. The quote does not
reserve anything and does not read the allocation ledger.
"""
from __future__ import annotations

import math
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from math import prod

from allocation_service.allocator import DEFAULT_NETWORK, NetworkModel, allocate_order
from flowiq_common import FulfilmentMode, PromiseRequest
from flowiq_common.network import NODE_REGION

from . import engine
from .clients import ForecastClient, InventoryClient, UpstreamError, UpstreamRejected
from .models import PromiseQuote, ShipmentQuote
from .regions import pincode_region


class PromiseError(Exception):
    def __init__(self, status: int, detail: str, available: int | None = None) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail
        self.available = available


AT_RISK_BELOW = 0.50  # a quote under this confidence is flagged so checkout can say so


class PromiseService:
    """reroute_on_risk: plan on stock net of expected demand, so a DC that is about to sell
    out is only used when no other combination can cover the order."""

    def __init__(self, inventory: InventoryClient, forecast: ForecastClient,
                 network: NetworkModel = DEFAULT_NETWORK, reroute_on_risk: bool = True) -> None:
        self._inventory = inventory
        self._forecast = forecast
        self._network = network
        self._reroute = reroute_on_risk
        self._nodes = sorted(NODE_REGION)

    def _availability(self, item_id: str, snapshot_day) -> dict[tuple[str, str], int]:
        out: dict[tuple[str, str], int] = {}
        for node in self._nodes:
            try:
                snap = self._inventory.latest(item_id, node, snapshot_day)
            except UpstreamRejected as exc:
                raise PromiseError(422, f"inventory rejected the request: {exc.detail}")
            except UpstreamError as exc:
                raise PromiseError(502, f"inventory unavailable: {exc}")
            out[(item_id, node)] = 0 if snap is None else max(int(snap["available"]), 0)
        return out

    def _demand_ahead(self, item_id: str, node: str, first_day, days: int):
        """(mean, sigma) of demand until dispatch, or None when the forecast is unusable.

        The forecast service's first point is its as_of day itself, so first_day is the order
        day: the points then cover the order day up to the dispatch day.
        """
        try:
            payload = self._forecast.forecast(item_id, node, first_day, days)
        except (UpstreamError, UpstreamRejected):
            return None
        points = payload.get("points", [])[:days]
        if len(points) < days:
            return None
        return engine.demand_until_dispatch(points)

    def quote(self, req: PromiseRequest) -> PromiseQuote:
        region = pincode_region(req.destination_pincode)
        if region is None:
            raise PromiseError(422, f"pincode {req.destination_pincode} is outside the "
                                    "delivery network")

        today = engine.order_date(req.requested_at)
        snapshot_day = today - timedelta(days=1)
        availability = self._availability(req.item_id, snapshot_day)
        total = sum(availability.values())
        if total < req.quantity:
            raise PromiseError(409, f"insufficient stock: {total} available, "
                                    f"{req.quantity} requested", available=total)

        dispatch = engine.ship_date(req.requested_at)
        days_ahead = min((dispatch - today).days + 1, 28)

        # Forecast every DC that holds stock; they are independent calls.
        stocked = [n for n in self._nodes if availability[(req.item_id, n)] > 0]
        with ThreadPoolExecutor(max_workers=max(len(stocked), 1)) as pool:
            demand = dict(zip(stocked, pool.map(
                lambda n: self._demand_ahead(req.item_id, n, today, days_ahead), stocked)))

        lines = [(req.item_id, req.quantity)]
        plain = allocate_order("promise", region, lines, availability, self._nodes, self._network)
        decision, rerouted = plain, False
        if self._reroute:
            net = {k: max(v - (math.ceil(demand[k[1]][0]) if demand.get(k[1]) else 0), 0)
                   for k, v in availability.items()}
            if sum(net.values()) >= req.quantity:
                adjusted = allocate_order("promise", region, lines, net, self._nodes,
                                          self._network)
                rerouted = adjusted.nodes_used != plain.nodes_used
                decision = adjusted
        degraded = any(demand.get(a[1]) is None for a in decision.allocations)

        shipments: list[ShipmentQuote] = []
        for _item, node, qty in decision.allocations:
            if degraded:
                p_stock = engine.fallback_stock_probability(availability[(req.item_id, node)], qty)
            else:
                mean, sigma = demand[node]
                p_stock = engine.stock_probability(availability[(req.item_id, node)], qty,
                                                   mean, sigma)
            transit = self._network.transit_days(node, region)
            shipments.append(ShipmentQuote(
                node_id=node, quantity=qty, transit_days=transit,
                ship_cost=self._network.ship_cost(node, region),
                stock_confidence=round(p_stock, 4),
                on_time_probability=engine.on_time_probability(transit)))

        stock_conf = prod(s.stock_confidence for s in shipments)
        delivery_conf = prod(s.on_time_probability for s in shipments)
        confidence = stock_conf * delivery_conf
        at_risk = confidence < AT_RISK_BELOW
        transit_days = max(s.transit_days for s in shipments)
        buffer_days = 1 if confidence < engine.LOW_CONFIDENCE else 0
        promise_date = dispatch + timedelta(days=transit_days + buffer_days)
        primary = sorted(shipments, key=lambda s: (-s.quantity, s.node_id))[0]
        cost = (sum(s.ship_cost for s in shipments)
                + self._network.unit_handling * req.quantity)

        parts = [f"ships {dispatch.isoformat()} from "
                 + ", ".join(f"{s.node_id} x{s.quantity}" for s in shipments)
                 + f", {transit_days}d transit"]
        if rerouted:
            parts.append("routed away from DCs whose stock is expected to sell out first")
        if at_risk:
            parts.append(f"at risk: confidence below {AT_RISK_BELOW:.0%}")
        if buffer_days:
            parts.append("one buffer day added because confidence is below "
                         f"{engine.LOW_CONFIDENCE:.0%}")
        if degraded:
            parts.append("forecast unavailable, stock risk estimated from the snapshot only")
        return PromiseQuote(
            promise_date=promise_date, mode=FulfilmentMode.SHIP_FROM_DC,
            node_id=primary.node_id, cost_to_serve=round(cost, 2),
            confidence=round(confidence, 4), item_id=req.item_id, quantity=req.quantity,
            destination_region=region, ship_date=dispatch, transit_days=transit_days,
            buffer_days=buffer_days, stock_confidence=round(stock_conf, 4),
            delivery_confidence=round(delivery_conf, 4), shipments=shipments,
            degraded=degraded, at_risk=at_risk, rerouted=rerouted,
            reason="; ".join(parts))
