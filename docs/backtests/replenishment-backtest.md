# Replenishment policy backtest

Generated 2026-12-14 09:20 from `scripts/backtest_replenishment.py`.

## Setup

- Pairs: 150 item-DC pairs (0 excluded for missing forecasts); decision days 2026-10-25 to 2026-11-23 (30 days, 4500 decisions per policy).
- Lead time 4 days (simulated as a rounded normal, std 0.82, same draw for both policies), review period 1 day, target service level 95.0%, lost sales.
- Forecast model version(s): hgbq-2026-11-27-n116550-815be51f-cqr.
- Policy parameters: cross-day correlation 0.3, lead-time std in the safety stock 0.82 days.
- Policy: the service's own `compute()` on the calibrated p10/p50/p90 forecast. Baseline: textbook (s, S) from the trailing 14-day mean and standard deviation at the same z-value.

## Result

| | Policy (forecast-driven) | Baseline (trailing mean/std) |
|---|---|---|
| Order-up-to coverage (target 95.0%) | **99.2%** (98.9%-99.4%) | **81.9%** (80.8%-83.0%) |
| Mean order-up-to level S (units) | 217.4 | 183.4 |
| Fill rate | 98.8% | 90.2% |
| In-stock rate (pair-days without lost sales) | 97.8% | 87.5% |
| Average on-hand per pair (units) | 81.4 | 60.4 |
| Orders placed / units ordered | 1820 / 81308 | 1749 / 83180 |

Policy coverage is above the target (more stock than needed); baseline coverage is below the target (under-protected). Intervals are 95% Wilson intervals.

## Coverage by DC (policy)

| DC | Decisions | Coverage |
|---|---|---|
| DC-BLR | 900 | 99.2% |
| DC-DEL | 900 | 99.3% |
| DC-HYD | 900 | 99.1% |
| DC-KOL | 900 | 99.1% |
| DC-MUM | 900 | 99.3% |

## Service-level sweep

Both policies re-run at several target service levels on the same forecasts, so they can be compared at equal stock instead of at whatever each one happened to carry.

| Target | Policy coverage | Policy fill | Policy in-stock | Policy on-hand | Baseline coverage | Baseline fill | Baseline in-stock | Baseline on-hand |
|---|---|---|---|---|---|---|---|---|
| 80.0% | 91.1% | 94.3% | 90.5% | 47.9 | 71.6% | 85.4% | 82.4% | 44.3 |
| 85.0% | 94.8% | 96.1% | 93.2% | 55.2 | 74.5% | 86.8% | 84.4% | 47.8 |
| 90.0% | 97.4% | 97.6% | 95.6% | 65.3 | 77.8% | 88.3% | 86.2% | 52.6 |
| 93.0% | 98.6% | 98.4% | 96.9% | 73.7 | 79.7% | 89.4% | 86.6% | 56.8 |
| 95.0% | 99.2% | 98.8% | 97.8% | 81.4 | 81.9% | 90.2% | 87.5% | 60.4 |
| 97.0% | 99.6% | 99.3% | 98.6% | 92.2 | 83.9% | 91.4% | 89.0% | 65.4 |
| 99.0% | 99.9% | 99.8% | 99.5% | 114.1 | 87.4% | 93.0% | 90.9% | 75.9 |

Average on-hand per pair needed to reach a fill rate (linear interpolation along each curve; n/a when the target lies outside the sweep):

| Fill rate | Policy | Baseline |
|---|---|---|
| 95.0% | 50.9 | n/a |
| 98.0% | 69.5 | n/a |
| 99.0% | 85.4 | n/a |

## Reading this honestly

- The policy's safety stock also buffers lead-time variability, which the coverage test (demand only) does not exercise, so coverage above the target is partly by design. The simulation shows the combined effect.
- The baseline cannot see promotions or weekly patterns that the forecast model uses, so part of the gap is by construction of this synthetic data. The baseline's coverage also moves a lot with the test window.
- Coverage is the cleanest test of the safety-stock maths: S is built so that protection-interval demand stays at or below S about as often as the target service level. It needs no inventory simulation.
- The demand is synthetic and the forecast model was trained on the same history, so the test window is not truly out-of-sample. Treat this as a consistency check of the policy on this data, not a production claim.
- Consecutive decision days have overlapping protection intervals, so the days are not independent and the confidence intervals are narrower than they should be.
- The simulation uses lost sales, no pack size or MOQ, no capacity limits and a simple lead-time draw; real replenishment is messier.
- A baseline that carries more stock may reach a higher fill rate; compare fill rate together with average on-hand, not on its own.
