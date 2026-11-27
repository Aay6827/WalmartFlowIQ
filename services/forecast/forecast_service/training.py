"""Training matrix, time-split backtest and promotion gate."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Mapping

import numpy as np
from sklearn.metrics import mean_pinball_loss

from flowiq_features import MIN_HISTORY_DAYS, DailyCounts, PromoCalendar, build_features

from .modeling import QUANTILES, predict_quantiles, predict_ratios, to_model_row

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


def evaluate(models: Mapping[float, Any], ds: Dataset, idx: np.ndarray,
             margin: float = 0.0) -> dict[str, float]:
    pred = predict_quantiles(models, ds.X[idx], ds.scale[idx], margin)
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


def split_three_way(ds: Dataset, cal_cutoff: date,
                    test_cutoff: date) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Train / calibration / test, strictly ordered in time with no target overlap."""
    c1, c2 = cal_cutoff.toordinal(), test_cutoff.toordinal()
    if c1 >= c2:
        raise ValueError("cal_cutoff must be before test_cutoff")
    train = np.where(ds.target <= c1)[0]
    cal = np.where((ds.as_of > c1) & (ds.target <= c2))[0]
    test = np.where(ds.as_of > c2)[0]
    return train, cal, test


def calibrate_margin(models: Mapping[float, Any], ds: Dataset, idx: np.ndarray,
                     alpha: float = 0.2) -> float:
    """Split-conformal (CQR) margin in ratio units so p10-p90 covers ~(1 - alpha) of outcomes."""
    ratios = predict_ratios(models, ds.X[idx])
    y = ds.y_ratio[idx]
    scores = np.maximum(ratios[:, 0] - y, y - ratios[:, 2])
    n = len(scores)
    level = min(1.0, float(np.ceil((n + 1) * (1 - alpha)) / n))
    return float(max(np.quantile(scores, level, method="higher"), 0.0))


class DataQualityError(ValueError):
    pass


def assert_node_level(histories: Mapping[Key, Mapping[date, DailyCounts]]) -> None:
    """Refuse to train if every node of an item has the identical order history.

    That pattern means the upstream aggregate ignored node_id and returned all-node totals.
    """
    series_by_item: dict[str, set[tuple]] = {}
    nodes_by_item: dict[str, int] = {}
    for (item_id, _node), hist in histories.items():
        series = tuple(sorted((d, c.order_placed) for d, c in hist.items()))
        series_by_item.setdefault(item_id, set()).add(series)
        nodes_by_item[item_id] = nodes_by_item.get(item_id, 0) + 1
    bad = sorted(
        item for item, distinct in series_by_item.items()
        if nodes_by_item[item] > 1 and len(distinct) == 1 and len(next(iter(distinct))) > 0
    )
    if bad:
        raise DataQualityError(
            f"identical order history across all nodes for {len(bad)} item(s) (e.g. {bad[0]}); "
            "the ingest service is probably not filtering by node_id")
