"""Backtest the stock-confidence part of the promise against what actually happened.

For each item, DC and test day D the script takes the snapshot of D-1 (through event-ingest),
asks the forecast service for demand from D onwards (its first point is its as_of day), and computes the same probability the
promise service uses. The outcome is whether the real demand in demand.csv over the days
until dispatch stayed within the spare stock (available - quantity). Inbound receipts are
ignored on both sides, exactly as in the live quote.

The model was trained on the same synthetic history, so only the last days of the data are
close to out-of-sample. Treat the result as a consistency check, not a production claim.
"""
import argparse
import csv
from collections import defaultdict
from datetime import date, timedelta

import httpx

from order_promise_service import engine
from order_promise_service.calibration import brier, reliability

NODES = ["DC-BLR", "DC-DEL", "DC-HYD", "DC-KOL", "DC-MUM"]


def load_demand(path):
    out = defaultdict(float)
    with open(path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            out[(row["item_id"], row["node_id"], date.fromisoformat(row["date"]))] = float(row["demand"])
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--demand", default="data/synth/demand.csv")
    ap.add_argument("--ingest", default="http://127.0.0.1:34000")
    ap.add_argument("--forecast", default="http://127.0.0.1:34002")
    ap.add_argument("--days", type=int, default=10, help="number of test days (ending 3 days before the data ends)")
    ap.add_argument("--qty", type=int, default=5)
    ap.add_argument("--items", type=int, default=30)
    args = ap.parse_args()

    demand = load_demand(args.demand)
    last = max(d for _, _, d in demand)
    end = last - timedelta(days=2)          # leave room for a 3-day horizon
    days = [end - timedelta(days=i) for i in range(args.days)][::-1]
    items = [f"ITEM-{i:03d}" for i in range(1, args.items + 1)]
    print(f"data ends {last}; testing {days[0]}..{days[-1]}; qty={args.qty}")

    by_h = {1: ([], []), 2: ([], []), 3: ([], [])}
    skipped = 0
    with httpx.Client(timeout=30.0) as client:
        for d in days:
            snap_day = d - timedelta(days=1)
            for item in items:
                for node in NODES:
                    inv = client.get(f"{args.ingest}/v1/inventory/latest", params={
                        "item_id": item, "node_id": node, "as_of": snap_day.isoformat()})
                    if inv.status_code != 200:
                        skipped += 1
                        continue
                    available = int(inv.json()["available"])
                    if available < args.qty:
                        continue
                    fc = client.get(f"{args.forecast}/v1/forecast", params={
                        "item_id": item, "node_id": node, "as_of": d.isoformat(),
                        "horizon_days": 3})
                    if fc.status_code != 200:
                        skipped += 1
                        continue
                    points = fc.json()["points"]
                    for h in (1, 2, 3):
                        mean, sigma = engine.demand_until_dispatch(points[:h])
                        p = engine.stock_probability(available, args.qty, mean, sigma)
                        actual = sum(demand[(item, node, d + timedelta(days=k))] for k in range(h))
                        by_h[h][0].append(p)
                        by_h[h][1].append(int(actual <= available - args.qty))

    print(f"skipped (no snapshot or forecast): {skipped}")
    for h, (preds, outs) in by_h.items():
        if not preds:
            continue
        base = sum(outs) / len(outs)
        print(f"\nhorizon {h} day(s): cases={len(preds)} mean predicted={sum(preds)/len(preds):.3f} "
              f"observed={base:.3f}")
        print(f"  brier={brier(preds, outs):.4f} (always-predict-observed-rate "
              f"{brier([base] * len(outs), outs):.4f})")
        print("  predicted bucket      n   mean_pred  observed")
        for r in reliability(preds, outs):
            print(f"  {r['lo']:.1f}-{r['hi']:.1f}  {r['n']:>8}   {r['mean_pred']:.3f}      {r['observed']:.3f}")


if __name__ == "__main__":
    main()
