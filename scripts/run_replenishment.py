"""Run replenishment for every item x DC and write a purchase-order recommendation table."""
import argparse
import csv
import json
from pathlib import Path

import httpx

from flowiq_datagen import NODES


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--url", default="http://127.0.0.1:34003")
    p.add_argument("--catalog", default="data/synth/catalog.json")
    p.add_argument("--as-of", default="2026-11-28")
    p.add_argument("--out-dir", default="data/replenishment")
    p.add_argument("--service-level", type=float, default=0.95)
    p.add_argument("--lead-time-days", type=int, default=4)
    p.add_argument("--pack-size", type=int, default=1)
    a = p.parse_args()

    items = [i["item_id"] for i in json.loads(Path(a.catalog).read_text(encoding="utf-8"))]
    pairs = [{"item_id": i, "node_id": n} for i in items for n, _ in NODES]
    body = {"as_of": a.as_of, "pairs": pairs, "service_level": a.service_level,
            "lead_time_days": a.lead_time_days, "pack_size": a.pack_size}
    with httpx.Client(base_url=a.url, timeout=300) as c:
        r = c.post("/v1/replenishment/batch", json=body)
        r.raise_for_status()
        out = r.json()

    recs = out["recommendations"]
    out_dir = Path(a.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"recommendations-{a.as_of}.csv"
    fields = ["item_id", "node_id", "action", "order_qty", "inventory_position", "reorder_point",
              "order_up_to", "safety_stock", "mean_daily_demand", "days_of_cover",
              "forecast_model_version"]
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(recs)

    print(f"as_of={a.as_of} pairs={len(pairs)} recommendations={len(recs)} errors={len(out['errors'])}")
    print(f"orders={out['orders']} holds={out['holds']} total_order_units={out['total_order_units']}")
    for e in out["errors"][:5]:
        print("  error:", e)
    print("largest orders:")
    for r in sorted(recs, key=lambda r: r["order_qty"], reverse=True)[:5]:
        print(f"  {r['item_id']} {r['node_id']}: order {r['order_qty']} "
              f"(position {r['inventory_position']}, reorder point {r['reorder_point']})")
    print("lowest cover (days):")
    covered = [r for r in recs if r["days_of_cover"] is not None]
    for r in sorted(covered, key=lambda r: r["days_of_cover"])[:5]:
        print(f"  {r['item_id']} {r['node_id']}: {r['days_of_cover']} days -> {r['action']}")
    print(f"wrote {path}")


if __name__ == "__main__":
    main()