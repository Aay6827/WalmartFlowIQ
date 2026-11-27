"""Fetch daily order/funnel history from event-ingest."""
from __future__ import annotations

from datetime import date

import httpx

from flowiq_features import DailyCounts

Key = tuple[str, str]


def fetch_histories(base_url: str, keys: list[Key], start: date, end: date,
                    client: httpx.Client | None = None) -> dict[Key, dict[date, DailyCounts]]:
    own = client is None
    client = client or httpx.Client(base_url=base_url, timeout=30)
    try:
        out: dict[Key, dict[date, DailyCounts]] = {}
        for i, (item_id, node_id) in enumerate(keys, start=1):
            r = client.get("/v1/aggregates/daily", params={
                "item_id": item_id, "node_id": node_id,
                "start": start.isoformat(), "end": end.isoformat()})
            r.raise_for_status()
            out[(item_id, node_id)] = {
                date.fromisoformat(row["day"]): DailyCounts(
                    search=row["search"], add_to_cart=row["add_to_cart"],
                    order_placed=row["order_placed"], order_cancelled=row["order_cancelled"])
                for row in r.json()
            }
            if i % 25 == 0:
                print(f"  fetched {i}/{len(keys)} item-node histories")
        return out
    finally:
        if own:
            client.close()