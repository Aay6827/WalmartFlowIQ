"""Pure promise logic: dispatch calendar, stock risk and delivery confidence."""
from __future__ import annotations

import math
from datetime import date, datetime, time, timedelta, timezone

# India Standard Time as a fixed offset (zoneinfo needs tzdata, which Windows lacks).
IST = timezone(timedelta(hours=5, minutes=30))
CUTOFF = time(14, 0)  # orders placed at or after this local time ship the next dispatch day

# Probability that a shipment arrives on its promised day, by transit days.
# These are assumptions for the simulation, not measured carrier performance.
ON_TIME_BY_TRANSIT: dict[int, float] = {1: 0.98, 2: 0.96, 3: 0.93}
ON_TIME_DEFAULT = 0.90

LOW_CONFIDENCE = 0.80  # below this the promise gets one buffer day
Z_P90 = 1.2815515655446004  # p10..p90 spans 2 * Z_P90 standard deviations

# Used only when the forecast service is unavailable.
FALLBACK_COMFORT_MULTIPLE = 5
FALLBACK_COMFORT_P = 0.90
FALLBACK_TIGHT_P = 0.75


def order_date(requested_at: datetime) -> date:
    return requested_at.astimezone(IST).date()


def ship_date(requested_at: datetime) -> date:
    """First dispatch day: today before the cutoff, otherwise tomorrow; never a Sunday."""
    local = requested_at.astimezone(IST)
    day = local.date()
    if local.time() >= CUTOFF:
        day += timedelta(days=1)
    if day.weekday() == 6:
        day += timedelta(days=1)
    return day


def normal_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def on_time_probability(transit_days: int) -> float:
    return ON_TIME_BY_TRANSIT.get(transit_days, ON_TIME_DEFAULT)


def demand_until_dispatch(points: list[dict]) -> tuple[float, float]:
    """Expected demand and its standard deviation over the given forecast days.

    Sigma per day comes from the p10..p90 width; days are treated as independent.
    """
    mean = sum(float(p["p50"]) for p in points)
    variance = sum(((float(p["p90"]) - float(p["p10"])) / (2 * Z_P90)) ** 2 for p in points)
    return mean, math.sqrt(variance)


def stock_probability(available: int, quantity: int, mean: float, sigma: float) -> float:
    """P(stock is still there when this order is picked) given demand ahead of it."""
    spare = available - quantity
    if spare < 0:
        return 0.0
    if sigma <= 1e-9:
        return 1.0 if mean <= spare else 0.0
    return normal_cdf((spare - mean) / sigma)


def fallback_stock_probability(available: int, quantity: int) -> float:
    """Coarse stock confidence from the snapshot alone (no forecast available)."""
    spare = available - quantity
    if spare < 0:
        return 0.0
    return FALLBACK_COMFORT_P if spare >= FALLBACK_COMFORT_MULTIPLE * quantity else FALLBACK_TIGHT_P
