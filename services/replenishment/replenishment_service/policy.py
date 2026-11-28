"""Replenishment policy: periodic-review (s, S) driven by calibrated quantile forecasts.

Inputs are per-day (p10, p50, p90) demand forecasts and the current inventory position.
Safety stock covers demand uncertainty over the protection interval (lead time + review
period) plus lead-time variability.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from statistics import NormalDist
from typing import Sequence

_Z90 = NormalDist().inv_cdf(0.9)


class InsufficientForecast(ValueError):
    pass


@dataclass(frozen=True)
class PolicyParams:
    lead_time_days: int = 4
    review_period_days: int = 1
    service_level: float = 0.95
    lead_time_std_days: float = 0.82
    correlation: float = 0.3
    pack_size: int = 1
    moq: int = 0


@dataclass(frozen=True)
class Position:
    on_hand: int
    in_transit: int
    reserved: int

    @property
    def inventory_position(self) -> int:
        return self.on_hand - self.reserved + self.in_transit


@dataclass(frozen=True)
class PolicyResult:
    action: str  # "order" | "hold"
    safety_stock: int
    reorder_point: int
    order_up_to: int
    inventory_position: int
    order_qty: int
    mean_daily_demand: float
    days_of_cover: float | None
    reason: str


def swanson_mean(p10: float, p50: float, p90: float) -> float:
    """Swanson's 30-40-30 rule: mean estimate from P10/P50/P90 of a skewed distribution."""
    return 0.3 * p10 + 0.4 * p50 + 0.3 * p90


def sigma_from_interval(p10: float, p90: float) -> float:
    """Normal-equivalent standard deviation of a p10-p90 interval."""
    return max(p90 - p10, 0.0) / (2 * _Z90)


def _validate(p: PolicyParams) -> None:
    if not 1 <= p.lead_time_days <= 21:
        raise ValueError("lead_time_days must be between 1 and 21")
    if not 1 <= p.review_period_days <= 7:
        raise ValueError("review_period_days must be between 1 and 7")
    if not 0.5 <= p.service_level <= 0.999:
        raise ValueError("service_level must be between 0.5 and 0.999")
    if p.lead_time_std_days < 0 or not 0 <= p.correlation <= 1:
        raise ValueError("lead_time_std_days must be >= 0 and correlation within [0, 1]")
    if p.pack_size < 1 or p.moq < 0:
        raise ValueError("pack_size must be >= 1 and moq >= 0")


def compute(points: Sequence[tuple[float, float, float]], position: Position,
            params: PolicyParams) -> PolicyResult:
    _validate(params)
    lead, review = params.lead_time_days, params.review_period_days
    protection = lead + review
    if len(points) < protection:
        raise InsufficientForecast(f"forecast has {len(points)} points; need {protection}")

    means = [swanson_mean(*p) for p in points[:protection]]
    sigmas = [sigma_from_interval(p[0], p[2]) for p in points[:protection]]
    mu_lead, mu_protection = sum(means[:lead]), sum(means)
    daily = mu_protection / protection

    rho = params.correlation
    var_demand = (1 - rho) * sum(s * s for s in sigmas) + rho * sum(sigmas) ** 2
    sigma = math.sqrt(var_demand + (daily * params.lead_time_std_days) ** 2)
    safety = NormalDist().inv_cdf(params.service_level) * sigma

    safety_stock = math.ceil(safety)
    reorder_point = math.ceil(mu_lead + safety)
    order_up_to = math.ceil(mu_protection + safety)
    ip = position.inventory_position
    cover = ip / daily if daily > 0 else None

    action, qty = "hold", 0
    if ip <= reorder_point:
        raw = order_up_to - ip
        if raw > 0:
            qty = max(raw, params.moq)
            qty = math.ceil(qty / params.pack_size) * params.pack_size
            action = "order"

    if action == "order":
        reason = (f"inventory position {ip} is at or below reorder point {reorder_point}: order {qty} "
                  f"to reach {order_up_to} (service level {params.service_level:.0%}, "
                  f"lead time {lead}d, review {review}d)")
    else:
        cover_text = f"{cover:.1f} days of cover" if cover is not None else "no forecast demand"
        reason = f"inventory position {ip} is above reorder point {reorder_point} ({cover_text}): hold"

    return PolicyResult(action, safety_stock, reorder_point, order_up_to, ip, qty,
                        daily, cover, reason)