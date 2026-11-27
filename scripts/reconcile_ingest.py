"""Reconcile event-ingest daily order totals against data/synth/demand.csv, per item/node/day."""
import argparse
import csv
import sys
from collections import defaultdict

import httpx


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--demand", default="data/synth/demand.csv")
    p.add_argument("--url", default="http://127.0.0.1:34000")
    p.add_argument("--max-keys", type=int, default=0, help="limit item-node pairs (0 = all)")
    a = p.parse_args()

    truth: dict[tuple[str, str], dict[str, int]] = defaultdict(dict)
    with open(a.demand, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            truth[(r["item_id"], r["node_id"])][r["date"]] = int(r["demand"])
    keys = sorted(truth)
    if a.max_keys:
        keys = keys[:a.max_keys]
    days = sorted({d for k in keys for d in truth[k]})
    start, end = days[0], days[-1]

    mismatches, checked = [], 0
    with httpx.Client(base_url=a.url, timeout=30) as c:
        for item, node in keys:
            rows = c.get("/v1/aggregates/daily", params={
                "item_id": item, "node_id": node, "start": start, "end": end}).json()
            got = {r["day"]: r["order_placed"] for r in rows}
            for day, expected in truth[(item, node)].items():
                checked += 1
                actual = got.get(day, 0)
                if actual != expected:
                    mismatches.append((item, node, day, expected, actual))

    print(f"checked {checked} item-node-days across {len(keys)} pairs; mismatches: {len(mismatches)}")
    for m in mismatches[:5]:
        print("  (item, node, day, expected, ingest) =", m)
    return 1 if mismatches else 0


if __name__ == "__main__":
    sys.exit(main())