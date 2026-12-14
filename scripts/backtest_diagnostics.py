"""Diagnostics for the replenishment backtest: weekly coverage and measured cross-day correlation.

Reads the forecast cache written by backtest_replenishment.py (no gateway needed) and the demand CSV.
Writes docs/backtests/diagnostics.md and .json.
"""
from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
import time
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import backtest_replenishment as bt  # noqa: E402

Z90 = 1.2815515655446004


def swanson(p):
    return 0.3 * p[0] + 0.4 * p[1] + 0.3 * p[2]


def sigma(p):
    return max((p[2] - p[0]) / (2 * Z90), 1e-9)


def load(args):
    demand = bt.load_demand(args.demand)
    last = max(d for s in demand.values() for d in s)
    prot = args.lead_time + args.review
    days = bt.pick_days(last, args.days, prot)
    cache = json.loads(Path(args.cache).read_text(encoding="utf-8"))
    return demand, days, prot, cache


def weekly(args, demand, days, prot, cache):
    from replenishment_service.policy import PolicyParams
    params = PolicyParams(lead_time_days=args.lead_time, review_period_days=args.review,
                          service_level=args.service_level, lead_time_std_days=args.lt_std,
                          correlation=args.correlation)
    weeks: dict[int, dict] = {}
    for (item, node), series in sorted(demand.items()):
        for i, d in enumerate(days):
            e = cache.get(f"{item}|{node}|{d.isoformat()}|{prot}")
            if not e:
                continue
            w = weeks.setdefault(i // 7, {"first": d, "last": d, "n": 0, "pol": 0, "nv": 0,
                                          "actual": 0.0, "nv_mean": 0.0, "pol_mean": 0.0})
            w["last"] = max(w["last"], d)
            hist = [series[d - timedelta(days=k)] for k in range(bt.HISTORY_DAYS, 0, -1)]
            _, s_nv = bt.naive_levels(hist, args.lead_time, args.review, args.service_level)
            _, s_pol = bt.policy_levels([tuple(p) for p in e["points"]], params)
            actual = sum(series[d + timedelta(days=k)] for k in range(prot))
            w["n"] += 1
            w["pol"] += actual <= s_pol
            w["nv"] += actual <= s_nv
            w["actual"] += actual
            w["nv_mean"] += statistics.fmean(hist) * prot
            w["pol_mean"] += sum(swanson(p) for p in e["points"][:prot])
    rows = []
    for k in sorted(weeks):
        w = weeks[k]
        lo, hi = bt.wilson(w["nv"], w["n"])
        rows.append({"week": k + 1, "first": w["first"].isoformat(), "last": w["last"].isoformat(), "decisions": w["n"],
                     "policy_coverage": w["pol"] / w["n"], "baseline_coverage": w["nv"] / w["n"],
                     "baseline_ci": [lo, hi], "avg_actual": w["actual"] / w["n"],
                     "baseline_mean_forecast": w["nv_mean"] / w["n"], "policy_mean_forecast": w["pol_mean"] / w["n"]})
    return rows


def correlation(args, demand, days, prot, cache):
    zs, sums_e, sums_s2, sums_s_sq, bias_num, bias_den = [], [], [], [], 0.0, 0.0
    cov_in = 0
    n_pts = 0
    for (item, node), series in sorted(demand.items()):
        for d in days:
            e = cache.get(f"{item}|{node}|{d.isoformat()}|{prot}")
            if not e or len(e["points"]) < prot:
                continue
            pts = e["points"][:prot]
            errs = [series[d + timedelta(days=k)] - swanson(pts[k]) for k in range(prot)]
            sg = [sigma(p) for p in pts]
            zs.append([x / s for x, s in zip(errs, sg)])
            sums_e.append(sum(errs))
            sums_s2.append(sum(s * s for s in sg))
            sums_s_sq.append(sum(sg) ** 2)
            bias_num += sum(errs)
            bias_den += sum(swanson(p) for p in pts)
            for k in range(prot):
                n_pts += 1
                cov_in += pts[k][0] <= series[d + timedelta(days=k)] <= pts[k][2]
    n = len(zs)
    if n == 0:
        sys.exit("no cached forecasts found; run backtest_replenishment.py first")
    # pooled pairwise correlation of standardised errors between days in the same window, by lag
    def corr(a, b):
        ma, mb = statistics.fmean(a), statistics.fmean(b)
        num = sum((x - ma) * (y - mb) for x, y in zip(a, b))
        den = math.sqrt(sum((x - ma) ** 2 for x in a) * sum((y - mb) ** 2 for y in b))
        return num / den if den else float("nan")
    by_lag = {}
    for lag in range(1, prot):
        a = [z[k] for z in zs for k in range(prot - lag)]
        b = [z[k + lag] for z in zs for k in range(prot - lag)]
        by_lag[lag] = corr(a, b)
    pairs = [(i, j) for i in range(prot) for j in range(i + 1, prot)]
    avg_corr = statistics.fmean(corr([z[i] for z in zs], [z[j] for z in zs]) for i, j in pairs)
    m_e2 = statistics.fmean(x * x for x in sums_e)
    m_s2 = statistics.fmean(sums_s2)
    m_ss = statistics.fmean(sums_s_sq)
    implied = (m_e2 - m_s2) / (m_ss - m_s2) if m_ss > m_s2 else float("nan")
    allz = [x for z in zs for x in z]
    return {"windows": n, "avg_pairwise_corr": avg_corr, "corr_by_lag": by_lag, "implied_rho": implied,
            "z_mean": statistics.fmean(allz), "z_std": statistics.pstdev(allz),
            "bias_pct": bias_num / bias_den, "p10_p90_cover": cov_in / n_pts,
            "var_sum_actual": m_e2, "var_sum_rho0": m_s2, "var_sum_rho1": m_ss}


def render(meta, wk, co):
    L = ["# Replenishment backtest diagnostics", "",
         f"Generated {meta['generated']} from `scripts/backtest_diagnostics.py`, using the cached forecasts of the backtest "
         f"({meta['first']} to {meta['last']}, {co['windows']} item-DC decisions).", "",
         "## Coverage by week of the test window", "",
         f"Target {meta['service_level']:.0%}. Mean forecast = expected demand over the protection interval "
         "(policy: sum of Swanson means; baseline: trailing 14-day mean x interval).", "",
         "| Week | Days | Policy coverage | Baseline coverage (95% CI) | Actual demand | Policy mean forecast | Baseline mean forecast |",
         "|---|---|---|---|---|---|---|"]
    for r in wk:
        L.append(f"| {r['week']} | {r['first']} to {r['last']} | {r['policy_coverage']:.1%} | "
                 f"{r['baseline_coverage']:.1%} ({r['baseline_ci'][0]:.1%}-{r['baseline_ci'][1]:.1%}) | "
                 f"{r['avg_actual']:.1f} | {r['policy_mean_forecast']:.1f} | {r['baseline_mean_forecast']:.1f} |")
    L += ["", "If the baseline's forecast sits below actual demand in the weeks where its coverage drops, the cause is a "
          "demand level the trailing mean lags behind, not noise.", "",
          "## Cross-day forecast-error correlation", "",
          "Errors are actual minus the Swanson mean, divided by the forecast's own sigma, for each day of the protection interval.", "",
          f"- Average pairwise correlation between days in one window: **{co['avg_pairwise_corr']:.3f}**",
          "- By lag (days apart): " + ", ".join(f"{k}: {v:.3f}" for k, v in co["corr_by_lag"].items()),
          f"- Implied rho from the variance of the summed error: **{co['implied_rho']:.3f}** "
          f"(variance of the interval error {co['var_sum_actual']:.1f}; independent days predict {co['var_sum_rho0']:.1f}; "
          f"fully correlated {co['var_sum_rho1']:.1f}). The policy default is 0.3.",
          f"- Standardised error mean {co['z_mean']:+.3f}, std {co['z_std']:.3f} (1.0 means the sigma is right).",
          f"- Forecast bias over the interval: {co['bias_pct']:+.1%}. Daily p10-p90 coverage: {co['p10_p90_cover']:.1%}.", "",
          "Caveat: the model was trained on this history, so these errors are in-sample and probably smaller than "
          "out-of-sample errors would be. Treat the measured rho as an estimate for this data, not a constant.", ""]
    return "\n".join(L)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--demand", default=str(bt.REPO / "data" / "synth" / "demand.csv"))
    ap.add_argument("--cache", default=str(bt.REPO / "data" / "backtest" / "forecast_cache.json"))
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--lead-time", type=int, default=4)
    ap.add_argument("--review", type=int, default=1)
    ap.add_argument("--service-level", type=float, default=0.95)
    ap.add_argument("--lt-std", type=float, default=0.82)
    ap.add_argument("--correlation", type=float, default=0.3)
    ap.add_argument("--out", default=str(bt.REPO / "docs" / "backtests"))
    a = ap.parse_args(argv)
    demand, days, prot, cache = load(a)
    wk = weekly(a, demand, days, prot, cache)
    co = correlation(a, demand, days, prot, cache)
    meta = {"generated": time.strftime("%Y-%m-%d %H:%M"), "first": days[0].isoformat(), "last": days[-1].isoformat(),
            "service_level": a.service_level}
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    text = render(meta, wk, co)
    (out / "diagnostics.md").write_text(text, encoding="utf-8")
    (out / "diagnostics.json").write_text(json.dumps({"meta": meta, "weekly": wk, "correlation": co}, indent=2), encoding="utf-8")
    print(text)
    print(f"written to {out / 'diagnostics.md'}")
    if not math.isnan(co["implied_rho"]):
        r = min(max(co["implied_rho"], 0.0), 1.0)
        print(f"\nRe-run the backtest with the measured value:\n  python scripts\\backtest_replenishment.py --correlation {r:.2f} "
              f"--out data\\backtest\\measured-rho")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
