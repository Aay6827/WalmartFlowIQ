"""Point-in-time demand features shared by the feature service and model training.

Only days strictly before `as_of` are read, so a forecast made at `as_of` can never
see the future. Days with no events count as zero demand.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from statistics import fmean, pstdev
from typing import Mapping

from .calendar import PromoCalendar

MIN_HISTORY_DAYS = 28
MAX_HORIZON_DAYS = 28

FEATURE_NAMES: tuple[str, ...] = (
    "horizon_days", "dow", "is_weekend", "day_of_month", "is_festive", "is_promo",
    "orders_lag_1", "orders_lag_7", "orders_lag_14",
    "orders_mean_7", "orders_mean_28", "orders_std_7",
    "carts_mean_7", "searches_mean_7", "cancel_rate_7", "cart_to_order_7",
)


@dataclass(frozen=True)
class DailyCounts:
    search: int = 0
    add_to_cart: int = 0
    order_placed: int = 0
    order_cancelled: int = 0


_ZERO = DailyCounts()


class InsufficientHistory(ValueError):
    pass


def _series(history: Mapping[date, DailyCounts], as_of: date, n: int, attr: str) -> list[int]:
    """Values for as_of-1, as_of-2, ..., as_of-n (most recent first)."""
    return [getattr(history.get(as_of - timedelta(days=k), _ZERO), attr) for k in range(1, n + 1)]


def build_features(history: Mapping[date, DailyCounts], history_start: date, as_of: date,
                   target_date: date, item_id: str, calendar: PromoCalendar) -> dict[str, float]:
    if target_date < as_of:
        raise ValueError("target_date must not precede as_of")
    steps = (target_date - as_of).days
    if steps >= MAX_HORIZON_DAYS:
        raise ValueError(f"target_date is {steps} days ahead; maximum is {MAX_HORIZON_DAYS - 1}")
    if (as_of - history_start).days < MIN_HISTORY_DAYS:
        raise InsufficientHistory(
            f"need {MIN_HISTORY_DAYS} days of history before {as_of}, data starts {history_start}")

    orders28 = _series(history, as_of, 28, "order_placed")
    orders7 = orders28[:7]
    carts7 = _series(history, as_of, 7, "add_to_cart")
    searches7 = _series(history, as_of, 7, "search")
    cancelled7 = _series(history, as_of, 7, "order_cancelled")
    orders_sum7, carts_sum7 = sum(orders7), sum(carts7)

    feats = {
        "horizon_days": float(steps),
        "dow": float(target_date.weekday()),
        "is_weekend": float(target_date.weekday() >= 5),
        "day_of_month": float(target_date.day),
        "is_festive": float(calendar.is_festive(target_date)),
        "is_promo": float(calendar.is_promo(item_id, target_date)),
        "orders_lag_1": float(orders28[0]),
        "orders_lag_7": float(orders28[6]),
        "orders_lag_14": float(orders28[13]),
        "orders_mean_7": fmean(orders7),
        "orders_mean_28": fmean(orders28),
        "orders_std_7": pstdev(orders7),
        "carts_mean_7": fmean(carts7),
        "searches_mean_7": fmean(searches7),
        "cancel_rate_7": sum(cancelled7) / orders_sum7 if orders_sum7 else 0.0,
        "cart_to_order_7": orders_sum7 / carts_sum7 if carts_sum7 else 0.0,
    }
    assert tuple(feats) == FEATURE_NAMES
    return feats


def to_vector(features: Mapping[str, float]) -> list[float]:
    return [float(features[name]) for name in FEATURE_NAMES]