"""Backtest the replenishment policy against actual demand.

Needs a running stack (Compose on 34007 or kind on 34107). Forecasts come through the gateway's
/v1/forecast; the policy maths is the service's own `replenishment_service.policy.compute`, called
directly so every decision uses exactly the production levels.

    python scripts/backtest_replenishment.py --gateway http://127.0.0.1:34107 --days 14 --items 10   # quick run
    python scripts/backtest_replenishment.py --gateway http://127.0.0.1:34107                         # full run

For every item, DC and decision day D the script asks the forecast service for demand from D onwards
(its first point is its as_of day), derives the policy's reorder point s and order-up-to level S, and
compares two things with what demand actually did:

1. Coverage. Was the real demand over the protection interval (lead time + review period) at or below S?
   S is built for the target service level, so this should come out near 95%. It does not depend on
   any inventory simulation.
2. Inventory simulation. Each item-DC pair is replayed day by day with orders arriving after a random
   lead time (the same draw for both policies), lost sales, no pack size or MOQ. It reports fill rate,
   in-stock rate and average on-hand stock.

The baseline is a textbook (s, S) policy built from the trailing 14-day mean and standard deviation of
actual demand at the same z-value. Limits (also written into the report): the demand is synthetic, the
forecast model was trained on the same history so the test window is not truly out-of-sample, and
consecutive decision days have overlapping protection intervals so the confidence intervals are optimistic.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import random
import statistics
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from statistics import NormalDist

import httpx

REPO = Path(__file__).resolve().parents[1]
HISTORY_DAYS = 14


# ----------------------------------------------------------------------------- data

def load_demand(path) -> dict[tuple[str, str], dict[date, float]]:
    out: dict[tuple[str, str], dict[date, float]] = defaultdict(dict)
    with open(path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            out[(row["item_id"], row["node_id"])][date.fromisoformat(row["date"])] = float(row["demand"])
    return dict(out)


def pick_days(last: date, n: int, protection: int) -> list[date]:
    """Decision days: the last n days that still have `protection` days of actual demand after them."""
    end = last - timedelta(days=protection - 1)
    return [end - timedelta(days=i) for i in range(n)][::-1]


# ----------------------------------------------------------------------------- policy levels

def policy_levels(points, params) -> tuple[int, int]:
    """(reorder point, order-up-to) from the service's own policy code."""
    from replenishment_service.policy import Position, compute
    res = compute(points, Position(0, 0, 0), params)
    return res.reorder_point, res.order_up_to


def naive_levels(history: list[float], lead: int, review: int, service_level: float) -> tuple[int, int]:
    """Textbook (s, S) from the trailing mean and standard deviation."""
    prot = lead + review
    mean = statistics.fmean(history)
    sd = statistics.stdev(history) if len(history) > 1 else 0.0
    z = NormalDist().inv_cdf(service_level)
    safety = z * sd * math.sqrt(prot)
    return math.ceil(mean * lead + safety), math.ceil(mean * prot + safety)


# ----------------------------------------------------------------------------- statistics

def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return 0.0, 0.0
    p = k / n
    den = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return max(0.0, centre - half), min(1.0, centre + half)


def verdict(k: int, n: int, target: float) -> str:
    lo, hi = wilson(k, n)
    if hi < target:
        return "below the target (under-protected)"
    if lo > target:
        return "above the target (more stock than needed)"
    return "consistent with the target"


# ----------------------------------------------------------------------------- simulation

@dataclass
class Sim:
    days: int = 0
    demand: float = 0.0
    sold: float = 0.0
    stockout_days: int = 0
    on_hand_sum: float = 0.0
    orders: int = 0
    ordered: float = 0.0

    def add(self, other: "Sim") -> None:
        for f in ("days", "demand", "sold", "stockout_days", "on_hand_sum", "orders", "ordered"):
            setattr(self, f, getattr(self, f) + getattr(other, f))


def simulate(days: list[date], demand: dict[date, float], levels: dict[date, tuple[int, int]],
             init_on_hand: float, lead_time: int, lt_std: float, seed_key: str, warmup: int) -> Sim:
    """Periodic review (s, S), lost sales. An order placed on day D arrives at the start of D + lead."""
    on_hand = init_on_hand
    pipeline: list[tuple[date, float]] = []
    rec = Sim()
    for i, d in enumerate(days):
        arrived = sum(q for a, q in pipeline if a <= d)
        pipeline = [(a, q) for a, q in pipeline if a > d]
        on_hand += arrived
        position = on_hand + sum(q for _, q in pipeline)
        s, big_s = levels[d]
        if position <= s and big_s - position > 0:
            qty = big_s - position
            lead = max(1, round(random.Random(f"{seed_key}|{d.isoformat()}").gauss(lead_time, lt_std)))
            pipeline.append((d + timedelta(days=lead), qty))
            if i >= warmup:
                rec.orders += 1
                rec.ordered += qty
        need = demand[d]
        sold = min(on_hand, need)
        on_hand -= sold
        if i >= warmup:
            rec.days += 1
            rec.demand += need
            rec.sold += sold
            rec.stockout_days += 1 if sold < need - 1e-9 else 0
            rec.on_hand_sum += on_hand
    return rec


def summarise(sim: Sim) -> dict:
    return {
        "fill_rate": sim.sold / sim.demand if sim.demand else 1.0,
        "in_stock_rate": 1 - sim.stockout_days / sim.days if sim.days else 1.0,
        "avg_on_hand_per_pair": sim.on_hand_sum / sim.days if sim.days else 0.0,
        "days_of_stock": sim.on_hand_sum / sim.demand if sim.demand else None,
        "orders": sim.orders,
        "units_ordered": round(sim.ordered),
        "stockout_pair_days": sim.stockout_days,
        "pair_days": sim.days,
    }


# ----------------------------------------------------------------------------- forecasts

def fetch_one(client: httpx.Client, item: str, node: str, d: date, horizon: int):
    for attempt in range(4):
        try:
            r = client.get("/v1/forecast", params={"item_id": item, "node_id": node,
                                                   "as_of": d.isoformat(), "horizon_days": horizon})
        except httpx.HTTPError:
            time.sleep(1 + attempt)
            continue
        if r.status_code == 200:
            return r.json()
        if r.status_code in (429, 502, 503, 504):
            time.sleep(1 + attempt)
            continue
        return None
    return None


def first_point_date(body: dict) -> str | None:
    p = body["points"][0]
    for key in ("date", "day", "target_date"):
        if key in p:
            return str(p[key])[:10]
    return None


def fetch_forecasts(gateway: str, keys: list[tuple[str, str, date]], horizon: int, workers: int,
                    cache_path: Path, api_key: str | None, refresh: bool) -> dict:
    cache: dict = {}
    if cache_path.exists() and not refresh:
        cache = json.loads(cache_path.read_text(encoding="utf-8"))

    def ck(k):
        return f"{k[0]}|{k[1]}|{k[2].isoformat()}|{horizon}"

    todo = [k for k in keys if ck(k) not in cache]
    print(f"forecasts: {len(keys) - len(todo)} cached, {len(todo)} to fetch")
    if todo:
        headers = {"X-API-Key": api_key} if api_key else {}
        done = 0
        with httpx.Client(base_url=gateway, timeout=30.0, headers=headers) as client, \
                ThreadPoolExecutor(max_workers=workers) as pool:
            for k, body in zip(todo, pool.map(lambda k: fetch_one(client, k[0], k[1], k[2], horizon), todo)):
                done += 1
                if body and body.get("points"):
                    first = first_point_date(body)
                    if first is not None and first != k[2].isoformat():
                        sys.exit(f"forecast for as_of {k[2]} starts at {first}; the policy assumes the first point is "
                                 "the as_of day. Stopping rather than shifting the data.")
                    cache[ck(k)] = {"points": [[p["p10"], p["p50"], p["p90"]] for p in body["points"]],
                                    "model_version": str(body.get("model_version", "unknown"))}
                if done % 250 == 0 or done == len(todo):
                    print(f"  {done}/{len(todo)}")
                    cache_path.parent.mkdir(parents=True, exist_ok=True)
                    cache_path.write_text(json.dumps(cache), encoding="utf-8")
    return {k: cache.get(ck(k)) for k in keys}


# ----------------------------------------------------------------------------- report

def pct(x: float) -> str:
    return f"{100 * x:.1f}%"


SWEEP_LEVELS = [0.80, 0.85, 0.90, 0.93, 0.95, 0.97, 0.99]
FILL_TARGETS = [0.95, 0.98, 0.99]


def on_hand_at(curve: list[tuple[float, float]], fill: float) -> float | None:
    """Average on-hand needed for a fill rate, by linear interpolation along (fill, on_hand) points."""
    pts = sorted(curve)
    if not pts or fill < pts[0][0] or fill > pts[-1][0]:
        return None
    for (f0, h0), (f1, h1) in zip(pts, pts[1:]):
        if f0 <= fill <= f1:
            return h0 if f1 == f0 else h0 + (h1 - h0) * (fill - f0) / (f1 - f0)
    return pts[-1][1]


def render_sweep(sweep: list[dict]) -> list[str]:
    lines = ["", "## Service-level sweep", "",
             "Both policies re-run at several target service levels on the same forecasts, so they can be compared "
             "at equal stock instead of at whatever each one happened to carry.", "",
             "| Target | Policy coverage | Policy fill | Policy in-stock | Policy on-hand | Baseline coverage | "
             "Baseline fill | Baseline in-stock | Baseline on-hand |", "|---|---|---|---|---|---|---|---|---|"]
    for row in sweep:
        p, b = row["policy"], row["baseline"]
        lines.append(f"| {pct(row['service_level'])} | {pct(p['coverage'])} | {pct(p['fill_rate'])} | "
                     f"{pct(p['in_stock_rate'])} | {p['avg_on_hand']:.1f} | {pct(b['coverage'])} | "
                     f"{pct(b['fill_rate'])} | {pct(b['in_stock_rate'])} | {b['avg_on_hand']:.1f} |")
    lines += ["", "Average on-hand per pair needed to reach a fill rate (linear interpolation along each curve; "
              "n/a when the target lies outside the sweep):", "",
              "| Fill rate | Policy | Baseline |", "|---|---|---|"]
    for t in FILL_TARGETS:
        cells = []
        for name in ("policy", "baseline"):
            v = on_hand_at([(r[name]["fill_rate"], r[name]["avg_on_hand"]) for r in sweep], t)
            cells.append("n/a" if v is None else f"{v:.1f}")
        lines.append(f"| {pct(t)} | {cells[0]} | {cells[1]} |")
    return lines


def render(meta: dict, results: dict, per_node: dict, notes: list[str], sweep: list[dict] | None = None) -> str:
    pol, nv = results["policy"], results["baseline"]
    lines = [
        "# Replenishment policy backtest", "",
        f"Generated {meta['generated']} from `scripts/backtest_replenishment.py`.", "",
        "## Setup", "",
        f"- Pairs: {meta['pairs']} item-DC pairs ({meta['pairs_excluded']} excluded for missing forecasts); "
        f"decision days {meta['first_day']} to {meta['last_day']} ({meta['days']} days, "
        f"{meta['decisions']} decisions per policy).",
        f"- Lead time {meta['lead_time']} days (simulated as a rounded normal, std {meta['lt_std']}, same draw for both "
        f"policies), review period {meta['review']} day, target service level {pct(meta['service_level'])}, lost sales.",
        f"- Forecast model version(s): {', '.join(meta['model_versions'])}.",
        f"- Policy parameters: cross-day correlation {meta['correlation']}, lead-time std in the safety stock "
        f"{meta['policy_lt_std']} days.",
        "- Policy: the service's own `compute()` on the calibrated p10/p50/p90 forecast. Baseline: textbook (s, S) from "
        f"the trailing {HISTORY_DAYS}-day mean and standard deviation at the same z-value.", "",
        "## Result", "",
        "| | Policy (forecast-driven) | Baseline (trailing mean/std) |", "|---|---|---|",
        f"| Order-up-to coverage (target {pct(meta['service_level'])}) | **{pct(pol['coverage'])}** "
        f"({pct(pol['coverage_ci'][0])}-{pct(pol['coverage_ci'][1])}) | **{pct(nv['coverage'])}** "
        f"({pct(nv['coverage_ci'][0])}-{pct(nv['coverage_ci'][1])}) |",
        f"| Mean order-up-to level S (units) | {pol['mean_S']:.1f} | {nv['mean_S']:.1f} |",
        f"| Fill rate | {pct(pol['sim']['fill_rate'])} | {pct(nv['sim']['fill_rate'])} |",
        f"| In-stock rate (pair-days without lost sales) | {pct(pol['sim']['in_stock_rate'])} | "
        f"{pct(nv['sim']['in_stock_rate'])} |",
        f"| Average on-hand per pair (units) | {pol['sim']['avg_on_hand_per_pair']:.1f} | "
        f"{nv['sim']['avg_on_hand_per_pair']:.1f} |",
        f"| Orders placed / units ordered | {pol['sim']['orders']} / {pol['sim']['units_ordered']} | "
        f"{nv['sim']['orders']} / {nv['sim']['units_ordered']} |", "",
        f"Policy coverage is {verdict(pol['covered'], pol['decisions'], meta['service_level'])}; "
        f"baseline coverage is {verdict(nv['covered'], nv['decisions'], meta['service_level'])}. "
        "Intervals are 95% Wilson intervals.", "",
        "## Coverage by DC (policy)", "", "| DC | Decisions | Coverage |", "|---|---|---|"]
    for node, (k, n) in sorted(per_node.items()):
        lines.append(f"| {node} | {n} | {pct(k / n)} |")
    if sweep:
        lines += render_sweep(sweep)
    lines += ["", "## Reading this honestly", ""] + [f"- {n}" for n in notes] + [""]
    return "\n".join(lines)


NOTES = [
    "The policy's safety stock also buffers lead-time variability, which the coverage test (demand only) does not "
    "exercise, so coverage above the target is partly by design. The simulation shows the combined effect.",
    "The baseline cannot see promotions or weekly patterns that the forecast model uses, so part of the gap is by "
    "construction of this synthetic data. The baseline's coverage also moves a lot with the test window.",
    "Coverage is the cleanest test of the safety-stock maths: S is built so that protection-interval demand stays at "
    "or below S about as often as the target service level. It needs no inventory simulation.",
    "The demand is synthetic and the forecast model was trained on the same history, so the test window is not truly "
    "out-of-sample. Treat this as a consistency check of the policy on this data, not a production claim.",
    "Consecutive decision days have overlapping protection intervals, so the days are not independent and the "
    "confidence intervals are narrower than they should be.",
    "The simulation uses lost sales, no pack size or MOQ, no capacity limits and a simple lead-time draw; real "
    "replenishment is messier.",
    "A baseline that carries more stock may reach a higher fill rate; compare fill rate together with average on-hand, "
    "not on its own.",
]


# ----------------------------------------------------------------------------- main

def evaluate(pairs, days, fc, demand, args, service_level):
    from replenishment_service.policy import PolicyParams
    prot = args.lead_time + args.review
    params = PolicyParams(
        lead_time_days=args.lead_time, review_period_days=args.review, service_level=service_level,
        lead_time_std_days=args.lt_std if args.policy_lt_std is None else args.policy_lt_std,
        correlation=args.correlation)
    agg = {name: {"covered": 0, "decisions": 0, "S_sum": 0.0, "sim": Sim()} for name in ("policy", "baseline")}
    per_node: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    versions: set[str] = set()
    excluded = 0
    for (item, node) in pairs:
        if any(fc[(item, node, d)] is None for d in days):
            excluded += 1
            continue
        series = demand[(item, node)]
        lv_pol, lv_nv = {}, {}
        for d in days:
            entry = fc[(item, node, d)]
            versions.add(entry["model_version"])
            lv_pol[d] = policy_levels([tuple(p) for p in entry["points"]], params)
            hist = [series[d - timedelta(days=k)] for k in range(HISTORY_DAYS, 0, -1)]
            lv_nv[d] = naive_levels(hist, args.lead_time, args.review, service_level)
        for name, lv in (("policy", lv_pol), ("baseline", lv_nv)):
            a = agg[name]
            for d in days:
                actual = sum(series[d + timedelta(days=k)] for k in range(prot))
                ok = actual <= lv[d][1]
                a["covered"] += ok
                a["decisions"] += 1
                a["S_sum"] += lv[d][1]
                if name == "policy":
                    per_node[node][0] += ok
                    per_node[node][1] += 1
            start = [series[days[0] - timedelta(days=k)] for k in range(HISTORY_DAYS, 0, -1)]
            init = round(statistics.fmean(start) * (prot + 1))
            a["sim"].add(simulate(days, series, lv, init, args.lead_time, args.lt_std, f"{item}|{node}", args.warmup))
    if len(pairs) - excluded == 0:
        sys.exit("no pair had complete forecasts; is the stack running and the gateway URL right?")
    results = {}
    for name, a in agg.items():
        results[name] = {
            "coverage": a["covered"] / a["decisions"], "covered": a["covered"], "decisions": a["decisions"],
            "coverage_ci": wilson(a["covered"], a["decisions"]), "mean_S": a["S_sum"] / a["decisions"],
            "sim": summarise(a["sim"])}
    return results, per_node, versions, excluded


def run(args) -> int:
    demand = load_demand(args.demand)
    last = max(d for s in demand.values() for d in s)
    prot = args.lead_time + args.review
    days = pick_days(last, args.days, prot)
    pairs = sorted(demand)
    if args.items:
        items = sorted({i for i, _ in demand})[: args.items]
        pairs = [p for p in pairs if p[0] in items]
    first_needed = days[0] - timedelta(days=HISTORY_DAYS)
    for p in pairs:
        if first_needed < min(demand[p]):
            sys.exit(f"not enough history before {days[0]} for the {HISTORY_DAYS}-day baseline; use fewer --days")
    print(f"data ends {last}; decision days {days[0]}..{days[-1]}; {len(pairs)} pairs")

    keys = [(i, n, d) for (i, n) in pairs for d in days]
    fc = fetch_forecasts(args.gateway, keys, prot, args.workers, REPO / "data" / "backtest" / "forecast_cache.json",
                         args.api_key, args.refresh)

    results, per_node, versions, excluded = evaluate(pairs, days, fc, demand, args, args.service_level)
    if excluded > 0.05 * len(pairs):
        print(f"WARNING: {excluded} of {len(pairs)} pairs excluded for missing forecasts")

    sweep = None
    if args.sweep:
        sweep = []
        for sl in SWEEP_LEVELS:
            r, _, _, _ = evaluate(pairs, days, fc, demand, args, sl)
            sweep.append({"service_level": sl, **{
                name: {"coverage": r[name]["coverage"], "fill_rate": r[name]["sim"]["fill_rate"],
                       "in_stock_rate": r[name]["sim"]["in_stock_rate"],
                       "avg_on_hand": r[name]["sim"]["avg_on_hand_per_pair"]} for name in ("policy", "baseline")}})

    meta = {"generated": time.strftime("%Y-%m-%d %H:%M"), "pairs": len(pairs) - excluded, "pairs_excluded": excluded,
            "first_day": days[0].isoformat(), "last_day": days[-1].isoformat(), "days": len(days),
            "decisions": results["policy"]["decisions"], "lead_time": args.lead_time, "lt_std": args.lt_std,
            "review": args.review, "service_level": args.service_level, "model_versions": sorted(versions),
            "correlation": args.correlation,
            "policy_lt_std": args.lt_std if args.policy_lt_std is None else args.policy_lt_std}
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "replenishment-backtest.md").write_text(render(meta, results, per_node, NOTES, sweep), encoding="utf-8")
    (out / "replenishment-backtest.json").write_text(
        json.dumps({"meta": meta, "results": results, "sweep": sweep,
                    "per_node_coverage": {n: {"covered": k, "decisions": c} for n, (k, c) in per_node.items()}},
                   indent=2, default=str), encoding="utf-8")
    print((out / "replenishment-backtest.md").read_text(encoding="utf-8"))
    print(f"written to {out / 'replenishment-backtest.md'}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--gateway", default="http://127.0.0.1:34107", help="gateway URL (kind 34107, Compose 34007)")
    ap.add_argument("--api-key", default=None)
    ap.add_argument("--demand", default=str(REPO / "data" / "synth" / "demand.csv"))
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--items", type=int, default=0, help="limit to the first N items (0 = all)")
    ap.add_argument("--lead-time", type=int, default=4)
    ap.add_argument("--review", type=int, default=1)
    ap.add_argument("--service-level", type=float, default=0.95)
    ap.add_argument("--lt-std", type=float, default=0.82, help="lead-time std used in the simulation")
    ap.add_argument("--policy-lt-std", type=float, default=None,
                    help="lead-time std assumed in the safety stock (default: same as --lt-std)")
    ap.add_argument("--correlation", type=float, default=0.3, help="cross-day forecast-error correlation in the policy")
    ap.add_argument("--sweep", action="store_true", help="also run both policies at several service levels")
    ap.add_argument("--warmup", type=int, default=7)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--refresh", action="store_true", help="ignore the forecast cache")
    ap.add_argument("--out", default=str(REPO / "docs" / "backtests"))
    return run(ap.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
