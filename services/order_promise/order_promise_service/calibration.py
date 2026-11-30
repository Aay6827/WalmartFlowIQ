"""Calibration helpers: do predicted stock probabilities match what happened?"""
from __future__ import annotations

from typing import Sequence


def brier(preds: Sequence[float], outcomes: Sequence[int]) -> float:
    """Mean squared error between predicted probability and the 0/1 outcome (lower is better)."""
    if len(preds) != len(outcomes) or not preds:
        raise ValueError("preds and outcomes must be non-empty and the same length")
    return sum((p - y) ** 2 for p, y in zip(preds, outcomes)) / len(preds)


def reliability(preds: Sequence[float], outcomes: Sequence[int], bins: int = 10) -> list[dict]:
    """Bucket predictions and compare the mean prediction with the observed frequency.

    Predictions of exactly 1.0 fall in the top bucket. Empty buckets are omitted.
    """
    if len(preds) != len(outcomes):
        raise ValueError("preds and outcomes must be the same length")
    buckets: list[list[tuple[float, int]]] = [[] for _ in range(bins)]
    for p, y in zip(preds, outcomes):
        buckets[min(int(p * bins), bins - 1)].append((p, y))
    rows = []
    for i, items in enumerate(buckets):
        if not items:
            continue
        rows.append({"lo": i / bins, "hi": (i + 1) / bins, "n": len(items),
                     "mean_pred": sum(p for p, _ in items) / len(items),
                     "observed": sum(y for _, y in items) / len(items)})
    return rows
