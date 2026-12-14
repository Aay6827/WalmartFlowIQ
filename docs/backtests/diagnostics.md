# Replenishment backtest diagnostics

Generated 2026-12-14 23:18 from `scripts/backtest_diagnostics.py`, using the cached forecasts of the backtest (2026-10-25 to 2026-11-23, 4500 item-DC decisions).

## Coverage by week of the test window

Target 95%. Mean forecast = expected demand over the protection interval (policy: sum of Swanson means; baseline: trailing 14-day mean x interval).

| Week | Days | Policy coverage | Baseline coverage (95% CI) | Actual demand | Policy mean forecast | Baseline mean forecast |
|---|---|---|---|---|---|---|
| 1 | 2026-10-25 to 2026-10-31 | 98.7% | 55.9% (52.9%-58.9%) | 158.6 | 158.6 | 120.4 |
| 2 | 2026-11-01 to 2026-11-07 | 99.3% | 78.1% (75.5%-80.5%) | 155.6 | 158.4 | 140.4 |
| 3 | 2026-11-08 to 2026-11-14 | 99.5% | 97.2% (96.1%-98.1%) | 122.1 | 127.4 | 155.4 |
| 4 | 2026-11-15 to 2026-11-21 | 99.1% | 92.5% (90.7%-93.9%) | 118.5 | 120.4 | 136.2 |
| 5 | 2026-11-22 to 2026-11-23 | 100.0% | 95.7% (92.7%-97.5%) | 107.2 | 109.3 | 123.8 |

If the baseline's forecast sits below actual demand in the weeks where its coverage drops, the cause is a demand level the trailing mean lags behind, not noise.

## Cross-day forecast-error correlation

Errors are actual minus the Swanson mean, divided by the forecast's own sigma, for each day of the protection interval.

- Average pairwise correlation between days in one window: **0.073**
- By lag (days apart): 1: 0.075, 2: 0.083, 3: 0.063, 4: 0.053
- Implied rho from the variance of the summed error: **-0.023** (variance of the interval error 1214.7; independent days predict 1335.5; fully correlated 6545.7). The policy default is 0.3.
- Standardised error mean -0.030, std 0.944 (1.0 means the sigma is right).
- Forecast bias over the interval: -1.8%. Daily p10-p90 coverage: 84.2%.

Caveat: the model was trained on this history, so these errors are in-sample and probably smaller than out-of-sample errors would be. Treat the measured rho as an estimate for this data, not a constant.
