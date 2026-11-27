"""Training job: python -m forecast_service.train --ingest-url http://127.0.0.1:34000"""
from __future__ import annotations

import argparse
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from flowiq_datagen import NODES
from flowiq_features import PromoCalendar

from .modeling import MODEL_FEATURES, ModelBundle, fit_models, promote, save_bundle
from .sources import fetch_histories
from .tracking import MlflowTracker, NullTracker
from .training import build_dataset, evaluate, should_promote, split_by_cutoff


def _ranges(spec: str):
    out = []
    for part in filter(None, spec.split(",")):
        start, end = part.split(":")
        out.append((date.fromisoformat(start), date.fromisoformat(end)))
    return out


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Train and (conditionally) promote the demand model")
    p.add_argument("--ingest-url", default="http://127.0.0.1:34000")
    p.add_argument("--catalog", default="data/synth/catalog.json")
    p.add_argument("--promos", default="data/synth/promos.json")
    p.add_argument("--festive", default="2026-10-28:2026-11-10")
    p.add_argument("--data-start", default="2026-08-30")
    p.add_argument("--last-day", default="2026-11-27")
    p.add_argument("--cutoff", default=None, help="default: last-day minus 14 days")
    p.add_argument("--horizon", type=int, default=14)
    p.add_argument("--model-dir", default="data/models")
    p.add_argument("--min-improvement", type=float, default=0.05)
    p.add_argument("--force-promote", action="store_true")
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--mlflow", action="store_true")
    p.add_argument("--mlflow-uri", default="sqlite:///data/mlflow.db")
    a = p.parse_args(argv)

    data_start, last_day = date.fromisoformat(a.data_start), date.fromisoformat(a.last_day)
    cutoff = date.fromisoformat(a.cutoff) if a.cutoff else last_day - timedelta(days=14)
    calendar = PromoCalendar.from_promos_json(a.promos, festive=_ranges(a.festive))
    items = [i["item_id"] for i in json.loads(Path(a.catalog).read_text(encoding="utf-8"))]
    keys = [(item, node) for item in items for node, _ in NODES]

    print(f"fetching history for {len(keys)} item-node pairs from {a.ingest_url}")
    histories = fetch_histories(a.ingest_url, keys, data_start, last_day)
    ds = build_dataset(histories, data_start, last_day, calendar, a.horizon)
    train_idx, test_idx = split_by_cutoff(ds, cutoff)
    print(f"rows: total={len(ds)} train={len(train_idx)} test={len(test_idx)} cutoff={cutoff}")

    candidate = fit_models(ds.X[train_idx], ds.y_ratio[train_idx], seed=a.seed)
    metrics = evaluate(candidate, ds, test_idx)
    ok = should_promote(metrics["wape_model"], metrics["wape_baseline"], a.min_improvement)

    final = fit_models(ds.X, ds.y_ratio, seed=a.seed)  # deploy a refit on all available data
    version = f"hgbq-{last_day.isoformat()}-n{len(ds)}"
    bundle = ModelBundle(version, final, MODEL_FEATURES,
                         {**metrics, "n_train_rows": float(len(train_idx))},
                         datetime.now(timezone.utc).isoformat())
    out_dir = save_bundle(bundle, a.model_dir)
    promoted = ok or a.force_promote
    if promoted:
        promote(a.model_dir, version)

    tracker = MlflowTracker(a.mlflow_uri) if a.mlflow else NullTracker()
    tracker.log(version,
                {"cutoff": cutoff.isoformat(), "horizon": a.horizon, "seed": a.seed,
                 "min_improvement": a.min_improvement, "promoted": promoted},
                metrics, [out_dir / "metrics.json"])

    print(json.dumps({"version": version, "promoted": promoted, "gate_passed": ok,
                      "backtest": metrics}, indent=2))
    print("PROMOTED" if promoted else "NOT PROMOTED (did not beat baseline by the required margin)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())