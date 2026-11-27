"""Quantile demand model: scale-free ratios, p10/p50/p90 gradient boosting, model registry."""
from __future__ import annotations

import json
import os
import threading  # noqa: F401  (kept for importers that share this module's lock-free helpers)
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

import joblib
import numpy as np
from sklearn.ensemble import HistGradientBoostingRegressor

QUANTILES = (0.1, 0.5, 0.9)

MODEL_FEATURES: tuple[str, ...] = (
    "horizon_days", "dow", "is_weekend", "day_of_month", "is_festive", "is_promo",
    "lag1_ratio", "lag7_ratio", "lag14_ratio", "mean7_ratio", "std7_ratio",
    "cancel_rate_7", "cart_to_order_7",
)

DEFAULT_PARAMS = dict(max_iter=250, learning_rate=0.06, max_leaf_nodes=31, min_samples_leaf=40)


def to_model_row(features: Mapping[str, float]) -> tuple[list[float], float]:
    """Turn raw features into scale-free model inputs; returns (row, scale)."""
    scale = max(float(features["orders_mean_28"]), 1.0)
    row = [
        features["horizon_days"], features["dow"], features["is_weekend"],
        features["day_of_month"], features["is_festive"], features["is_promo"],
        features["orders_lag_1"] / scale, features["orders_lag_7"] / scale,
        features["orders_lag_14"] / scale, features["orders_mean_7"] / scale,
        features["orders_std_7"] / scale, features["cancel_rate_7"], features["cart_to_order_7"],
    ]
    return [float(v) for v in row], scale


def fit_models(X: np.ndarray, y_ratio: np.ndarray, seed: int = 42, **overrides) -> dict[float, Any]:
    params = {**DEFAULT_PARAMS, **overrides}
    return {
        q: HistGradientBoostingRegressor(loss="quantile", quantile=q, random_state=seed,
                                         early_stopping=False, **params).fit(X, y_ratio)
        for q in QUANTILES
    }


def predict_ratios(models: Mapping[float, Any], X: np.ndarray) -> np.ndarray:
    """(n, 3) array of p10/p50/p90 demand ratios, sorted (no crossing) and non-negative."""
    raw = np.column_stack([models[q].predict(X) for q in QUANTILES])
    raw.sort(axis=1)
    return np.clip(raw, 0.0, None)


def predict_quantiles(models: Mapping[float, Any], X: np.ndarray, scale: np.ndarray,
                      margin: float = 0.0) -> np.ndarray:
    """(n, 3) p10/p50/p90 in units. `margin` (ratio units) widens the p10-p90 interval
    (conformal calibration); the median is untouched."""
    ratios = predict_ratios(models, X)
    ratios[:, 0] = np.clip(ratios[:, 0] - margin, 0.0, None)
    ratios[:, 2] = ratios[:, 2] + margin
    return ratios * np.asarray(scale, dtype=float).reshape(-1, 1)


@dataclass(frozen=True)
class ModelBundle:
    version: str
    models: dict[float, Any]
    feature_names: tuple[str, ...]
    metrics: dict[str, float]
    trained_at: str
    interval_margin: float = 0.0


def predict_rows(bundle: ModelBundle,
                 feature_rows: Sequence[Mapping[str, float]]) -> list[tuple[float, float, float]]:
    pairs = [to_model_row(f) for f in feature_rows]
    X = np.array([p[0] for p in pairs], dtype=float)
    scale = np.array([p[1] for p in pairs], dtype=float)
    out = predict_quantiles(bundle.models, X, scale, bundle.interval_margin)
    return [tuple(round(float(v), 2) for v in row) for row in out]


def save_bundle(bundle: ModelBundle, model_dir: str | Path) -> Path:
    target = Path(model_dir) / bundle.version
    target.mkdir(parents=True, exist_ok=True)
    joblib.dump(bundle, target / "model.joblib")
    (target / "metrics.json").write_text(
        json.dumps({"version": bundle.version, "trained_at": bundle.trained_at,
                    "metrics": bundle.metrics}, indent=2), encoding="utf-8")
    return target


def load_bundle(model_dir: str | Path, version: str) -> ModelBundle:
    return joblib.load(Path(model_dir) / version / "model.joblib")


def promote(model_dir: str | Path, version: str) -> None:
    base = Path(model_dir)
    base.mkdir(parents=True, exist_ok=True)
    tmp = base / "current.txt.tmp"
    tmp.write_text(version, encoding="utf-8")
    os.replace(tmp, base / "current.txt")


def read_current(model_dir: str | Path) -> str | None:
    path = Path(model_dir) / "current.txt"
    if not path.exists():
        return None
    return path.read_text(encoding="utf-8").strip() or None


def load_current(model_dir: str | Path) -> ModelBundle | None:
    version = read_current(model_dir)
    return load_bundle(model_dir, version) if version else None