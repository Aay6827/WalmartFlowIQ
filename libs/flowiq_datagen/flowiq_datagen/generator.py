"""Deterministic synthetic data for WalmartFlowIQ.

Simulates item x DC daily demand with weekly seasonality, trend, promotions and a
festive-season uplift, then runs an (s,S) replenishment policy so that stockouts
produce censored sales. Also emits the eCommerce event funnel and inventory snapshots.
"""
from __future__ import annotations

import csv
import json
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

import numpy as np

from flowiq_common import DemandEvent, EventType, InventorySnapshot, NodeType

# category -> (base daily demand range, festive uplift)
CATEGORIES: dict[str, tuple[tuple[float, float], float]] = {
    "grocery": ((20, 60), 1.2),
    "electronics": ((4, 15), 1.8),
    "home": ((6, 20), 1.4),
    "apparel": ((8, 25), 1.6),
    "toys": ((3, 12), 1.1),
}
NODES: list[tuple[str, str]] = [
    ("DC-BLR", "south"), ("DC-HYD", "south"), ("DC-DEL", "north"),
    ("DC-MUM", "west"), ("DC-KOL", "east"),
]
NODE_WEIGHTS = {"DC-BLR": 1.2, "DC-HYD": 0.9, "DC-DEL": 1.3, "DC-MUM": 1.4, "DC-KOL": 0.7}
WEEKLY = np.array([0.95, 0.90, 0.90, 0.95, 1.05, 1.20, 1.15])  # Mon..Sun


@dataclass(frozen=True)
class GenConfig:
    seed: int = 42
    n_items: int = 30
    start: date = date(2026, 8, 30)
    days: int = 90
    dispersion: float = 8.0
    festive_start: date = date(2026, 10, 28)
    festive_end: date = date(2026, 11, 10)
    lead_time_range: tuple[int, int] = (3, 5)
    cancel_rate: float = 0.03


@dataclass(frozen=True)
class Item:
    item_id: str
    category: str
    base_demand: float
    trend: float


@dataclass(frozen=True)
class Promo:
    item_id: str
    start: date
    end: date
    uplift: float


@dataclass
class Dataset:
    config: GenConfig
    items: list[Item]
    promos: list[Promo]
    demand: list[dict]
    events: list[DemandEvent]
    inventory: list[InventorySnapshot]


def _build_catalog(cfg: GenConfig, rng: np.random.Generator) -> list[Item]:
    cats = list(CATEGORIES)
    items = []
    for i in range(cfg.n_items):
        cat = cats[i % len(cats)]
        lo, hi = CATEGORIES[cat][0]
        items.append(Item(
            item_id=f"ITEM-{i + 1:03d}",
            category=cat,
            base_demand=float(rng.uniform(lo, hi)),
            trend=float(rng.uniform(-0.1, 0.3)),
        ))
    return items


def _build_promos(cfg: GenConfig, items: list[Item], rng: np.random.Generator) -> list[Promo]:
    promos = []
    for item in items:
        for _ in range(2):
            offset = int(rng.integers(0, cfg.days - 7))
            s = cfg.start + timedelta(days=offset)
            promos.append(Promo(item.item_id, s, s + timedelta(days=6), float(rng.uniform(1.3, 2.0))))
    return promos


def _promo_mult(promos: list[Promo], d: date) -> float:
    return max((p.uplift for p in promos if p.start <= d <= p.end), default=1.0)


def _emit(events: list[DemandEvent], etype: EventType, item_id: str, region: str,
          node_id: str, ts: datetime, qty: int) -> None:
    while qty > 0:
        q = min(qty, 1000)
        events.append(DemandEvent(event_type=etype, item_id=item_id, region=region,
                                  node_id=node_id, ts=ts, quantity=q))
        qty -= q


def generate(cfg: GenConfig | None = None) -> Dataset:
    cfg = cfg or GenConfig()
    rng = np.random.default_rng(cfg.seed)
    items = _build_catalog(cfg, rng)
    promos = _build_promos(cfg, items, rng)
    promos_by_item: dict[str, list[Promo]] = {}
    for p in promos:
        promos_by_item.setdefault(p.item_id, []).append(p)

    lead_lo, lead_hi = cfg.lead_time_range
    lead_mean = (lead_lo + lead_hi) / 2
    utc = timezone.utc
    demand_rows: list[dict] = []
    events: list[DemandEvent] = []
    inventory: list[InventorySnapshot] = []

    for item in items:
        festive_uplift = CATEGORIES[item.category][1]
        item_promos = promos_by_item.get(item.item_id, [])
        for node_id, region in NODES:
            base = item.base_demand * NODE_WEIGHTS[node_id]
            on_hand = int(base * 10)
            pipeline: dict[int, int] = {}
            rop = int(base * lead_mean + base * 1.5)
            order_up_to = int(base * 14)
            for t in range(cfg.days):
                d = cfg.start + timedelta(days=t)
                on_hand += pipeline.pop(t, 0)
                promo_mult = _promo_mult(item_promos, d)
                is_festive = cfg.festive_start <= d <= cfg.festive_end
                lam = (base * WEEKLY[d.weekday()] * (1 + item.trend * t / cfg.days)
                       * promo_mult * (festive_uplift if is_festive else 1.0))
                demand = int(rng.poisson(rng.gamma(cfg.dispersion, lam / cfg.dispersion)))
                sold = min(demand, on_hand)
                on_hand -= sold
                lost = demand - sold

                in_transit = sum(pipeline.values())
                if on_hand + in_transit <= rop:
                    qty = order_up_to - on_hand - in_transit
                    if qty > 0:
                        lt = int(rng.integers(lead_lo, lead_hi + 1))
                        pipeline[t + lt] = pipeline.get(t + lt, 0) + qty
                        in_transit += qty

                demand_rows.append({
                    "date": d.isoformat(), "item_id": item.item_id, "node_id": node_id,
                    "demand": demand, "units_sold": sold,
                    "promo": int(promo_mult > 1.0), "festive": int(is_festive),
                    "stockout": int(lost > 0),
                })
                inventory.append(InventorySnapshot(
                    item_id=item.item_id, node_id=node_id, node_type=NodeType.DC,
                    on_hand=on_hand, in_transit=in_transit,
                    reserved=int(on_hand * rng.uniform(0, 0.1)),
                    ts=datetime.combine(d, time(23, 59), tzinfo=utc),
                ))

                if demand > 0:
                    day0 = datetime.combine(d, time(0, 0), tzinfo=utc)
                    carts = int(round(demand / rng.uniform(0.25, 0.4)))
                    searches = int(round(carts / rng.uniform(0.1, 0.2)))
                    cancelled = lost + int(rng.binomial(sold, cfg.cancel_rate))
                    for etype, qty in ((EventType.SEARCH, searches), (EventType.ADD_TO_CART, carts),
                                       (EventType.ORDER_PLACED, demand), (EventType.ORDER_CANCELLED, cancelled)):
                        ts = day0 + timedelta(minutes=int(rng.integers(0, 1440)))
                        _emit(events, etype, item.item_id, region, node_id, ts, qty)

    events.sort(key=lambda e: e.ts)
    return Dataset(cfg, items, promos, demand_rows, events, inventory)


def write_dataset(ds: Dataset, out_dir: str | Path) -> dict[str, int]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    with open(out / "demand.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(ds.demand[0]))
        w.writeheader()
        w.writerows(ds.demand)
    with open(out / "events.jsonl", "w", encoding="utf-8", newline="\n") as f:
        for e in ds.events:
            f.write(e.model_dump_json() + "\n")
    with open(out / "inventory.jsonl", "w", encoding="utf-8", newline="\n") as f:
        for s in ds.inventory:
            f.write(s.model_dump_json() + "\n")
    with open(out / "catalog.json", "w", encoding="utf-8") as f:
        json.dump([asdict(i) for i in ds.items], f, indent=2)
    with open(out / "promos.json", "w", encoding="utf-8") as f:
        json.dump([asdict(p) for p in ds.promos], f, indent=2, default=str)

    return {"demand": len(ds.demand), "events": len(ds.events),
            "inventory": len(ds.inventory), "items": len(ds.items), "promos": len(ds.promos)}