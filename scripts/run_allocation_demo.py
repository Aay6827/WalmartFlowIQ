"""Replay synthetic customer orders through the allocation service and compare with a baseline.

The baseline drains the cheapest-to-ship DCs line by line and ignores consolidation. Both
use the same cost model (shipping + handling + 15/day delay penalty on the slowest shipment).
Use a fresh --as-of day for each run: reservations are scoped to the order day.
"""
import argparse
import json
import random
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

import httpx

from flowiq_common.network import (
    NODE_REGION, REGIONS, SHIP_COST, TRANSIT_DAYS, UNIT_HANDLING_COST,
)

DELAY_PENALTY = 15.0  # keep in sync with the service's NetworkModel default


def make_orders(items, n, seed, run_id):
    rng = random.Random(seed)
    orders = []
    for i in range(n):
        region = rng.choices(REGIONS, weights=[3, 3, 3, 2])[0]
        chosen = rng.sample(items, rng.randint(1, 4))
        orders.append({"order_id": f"{run_id}-{i:04d}", "destination_region": region,
                       "lines": [{"item_id": it, "quantity": rng.randint(1, 8)} for it in chosen]})
    return orders


def baseline(orders, availability):
    working = dict(availability)
    shipments = split_orders = 0
    cost = 0.0
    for o in orders:
        region = o["destination_region"]
        used, units = set(), 0
        for line in o["lines"]:
            remaining = line["quantity"]
            for node in sorted(NODE_REGION, key=lambda n: (SHIP_COST[n][region], n)):
                take = min(working.get((line["item_id"], node), 0), remaining)
                if take > 0:
                    working[(line["item_id"], node)] -= take
                    used.add(node)
                    units += take
                    remaining -= take
                if remaining == 0:
                    break
        if used:
            shipments += len(used)
            split_orders += len(used) > 1
            cost += (sum(SHIP_COST[n][region] for n in used) + UNIT_HANDLING_COST * units
                     + DELAY_PENALTY * max(TRANSIT_DAYS[n][region] for n in used))
    return shipments, split_orders, cost


def pct(base, new):
    return 0.0 if base == 0 else 100.0 * (base - new) / base


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--url", default="http://127.0.0.1:34004")
    p.add_argument("--ingest", default="http://127.0.0.1:34000")
    p.add_argument("--catalog", default="data/synth/catalog.json")
    p.add_argument("--as-of", default="2026-11-28")
    p.add_argument("--orders", type=int, default=300)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--run-id", default="demo")
    a = p.parse_args()

    items = [i["item_id"] for i in json.loads(Path(a.catalog).read_text(encoding="utf-8"))]
    orders = make_orders(items, a.orders, a.seed, a.run_id)
    snapshot_day = (date.fromisoformat(a.as_of) - timedelta(days=1)).isoformat()

    availability = {}
    with httpx.Client(base_url=a.ingest, timeout=30) as ingest:
        for item in items:
            for node in NODE_REGION:
                r = ingest.get("/v1/inventory/latest",
                               params={"item_id": item, "node_id": node, "as_of": snapshot_day})
                availability[(item, node)] = 0 if r.status_code == 404 else r.json()["available"]

    with httpx.Client(base_url=a.url, timeout=300) as svc:
        r = svc.post("/v1/allocate/batch", json={"as_of": a.as_of, "orders": orders})
        r.raise_for_status()
        out = r.json()

    s, decisions = out["summary"], out["decisions"]
    if s["replayed"]:
        print(f"warning: {s['replayed']} orders were replays; use a new --as-of or --run-id "
              "for a clean comparison")
    shipments = sum(d["shipments"] for d in decisions)
    transits = [d["max_transit_days"] for d in decisions if d["shipments"]]
    base_ship, base_split, base_cost = baseline(orders, availability)
    by_node = defaultdict(int)
    for d in decisions:
        for al in d["allocations"]:
            by_node[al["node_id"]] += al["quantity"]

    print(f"orders={len(orders)} full={s['full']} partial={s['partial']} none={s['none']} "
          f"units={s['units']}")
    print(f"optimizer:   shipments={shipments} split_orders={s['split_orders']} "
          f"cost={s['total_cost']:.0f} avg_max_transit={sum(transits) / max(len(transits), 1):.2f}d")
    print(f"nearest-DC:  shipments={base_ship} split_orders={base_split} cost={base_cost:.0f}")
    print(f"savings:     shipments {pct(base_ship, shipments):.1f}%  "
          f"split orders {pct(base_split, s['split_orders']):.1f}%  "
          f"cost {pct(base_cost, s['total_cost']):.1f}%")
    print("units by DC:", dict(sorted(by_node.items())))


if __name__ == "__main__":
    main()
