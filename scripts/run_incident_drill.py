"""Incident drill: stop the forecast service under steady traffic and measure what happens.

Needs the Compose stack and the monitoring profile running:

    docker compose up -d
    docker compose --profile monitoring up -d prometheus grafana
    python scripts/run_incident_drill.py

Phases: baseline (everything healthy), outage (`docker compose stop forecast`), recovery
(`docker compose start forecast`). Traffic goes through the gateway only. The script checks
invariants about how the platform degrades, reads Prometheus for alert timing, and writes a
Markdown and a JSON report to docs/incidents/.
"""
from __future__ import annotations

import argparse
import json
import random
import statistics
import subprocess
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path

import httpx

ITEMS = [f"ITEM-{i:03d}" for i in range(1, 31)]
PINCODES = ["560001", "400001", "110001", "700001", "500001", "600001"]
REGIONS = ["south", "west", "north", "east"]
KINDS = ["overview", "promise", "ask", "allocate", "forecast"]
AS_OF = "2026-11-28"


@dataclass
class Rec:
    t: float            # seconds since the drill started
    kind: str
    status: int         # 0 = transport error
    latency: float      # seconds
    degraded: bool | None = None


def percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    v = sorted(values)
    return v[min(len(v) - 1, int(round(p * (len(v) - 1))))]


def phase_of(t: float, t_stop: float, t_start: float) -> str:
    return "baseline" if t < t_stop else "outage" if t < t_start else "recovery"


def summarise(recs: list[Rec], t_stop: float, t_start: float) -> dict:
    """Counts and latency percentiles per phase and request kind."""
    out: dict = {}
    for phase in ("baseline", "outage", "recovery"):
        out[phase] = {}
        for kind in KINDS:
            rows = [r for r in recs if r.kind == kind and phase_of(r.t, t_stop, t_start) == phase]
            lat = [r.latency * 1000 for r in rows]
            codes: dict[str, int] = {}
            for r in rows:
                codes[str(r.status)] = codes.get(str(r.status), 0) + 1
            out[phase][kind] = {
                "n": len(rows), "codes": codes,
                "p50_ms": round(percentile(lat, 0.5), 1) if lat else None,
                "p95_ms": round(percentile(lat, 0.95), 1) if lat else None,
                "degraded": sum(1 for r in rows if r.degraded),
            }
    return out


def baseline_problems(recs: list[Rec], breaker_seen_open: bool) -> list[str]:
    """Reasons the baseline is not clean. A drill is only meaningful if the stack is healthy
    at the chosen load before the fault is injected."""
    out = []
    safe = [r for r in recs if r.kind in ("overview", "promise", "ask", "allocate")]
    bad = [r for r in safe if r.status >= 500 or r.status == 0]
    if bad:
        out.append(f"{len(bad)}/{len(safe)} gateway calls failed before the fault")
    deg = [r for r in recs if r.kind in ("overview", "promise") and r.degraded]
    if deg:
        out.append(f"{len(deg)} overview/promise answers were already degraded before the fault")
    fc = [r for r in recs if r.kind == "forecast"]
    badfc = [r for r in fc if r.status != 200]
    if fc and len(badfc) > 0.05 * len(fc):
        out.append(f"{len(badfc)}/{len(fc)} direct forecast calls failed before the fault")
    if breaker_seen_open:
        out.append("the forecast circuit breaker was already open before the fault")
    return out


def check_invariants(recs: list[Rec], t_stop: float, t_start: float, facts: dict) -> list[dict]:
    """Each invariant is (name, passed, detail). `facts` carries timings measured elsewhere."""
    outage = [r for r in recs if phase_of(r.t, t_stop, t_start) == "outage"]
    # The first moments after `stop` can race with in-flight requests; skip a short settle time.
    settled = [r for r in outage if r.t >= t_stop + 3]

    def of(kind, rows=None):
        return [r for r in (rows if rows is not None else outage) if r.kind == kind]

    results = []

    def add(name, ok, detail):
        results.append({"name": name, "passed": bool(ok), "detail": detail})

    safe = [r for r in outage if r.kind in ("overview", "promise", "ask", "allocate")]
    bad = [r for r in safe if r.status >= 500 or r.status == 0]
    add("Gateway never returns 5xx for overview, promise, ask or allocation during the outage",
        not bad and safe, f"{len(safe) - len(bad)}/{len(safe)} succeeded")

    # Rec.t is when a request finished. A request that began before the stop can legitimately
    # finish healthy inside the outage window, so judge only requests that began after the stop
    # had completed (3 s allowance for `docker compose stop`).
    ov_all = of("overview")
    ov = [r for r in ov_all if r.t - r.latency >= t_stop + 3]
    skipped = len(ov_all) - len(ov)
    ok_ov = sum(1 for r in ov if r.status == 200 and r.degraded)
    add("Every overview that starts during the outage is HTTP 200 and marked degraded",
        ov and ok_ov == len(ov),
        f"{ok_ov}/{len(ov)} ({skipped} in flight at the stop excluded)")

    al = of("allocate")
    add("Allocation (inventory only) is unaffected by the forecast outage",
        al and all(r.status == 201 for r in al), f"{sum(1 for r in al if r.status == 201)}/{len(al)} created")

    fc = of("forecast", settled)
    add("Direct forecast calls fail with 502/503 and never return a stale 200",
        fc and all(r.status in (502, 503) for r in fc),
        f"codes {sorted({r.status for r in fc})}")

    fast = [r.latency * 1000 for r in fc if r.status == 503]
    p95 = percentile(fast, 0.95)
    add("Once the breaker is open, forecast calls fail fast (p95 under 250 ms)",
        p95 is not None and p95 < 250, f"p95 {p95:.0f} ms over {len(fast)} calls" if fast else "no 503 seen")

    add("The forecast circuit breaker opened during the outage",
        facts.get("breaker_opened_at") is not None,
        f"opened {facts['breaker_opened_at'] - t_stop:.1f}s after stop" if facts.get("breaker_opened_at") is not None else "never seen open")

    rec_ov = [r for r in recs if r.kind == "overview" and r.t >= t_start and r.degraded is False]
    add("Overview returns to fully healthy after the restart",
        bool(rec_ov), f"first healthy overview {rec_ov[0].t - t_start:.1f}s after start" if rec_ov else "never recovered")

    detect = facts.get("alert_fired_at")
    add("The ServiceDown alert for forecast fires within 60 s of the stop",
        detect is not None and detect - t_stop <= 60,
        f"fired {detect - t_stop:.1f}s after stop" if detect is not None else "did not fire")

    add("The ServiceDown alert resolves after recovery",
        facts.get("alert_resolved_at") is not None,
        f"resolved {facts['alert_resolved_at'] - t_start:.1f}s after start" if facts.get("alert_resolved_at") is not None else "still firing")
    return results


# ---------------------------------------------------------------- traffic

def one_request(client: httpx.Client, kind: str, t0: float) -> Rec:
    started = time.perf_counter()
    status, degraded = 0, None
    try:
        if kind == "overview":
            r = client.get("/v1/overview", params={"item_id": random.choice(ITEMS[:10]),
                                                   "node_id": "DC-BLR", "as_of": AS_OF,
                                                   "pincode": random.choice(PINCODES), "quantity": 5})
            status = r.status_code
            degraded = r.json().get("degraded") if status == 200 else None
        elif kind == "promise":
            r = client.post("/v1/promise", json={"item_id": random.choice(ITEMS), "quantity": 5,
                                                 "destination_pincode": random.choice(PINCODES),
                                                 "requested_at": f"{AS_OF}T10:00:00+05:30"})
            status = r.status_code
            degraded = r.json().get("degraded") if status == 200 else None
        elif kind == "ask":
            r = client.post("/v1/ask", json={"question": "How much ITEM-003 is in stock?", "as_of": AS_OF})
            status = r.status_code
        elif kind == "allocate":
            oid = f"drill-{uuid.uuid4().hex[:10]}"
            r = client.post("/v1/allocate", params={"as_of": AS_OF}, json={
                "order_id": oid, "destination_region": random.choice(REGIONS),
                "lines": [{"item_id": random.choice(ITEMS), "quantity": 1}]})
            status = r.status_code
            if status == 201:
                client.delete(f"/v1/allocations/{oid}")  # leave the ledger as we found it
        else:  # forecast
            r = client.get("/v1/forecast", params={"item_id": "ITEM-001", "node_id": "DC-BLR",
                                                   "as_of": AS_OF, "horizon_days": 3})
            status = r.status_code
    except httpx.HTTPError:
        status = 0
    return Rec(round(time.time() - t0, 2), kind, status, time.perf_counter() - started, degraded)


def run_load(client, rps: float, t0: float, stop: threading.Event, recs: list[Rec]) -> None:
    pool = ThreadPoolExecutor(max_workers=24)
    i, period = 0, 1.0 / rps
    nxt = time.perf_counter()
    while not stop.is_set():
        kind = KINDS[i % len(KINDS)]
        i += 1
        pool.submit(lambda k=kind: recs.append(one_request(client, k, t0)))
        nxt += period
        time.sleep(max(0.0, nxt - time.perf_counter()))
    pool.shutdown(wait=True)


# ---------------------------------------------------------------- stack control

def docker(*args: str) -> None:
    subprocess.run(["docker", "compose", *args], check=True)


def poll_gateway_state(client: httpx.Client) -> tuple[bool, str | None]:
    """(all services up?, state of the forecast breaker)."""
    try:
        h = client.get("/v1/health/all").json()
        return h["status"] == "ok", h["breakers"].get("forecast")
    except (httpx.HTTPError, KeyError, ValueError):
        return False, None


def forecast_alert_state(prom: httpx.Client) -> str | None:
    try:
        alerts = prom.get("/api/v1/alerts").json()["data"]["alerts"]
    except (httpx.HTTPError, KeyError, ValueError):
        return None
    for a in alerts:
        if a["labels"].get("alertname") == "ServiceDown" and a["labels"].get("job") == "forecast":
            return a["state"]
    return "absent"


def write_reports(out_dir: Path, summary: dict, invariants: list[dict], facts: dict, cfg: dict) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "forecast-outage-drill.json").write_text(
        json.dumps({"config": cfg, "facts": facts, "invariants": invariants, "summary": summary}, indent=2),
        encoding="utf-8")
    lines = ["# Forecast outage drill", "",
             f"Run at {time.strftime('%Y-%m-%d %H:%M:%S')} against the Compose stack. "
             f"Load: {cfg['rps']} requests/s through the gateway, mixed across overview, promise, "
             f"ask, allocate and direct forecast calls. Baseline {cfg['baseline']} s, outage "
             f"{cfg['outage']} s, recovery {cfg['recovery']} s.", "", "## Invariants", "",
             "| | Check | Result |", "|---|---|---|"]
    for inv in invariants:
        lines.append(f"| {'PASS' if inv['passed'] else 'FAIL'} | {inv['name']} | {inv['detail']} |")
    lines += ["", "## Timings", ""]
    for k, v in facts.items():
        lines.append(f"- {k}: {v if v is None else round(v, 1)}")
    lines += ["", "## Requests by phase", "", "| Phase | Kind | n | Status codes | p50 ms | p95 ms | Degraded |",
              "|---|---|---|---|---|---|---|"]
    for phase, kinds in summary.items():
        for kind, s in kinds.items():
            lines.append(f"| {phase} | {kind} | {s['n']} | {s['codes']} | {s['p50_ms']} | {s['p95_ms']} | {s['degraded']} |")
    path = out_dir / "forecast-outage-drill.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--gateway", default="http://127.0.0.1:34007")
    ap.add_argument("--prom", default="http://127.0.0.1:34090")
    ap.add_argument("--rps", type=float, default=2.0)
    ap.add_argument("--baseline", type=float, default=60.0)
    ap.add_argument("--outage", type=float, default=120.0)
    ap.add_argument("--recovery", type=float, default=120.0)
    ap.add_argument("--out", default="docs/incidents")
    a = ap.parse_args()
    cfg = {k: getattr(a, k) for k in ("rps", "baseline", "outage", "recovery")}

    client = httpx.Client(base_url=a.gateway, timeout=20.0)
    prom = httpx.Client(base_url=a.prom, timeout=5.0)
    up, _ = poll_gateway_state(client)
    if not up:
        raise SystemExit("Gateway reports an unhealthy stack. Start it first: .\\scripts\\compose.ps1 up")
    if prom.get("/-/ready").status_code != 200:
        raise SystemExit("Prometheus is not ready. Start it: docker compose --profile monitoring up -d prometheus grafana")
    if one_request(client, "forecast", time.time()).status != 200:
        raise SystemExit("Baseline forecast call failed; fix that before running the drill.")

    recs: list[Rec] = []
    stop = threading.Event()
    t0 = time.time()
    load = threading.Thread(target=run_load, args=(client, a.rps, t0, stop, recs), daemon=True)
    load.start()
    facts: dict = {"breaker_opened_at": None, "alert_fired_at": None, "alert_resolved_at": None}
    state = {"phase": "baseline"}

    def watcher():
        # Poll the breaker and the alert every second for the whole drill.
        fired = False
        while not stop.is_set():
            now = time.time() - t0
            _, breaker = poll_gateway_state(client)
            if breaker == "open" and facts["breaker_opened_at"] is None:
                facts["breaker_opened_at"] = now
            alert = forecast_alert_state(prom)
            if alert == "firing" and not fired:
                fired, facts["alert_fired_at"] = True, now
            if fired and alert == "absent" and facts["alert_resolved_at"] is None and state["phase"] == "recovery":
                facts["alert_resolved_at"] = now
            time.sleep(1.0)

    threading.Thread(target=watcher, daemon=True).start()

    t_stop = t_start = 0.0
    healthy_at = None
    try:
        print(f"baseline for {a.baseline:.0f}s ...")
        time.sleep(a.baseline)
        problems = baseline_problems(list(recs), facts["breaker_opened_at"] is not None)
        if problems:
            stop.set()
            print("\nDRILL ABORTED: the stack was not healthy at this load before any fault was injected.")
            for pr in problems:
                print("  - " + pr)
            print(f"Nothing was stopped. Try a lower rate, e.g. --rps {max(1, int(a.rps // 3))}, or run scripts/latency_probe.py to find what the stack sustains.")
            return 2
        t_stop = time.time() - t0
        print(f"t={t_stop:.0f}s: stopping forecast"); docker("stop", "forecast")
        state["phase"] = "outage"
        time.sleep(max(0.0, a.outage - (time.time() - t0 - t_stop)))
        t_start = time.time() - t0
        # --no-deps: do not wait on the one-shot trainer; only bring the forecast container back.
        print(f"t={t_start:.0f}s: starting forecast"); docker("up", "-d", "--no-deps", "forecast")
        state["phase"] = "recovery"
        end = time.time() + a.recovery
        while time.time() < end:
            ok, breaker = poll_gateway_state(client)
            if ok and breaker == "closed" and healthy_at is None:
                healthy_at = time.time() - t0
            time.sleep(1.0)
    except BaseException:
        stop.set()
        print("drill aborted; restarting forecast so the stack is left healthy")
        subprocess.run(["docker", "compose", "up", "-d", "--no-deps", "forecast"], check=False)
        raise
    stop.set()
    load.join(timeout=60)
    facts["t_stop_s"], facts["t_start_s"] = t_stop, t_start
    facts["stack_healthy_s_after_start"] = None if healthy_at is None else healthy_at - t_start

    summary = summarise(recs, t_stop, t_start)
    invariants = check_invariants(recs, t_stop, t_start, facts)
    path = write_reports(Path(a.out), summary, invariants, facts, cfg)
    for inv in invariants:
        print(f"[{'PASS' if inv['passed'] else 'FAIL'}] {inv['name']}  ({inv['detail']})")
    print(f"\nreport: {path}")
    return 0 if all(i["passed"] for i in invariants) else 1


if __name__ == "__main__":
    raise SystemExit(main())
