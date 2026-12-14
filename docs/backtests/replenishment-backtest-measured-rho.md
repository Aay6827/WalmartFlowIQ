# Replenishment policy backtest

Generated 2026-12-14 23:18 from `scripts/backtest_replenishment.py`.

## Setup

- Pairs: 150 item-DC pairs (0 excluded for missing forecasts); decision days 2026-10-25 to 2026-11-23 (30 days, 4500 decisions per policy).
- Lead time 4 days (simulated as a rounded normal, std 0.82, same draw for both policies), review period 1 day, target service level 95.0%, lost sales.
- Forecast model version(s): hgbq-2026-11-27-n116550-815be51f-cqr.
- Policy parameters: cross-day correlation 0.07, lead-time std in the safety stock 0.82 days.
- Policy: the service's own `compute()` on the calibrated p10/p50/p90 forecast. Baseline: textbook (s, S) from the trailing 14-day mean and standard deviation at the same z-value.

## Result

| | Policy (forecast-driven) | Baseline (trailing mean/std) |
|---|---|---|
| Order-up-to coverage (target 95.0%) | **97.9%** (97.5%-98.3%) | **81.9%** (80.8%-83.0%) |
| Mean order-up-to level S (units) | 203.9 | 183.4 |
| Fill rate | 98.0% | 90.2% |
| In-stock rate (pair-days without lost sales) | 96.2% | 87.5% |
| Average on-hand per pair (units) | 68.8 | 60.4 |
| Orders placed / units ordered | 1835 / 81072 | 1749 / 83180 |

Policy coverage is above the target (more stock than needed); baseline coverage is below the target (under-protected). Intervals are 95% Wilson intervals.

## Coverage by DC (policy)

| DC | Decisions | Coverage |
|---|---|---|
| DC-BLR | 900 | 97.4% |
| DC-DEL | 900 | 98.7% |
| DC-HYD | 900 | 97.7% |
| DC-KOL | 900 | 97.4% |
| DC-MUM | 900 | 98.3% |

## Reading this honestly

- The policy's safety stock also buffers lead-time variability, which the coverage test (demand only) does not exercise, so coverage above the target is partly by design. The simulation shows the combined effect.
- The baseline cannot see promotions or weekly patterns that the forecast model uses, so part of the gap is by construction of this synthetic data. The baseline's coverage also moves a lot with the test window.
- Coverage is the cleanest test of the safety-stock maths: S is built so that protection-interval demand stays at or below S about as often as the target service level. It needs no inventory simulation.
- The demand is synthetic and the forecast model was trained on the same history, so the test window is not truly out-of-sample. Treat this as a consistency check of the policy on this data, not a production claim.
- Consecutive decision days have overlapping protection intervals, so the days are not independent and the confidence intervals are narrower than they should be.
- The simulation uses lost sales, no pack size or MOQ, no capacity limits and a simple lead-time draw; real replenishment is messier.
- A baseline that carries more stock may reach a higher fill rate; compare fill rate together with average on-hand, not on its own.
