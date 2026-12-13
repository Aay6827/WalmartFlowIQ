"""Find what the Compose stack sustains before running the incident drill.

Phase 1 sends each kind of request one at a time and reports latency, so you see the cost of a
single call on an idle stack. Phase 2 runs closed-loop load (N workers, back to back) for a few
seconds per level and reports throughput and latency, so you see where it stops scaling.

    python scripts/latency_probe.py            # about 2 minutes
"""
from __future__ import annotations

import argparse
import importlib.util
import sys
import threading
import time
from pathlib import Path

import httpx

_spec = importlib.util.spec_from_file_location("drill", Path(__file__).with_name("run_incident_drill.py"))
drill = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = drill
_spec.loader.exec_module(drill)


def stats(rows):
    lat = sorted(r.latency * 1000 for r in rows)
    codes: dict[str, int] = {}
    for r in rows:
        codes[str(r.status)] = codes.get(str(r.status), 0) + 1
    p = lambda q: lat[min(len(lat) - 1, int(round(q * (len(lat) - 1))))] if lat else float("nan")
    return codes, p(0.5), p(0.95), (lat[-1] if lat else float("nan"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--gateway", default="http://127.0.0.1:34007")
    ap.add_argument("--seconds", type=float, default=8.0)
    a = ap.parse_args()
    client = httpx.Client(base_url=a.gateway, timeout=30.0, limits=httpx.Limits(max_connections=64))
    t0 = time.time()

    print("Phase 1: one request at a time, 8 each")
    print(f"{'kind':10} {'p50 ms':>8} {'p95 ms':>8} {'max ms':>8}  codes")
    for kind in drill.KINDS:
        rows = [drill.one_request(client, kind, t0) for _ in range(8)]
        codes, p50, p95, mx = stats(rows)
        print(f"{kind:10} {p50:8.0f} {p95:8.0f} {mx:8.0f}  {codes}")

    print(f"\nPhase 2: closed-loop load, {a.seconds:.0f} s per level")
    print(f"{'kind':10} {'workers':>7} {'req/s':>7} {'p50 ms':>8} {'p95 ms':>8}  codes")
    for kind in ("forecast", "overview", "promise"):
        for workers in (1, 2, 4, 8):
            rows, stop = [], threading.Event()

            def worker():
                while not stop.is_set():
                    rows.append(drill.one_request(client, kind, t0))

            ts = [threading.Thread(target=worker) for _ in range(workers)]
            begin = time.time()
            for t in ts:
                t.start()
            time.sleep(a.seconds)
            stop.set()
            for t in ts:
                t.join()
            codes, p50, p95, _ = stats(rows)
            print(f"{kind:10} {workers:7d} {len(rows) / (time.time() - begin):7.1f} {p50:8.0f} {p95:8.0f}  {codes}")
            time.sleep(6)   # let the circuit breaker reset between levels
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
