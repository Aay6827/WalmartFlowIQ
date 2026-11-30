"""Send synthetic checkout requests to order-promise and summarise the quotes.

Needs event-ingest (34000), forecast (34002) and order-promise (34005) running.
Requests are placed on --date (default: the day after the last generated snapshot),
at random times between 08:00 and 20:00 IST.
"""
import argparse
import random
import statistics
import time
from collections import Counter
from datetime import date, datetime, timedelta, timezone

import httpx

IST = timezone(timedelta(hours=5, minutes=30))
PINCODES = {"south": ["560001", "600001", "500001"], "north": ["110001", "226001"],
            "west": ["400001", "380001"], "east": ["700001", "800001"]}


def pct(values, q):
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(q * len(ordered)))]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:34005")
    ap.add_argument("--date", default="2026-11-28")
    ap.add_argument("--n", type=int, default=200)
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()

    rng = random.Random(args.seed)
    day = date.fromisoformat(args.date)
    items = [f"ITEM-{i:03d}" for i in range(1, 31)]
    pins = [p for group in PINCODES.values() for p in group]
    outcomes, lead_days, confidences, latencies = Counter(), [], [], []
    buffered = degraded = split = at_risk = rerouted = 0
    by_h, by_node = {}, {}

    with httpx.Client(base_url=args.url, timeout=30.0) as client:
        for _ in range(args.n):
            at = datetime(day.year, day.month, day.day, tzinfo=IST) + timedelta(
                minutes=rng.randint(8 * 60, 20 * 60))
            payload = {"item_id": rng.choice(items), "quantity": rng.randint(1, 10),
                       "destination_pincode": rng.choice(pins),
                       "requested_at": at.isoformat()}
            started = time.perf_counter()
            r = client.post("/v1/promise", json=payload)
            latencies.append((time.perf_counter() - started) * 1000)
            if r.status_code == 200:
                q = r.json()
                outcomes["quoted"] += 1
                lead_days.append((date.fromisoformat(q["promise_date"]) - day).days)
                confidences.append(q["confidence"])
                buffered += q["buffer_days"] > 0
                degraded += q["degraded"]
                split += len(q["shipments"]) > 1
                at_risk += q["at_risk"]
                rerouted += q["rerouted"]
                h = (date.fromisoformat(q["ship_date"]) - day).days + 1
                by_h.setdefault(h, []).append(q["stock_confidence"])
                by_node.setdefault(q["node_id"], []).append(q["stock_confidence"])
            else:
                outcomes[f"http_{r.status_code}"] += 1

    print(f"requests={args.n} outcomes={dict(outcomes)}")
    if confidences:
        print(f"lead time (days from order): mean={statistics.mean(lead_days):.2f} "
              f"distribution={dict(sorted(Counter(lead_days).items()))}")
        print(f"confidence: mean={statistics.mean(confidences):.3f} "
              f"p10={pct(confidences, 0.10):.3f} min={min(confidences):.3f}")
        print(f"buffer day added={buffered} degraded={degraded} split shipments={split} "
              f"at_risk={at_risk} rerouted={rerouted}")
        print("stock confidence by days of demand ahead of dispatch:",
              {h: f"{statistics.mean(v):.3f} (n={len(v)})" for h, v in sorted(by_h.items())})
        print("stock confidence by primary DC:",
              {n: f"{statistics.mean(v):.3f} (n={len(v)})" for n, v in sorted(by_node.items())})
    print(f"latency ms: p50={pct(latencies, 0.50):.0f} p95={pct(latencies, 0.95):.0f}")


if __name__ == "__main__":
    main()
