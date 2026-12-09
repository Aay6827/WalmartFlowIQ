"""Exercise the platform through the api-gateway (34007).

Needs all seven services and the gateway running. Set GATEWAY_API_KEY if the gateway
was started with GATEWAY_API_KEYS.
"""
import argparse
import os
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import httpx


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:34007")
    ap.add_argument("--as-of", default="2026-11-28")
    ap.add_argument("--burst", type=int, default=400, help="requests in the rate-limit burst")
    args = ap.parse_args()
    headers = {"X-API-Key": os.environ["GATEWAY_API_KEY"]} if os.getenv("GATEWAY_API_KEY") else {}

    with httpx.Client(base_url=args.url, timeout=60.0, headers=headers) as client:
        h = client.get("/v1/health/all").json()
        print(f"health: {h['status']}  services up: "
              f"{sum(s['up'] for s in h['services'].values())}/{len(h['services'])}  "
              f"breakers: {dict(Counter(h['breakers'].values()))}")

        r = client.get("/v1/overview", params={"item_id": "ITEM-001", "node_id": "DC-BLR",
                                               "as_of": args.as_of, "pincode": "560001",
                                               "quantity": 5})
        o = r.json()
        print(f"\noverview: HTTP {r.status_code} degraded={o['degraded']} "
              f"request_id={o['request_id'][:8]}...")
        for name, s in o["sections"].items():
            print(f"  {name:<14} {'ok' if s['ok'] else 'FAILED ' + str(s['error'])}")
        s = o["sections"]
        if s["inventory"]["ok"]:
            print(f"  stock available at DC-BLR: {s['inventory']['data']['available']}")
        if s["replenishment"]["ok"]:
            d = s["replenishment"]["data"]
            print(f"  replenishment: {d['action']} (position {d['inventory_position']} vs "
                  f"reorder point {d['reorder_point']})")
        if s.get("promise", {}).get("ok"):
            p = s["promise"]["data"]
            print(f"  promise: {p['promise_date']} at confidence {p['confidence']}")

        r = client.post("/v1/promise", json={
            "item_id": "ITEM-005", "quantity": 10, "destination_pincode": "400001",
            "requested_at": f"{args.as_of}T10:00:00+05:30"})
        print(f"\nPOST /v1/promise: HTTP {r.status_code} via {r.headers.get('x-upstream')} "
              f"-> {r.json().get('promise_date')}")

        r = client.post("/v1/ask", json={"question": "How much ITEM-003 is in stock?",
                                         "as_of": args.as_of})
        print(f"POST /v1/ask: HTTP {r.status_code} -> {r.json().get('answer')}")

        r = client.get("/v1/forecast", params={"item_id": "ITEM-001"},
                       headers={**headers, "X-Request-ID": "demo-trace-1"})
        print(f"\nvalidation error passes through: HTTP {r.status_code}, "
              f"request id echoed: {r.headers['x-request-id']}")

        def hit(_):
            r = client.get("/v1/inventory/latest", params={
                "item_id": "ITEM-001", "node_id": "DC-BLR", "as_of": "2026-11-27"})
            return r.status_code, r.headers.get("retry-after")

        with ThreadPoolExecutor(max_workers=20) as pool:
            results = list(pool.map(hit, range(args.burst)))
        codes = Counter(c for c, _ in results)
        retry = sorted({ra for c, ra in results if c == 429 and ra})
        print(f"\nburst of {args.burst} requests: {dict(codes)} Retry-After seen: {retry}")


if __name__ == "__main__":
    main()
