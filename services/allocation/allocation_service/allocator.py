"""Order allocation planner: which DC ships each line, minimising cost, shipments and delay.

For every subset of DCs that can cover the order, lines are filled cheapest-to-ship first
and the plan is costed as shipping + handling + a delay penalty on the slowest shipment.
The cheapest plan wins; ties go to fewer shipments, then to the lexicographically first DCs.
"""
from __future__ import annotations

from dataclasses import dataclass
from itertools import combinations
from typing import Callable, Sequence

from flowiq_common.network import SHIP_COST, TRANSIT_DAYS, UNIT_HANDLING_COST

Availability = dict[tuple[str, str], int]  # (item_id, node_id) -> units available
Line = tuple[str, int]


@dataclass(frozen=True)
class NetworkModel:
    ship_cost: Callable[[str, str], float]
    transit_days: Callable[[str, str], int]
    unit_handling: float = UNIT_HANDLING_COST
    delay_penalty_per_day: float = 15.0


DEFAULT_NETWORK = NetworkModel(
    ship_cost=lambda node, region: SHIP_COST[node][region],
    transit_days=lambda node, region: TRANSIT_DAYS[node][region],
)


@dataclass(frozen=True)
class Decision:
    order_id: str
    destination_region: str
    allocations: tuple[tuple[str, str, int], ...]  # (item_id, node_id, quantity)
    unfulfilled: tuple[Line, ...]
    nodes_used: tuple[str, ...]
    cost: float
    max_transit_days: int


def _assign(targets: Sequence[Line], subset: Sequence[str], availability: Availability,
            region: str, network: NetworkModel):
    ordered = sorted(subset, key=lambda n: (network.ship_cost(n, region), n))
    allocations: list[tuple[str, str, int]] = []
    used: set[str] = set()
    units = 0
    for item, target in targets:
        remaining = target
        for node in ordered:
            take = min(availability.get((item, node), 0), remaining)
            if take > 0:
                allocations.append((item, node, take))
                used.add(node)
                units += take
                remaining -= take
            if remaining == 0:
                break
    return allocations, used, units


def allocate_order(order_id: str, region: str, lines: Sequence[Line], availability: Availability,
                   nodes: Sequence[str], network: NetworkModel = DEFAULT_NETWORK) -> Decision:
    nodes = sorted(nodes)
    targets: list[Line] = []
    unfulfilled: list[Line] = []
    for item, qty in lines:
        total = sum(availability.get((item, n), 0) for n in nodes)
        take = min(qty, total)
        if take > 0:
            targets.append((item, take))
        if qty > take:
            unfulfilled.append((item, qty - take))
    if not targets:
        return Decision(order_id, region, (), tuple(unfulfilled), (), 0.0, 0)

    best_key, best = None, None
    for size in range(1, len(nodes) + 1):
        for subset in combinations(nodes, size):
            if any(sum(availability.get((item, n), 0) for n in subset) < t for item, t in targets):
                continue
            allocations, used, units = _assign(targets, subset, availability, region, network)
            cost = (sum(network.ship_cost(n, region) for n in used)
                    + network.unit_handling * units
                    + network.delay_penalty_per_day
                    * max(network.transit_days(n, region) for n in used))
            used_sorted = tuple(sorted(used))
            key = (round(cost, 6), len(used_sorted), used_sorted)
            if best_key is None or key < best_key:
                best_key, best = key, (allocations, used_sorted, cost)

    allocations, used_sorted, cost = best
    max_transit = max(network.transit_days(n, region) for n in used_sorted)
    return Decision(order_id, region, tuple(allocations), tuple(unfulfilled), used_sorted,
                    round(cost, 2), max_transit)


def allocate_orders(orders: Sequence[tuple[str, str, Sequence[Line]]], availability: Availability,
                    nodes: Sequence[str], network: NetworkModel = DEFAULT_NETWORK) -> list[Decision]:
    """Allocate orders in sequence on a working copy so later orders see earlier ones."""
    working = dict(availability)
    decisions = []
    for order_id, region, lines in orders:
        decision = allocate_order(order_id, region, lines, working, nodes, network)
        for item, node, qty in decision.allocations:
            working[(item, node)] -= qty
        decisions.append(decision)
    return decisions
