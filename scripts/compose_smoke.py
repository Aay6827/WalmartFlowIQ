"""Smoke test for the Compose stack, run from the host through the published gateway only.

    python scripts/compose_smoke.py [--url http://127.0.0.1:34007] [--wait 420]

Exit code 0 only if every check passes. Set GATEWAY_API_KEY if the stack was started with
GATEWAY_API_KEYS.
"""
import argparse
import os
import socket
import sys
import time
import uuid

import httpx

RESULTS: list[tuple[bool, str]] = []


def check(ok: bool, name: str, detail: str = "") -> bool:
    RESULTS.append((ok, name))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  {detail}" if detail else ""))
    return ok


def wait_for_stack(client: httpx.Client, seconds: float) -> dict | None:
    deadline, last = time.monotonic() + seconds, "no response yet"
    while time.monotonic() < deadline:
        try:
            r = client.get("/v1/health/all")
            if r.status_code == 200 and r.json()["status"] == "ok":
                return r.json()
            last = f"HTTP {r.status_code} {r.text[:120]}"
        except httpx.HTTPError as exc:
            last = exc.__class__.__name__
        time.sleep(5)
    print(f"stack not healthy after {seconds:.0f}s ({last})")
    return None


def port_closed(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(1.0)
        return s.connect_ex(("127.0.0.1", port)) != 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:34007")
    ap.add_argument("--wait", type=float, default=420.0, help="seconds to wait for a healthy stack")
    ap.add_argument("--as-of", default="2026-11-28")
    a = ap.parse_args()
    key = os.getenv("GATEWAY_API_KEY")
    headers = {"X-API-Key": key} if key else {}

    with httpx.Client(base_url=a.url, timeout=60, headers=headers) as c:
        print(f"waiting for {a.url} (up to {a.wait:.0f}s) ...")
        health = wait_for_stack(c, a.wait)
        if not check(health is not None, "all services healthy through the gateway"):
            return 1
        check(len(health["services"]) == 7, "7 upstream services reported", str(sorted(health["services"])))
        check(all(v == "closed" for v in health["breakers"].values()), "circuit breakers closed")

        r = c.get("/v1/overview", params={"item_id": "ITEM-001", "node_id": "DC-BLR", "as_of": a.as_of,
                                          "pincode": "560001", "quantity": 5})
        o = r.json() if r.status_code == 200 else {}
        check(r.status_code == 200 and o.get("degraded") is False and
              all(s["ok"] for s in o.get("sections", {}).values()), "overview: all sections ok",
              f"HTTP {r.status_code}")

        r = c.post("/v1/promise", json={"item_id": "ITEM-005", "quantity": 10,
                                        "destination_pincode": "400001",
                                        "requested_at": f"{a.as_of}T10:00:00+05:30"})
        check(r.status_code == 200 and "promise_date" in r.json(), "promise quote", f"HTTP {r.status_code}")

        r = c.post("/v1/ask", json={"question": "How much ITEM-003 is in stock?", "as_of": a.as_of})
        check(r.status_code == 200 and bool(r.json().get("answer")), "copilot answers", f"HTTP {r.status_code}")

        oid = f"smoke-{uuid.uuid4().hex[:8]}"
        order = {"order_id": oid, "destination_region": "south",
                 "lines": [{"item_id": "ITEM-001", "quantity": 2}]}
        r1 = c.post("/v1/allocate", params={"as_of": a.as_of}, json=order)
        r2 = c.post("/v1/allocate", params={"as_of": a.as_of}, json=order)
        check(r1.status_code == 201 and r2.status_code == 200 and r2.json().get("replayed") is True,
              "allocation is idempotent (201 then replayed 200)", f"{r1.status_code}/{r2.status_code}")
        r3 = c.post("/v1/allocate", params={"as_of": a.as_of},
                    json={**order, "lines": [{"item_id": "ITEM-001", "quantity": 3}]})
        check(r3.status_code == 409, "same order id with different lines is rejected", f"HTTP {r3.status_code}")
        check(c.delete(f"/v1/allocations/{oid}").status_code == 204, "reservation released")

        r = c.get("/v1/forecast", params={"item_id": "ITEM-001"}, headers={**headers, "X-Request-ID": "smoke-trace"})
        check(r.status_code == 422 and r.headers.get("x-request-id") == "smoke-trace",
              "validation error passes through with the request id echoed", f"HTTP {r.status_code}")

        m = c.get("/metrics")
        check(m.status_code == 200 and "flowiq_gateway_requests" in m.text,
              "gateway exposes Prometheus metrics")

    # Local services started with services.ps1 would also show as open here: stop them first.
    closed = [p for p in range(34000, 34007) if port_closed(p)]
    check(len(closed) == 7, "internal service ports 34000-34006 are not published to the host",
          f"closed: {len(closed)}/7")

    failed = [n for ok, n in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
