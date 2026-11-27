"""Training matrix, time-split backtest and promotion gate."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Mapping

import numpy as np
from sklearn.metrics import mean_pinball_loss

from flowiq_features import MIN_HISTORY_DAYS, DailyCounts, PromoCalendar, build_features

from .modeling import QUANTILES, predict_quantiles, to_model_row

_ZERO = DailyCounts()
Key = tuple[str, str]  # (item_id, node_id)


@dataclass
class Dataset:
    X: np.ndarray
    y_ratio: np.ndarray
    y: np.ndarray
    scale: np.ndarray
    baseline: np.ndarray   # seasonal naive: same weekday, most recent known week
    as_of: np.ndarray      # date ordinals
    target: np.ndarray     # date ordinals
    keys: list[Key]

    def __len__(self) -> int:
        return len(self.y)


def build_dataset(histories: Mapping[Key, Mapping[date, DailyCounts]], data_start: date,
                  last_day: date, calendar: PromoCalendar, horizon: int = 14) -> Dataset:
    rows, y, ratio, scales, base, as_ofs, targets, keys = [], [], [], [], [], [], [], []
    first_as_of = data_start + timedelta(days=MIN_HISTORY_DAYS)
    for key, hist in histories.items():
        item_id = key[0]
        as_of = first_as_of
        while as_of <= last_day:
            for step in range(horizon):
                target = as_of + timedelta(days=step)
                if target > last_day:
                    break
                feats = build_features(hist, data_start, as_of, target, item_id, calendar)
                row, scale = to_model_row(feats)
                actual = hist.get(target, _ZERO).order_placed
                k = step // 7 + 1
                naive = hist.get(target - timedelta(days=7 * k), _ZERO).order_placed
                rows.append(row)
                y.append(actual)
                ratio.append(actual / scale)
                scales.append(scale)
                base.append(naive)
                as_ofs.append(as_of.toordinal())
                targets.append(target.toordinal())
                keys.append(key)
            as_of += timedelta(days=1)
    if not rows:
        raise ValueError(f"no training rows: need more than {MIN_HISTORY_DAYS} days of history")
    return Dataset(np.asarray(rows, dtype=float), np.asarray(ratio, dtype=float),
                   np.asarray(y, dtype=float), np.asarray(scales, dtype=float),
                   np.asarray(base, dtype=float), np.asarray(as_ofs), np.asarray(targets), keys)


def split_by_cutoff(ds: Dataset, cutoff: date) -> tuple[np.ndarray, np.ndarray]:
    """Train on rows whose target is on/before cutoff; test on forecasts issued after it.

    No training target overlaps the test period, so the backtest cannot see the future.
    """
    c = cutoff.toordinal()
    return np.where(ds.target <= c)[0], np.where(ds.as_of > c)[0]


def evaluate(models: Mapping[float, Any], ds: Dataset, idx: np.ndarray) -> dict[str, float]:
    pred = predict_quantiles(models, ds.X[idx], ds.scale[idx])
    y, base = ds.y[idx], ds.baseline[idx]
    denom = max(float(y.sum()), 1.0)
    wape_model = float(np.abs(y - pred[:, 1]).sum() / denom)
    wape_base = float(np.abs(y - base).sum() / denom)
    out = {
        "n_test": float(len(idx)),
        "wape_model": wape_model,
        "wape_baseline": wape_base,
        "mae_model": float(np.abs(y - pred[:, 1]).mean()),
        "mae_baseline": float(np.abs(y - base).mean()),
        "improvement_vs_baseline": 1.0 - wape_model / wape_base if wape_base else 0.0,
        "coverage_p10_p90": float(np.mean((y >= pred[:, 0]) & (y <= pred[:, 2]))),
    }
    for i, q in enumerate(QUANTILES):
        out[f"pinball_p{int(q * 100)}"] = float(mean_pinball_loss(y, pred[:, i], alpha=q))
    return {k: round(v, 4) for k, v in out.items()}


def should_promote(model_wape: float, baseline_wape: float, min_improvement: float = 0.05) -> bool:
    """Champion gate: the candidate must beat the baseline by at least min_improvement."""
    return model_wape <= baseline_wape * (1.0 - min_improvement)