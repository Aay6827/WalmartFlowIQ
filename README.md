# WalmartFlowIQ

An AI forecast-to-fulfilment platform for eCommerce supply chain: demand forecasts with calibrated uncertainty feed replenishment, allocation and order-promise decisions, deployed with Docker Compose and Kubernetes (Helm, Argo CD), and watched with Prometheus and Grafana.

Everything runs on synthetic data on one laptop. The numbers below were measured on that setup, and the limits are listed at the end.

## What it does

```
events -> event-ingest -> feature -> forecast -> replenishment -> allocation -> order-promise
                                          \________________ copilot ________________/
                          all public traffic enters through api-gateway
```

| Service | Port (Compose / local) | Role |
|---|---|---|
| event-ingest | 34000 | Receives order and inventory events |
| feature | 34001 | Builds demand features |
| forecast | 34002 | Quantile forecasts (p10/p50/p90), conformally calibrated |
| replenishment | 34003 | Periodic-review (s, S) policy from the forecast distribution |
| allocation | 34004 | Allocates stock across distribution centres |
| order-promise | 34005 | Delivery promise from stock and lead times |
| copilot | 34006 | Natural-language view over the other services |
| api-gateway | 34007 | Single entry point, API key, rate limit (50/s, burst 100) |

Supporting: MLflow (34010 on Compose), Prometheus (34090), Grafana (34030). On the kind cluster the gateway is on 34107 and MLflow on 34110.

## Forecast quality

HistGradientBoosting quantile model with conformalised quantile regression (CQR) calibration, evaluated against a seasonal-naive baseline:

- WAPE **0.349** against **0.5205** for seasonal-naive.
- p10-p90 interval coverage **80.5%** after calibration (nominal 80%).

## Replenishment backtest

`scripts/backtest_replenishment.py` replays 30 days of decisions for 150 item-DC pairs (4,500 decisions per policy) through the gateway, using the service's own policy code, and compares it with a textbook (s, S) baseline built from the trailing 14-day mean and standard deviation at the same target service level (95%). Full reports are in [`docs/backtests`](docs/backtests).

| | Policy, default (rho 0.3) | Policy, measured (rho 0.07) | Baseline |
|---|---|---|---|
| Order-up-to coverage | 99.2% | 97.9% | 81.9% |
| Fill rate | 98.8% | 98.0% | 90.2% |
| In-stock rate | 97.8% | 96.2% | 87.5% |
| Average on-hand per pair | 81.4 | 68.8 | 60.4 |

What the tests showed:

- **At equal stock the policy wins.** Sweeping the target service level, the policy at 90% and the baseline at 97% carry about the same stock (65.3 and 65.4 units per pair). The policy reaches 97.6% fill against 91.4%. The baseline never reaches 95% fill within the sweep (best 93.0% fill on 75.9 units at a 99% target).
- **The baseline's weakness follows the demand level.** Demand was high in the last week of October and first week of November, then fell by about 25%. The trailing mean lagged: coverage 55.9% and 78.1% in the first two weeks, 92-97% afterwards. The policy stayed at 98.7-100% every week. A 14-day run over only the calm weeks made the baseline look fine, so the window matters. See [`diagnostics.md`](docs/backtests/diagnostics.md).
- **The default cross-day correlation of 0.3 was too high for this data.** The measured correlation of forecast errors is about 0.07. Using it cut average stock by 15% (81.4 to 68.8) for 0.8 points of fill. Coverage stays above the 95% target because the safety stock also buffers lead-time variability, which a demand-only coverage test does not exercise.
- **Removing both the correlation term and the lead-time term under-protects** (93.8% coverage), so the extras are doing real work. That ablation changed both at once and does not separate them.

## Deployment

**Docker Compose** is described in [`docs/compose.md`](docs/compose.md). Only the gateway is published (34007). The smoke test passes **12/12** (`python scripts\compose_smoke.py`).

**Kubernetes** runs on kind with a Helm chart in `deploy/helm/flowiq` ([`docs/kubernetes.md`](docs/kubernetes.md)):

```powershell
.\scripts\k8s.ps1 check     # tools present
.\scripts\k8s.ps1 lint      # helm lint
.\scripts\k8s.ps1 up        # cluster, images, install
.\scripts\k8s.ps1 status
.\scripts\k8s.ps1 smoke     # same 12 checks against http://127.0.0.1:34107
.\scripts\k8s.ps1 down
```

- A bootstrap Job generates data, seeds the services and trains the model; the forecast service waits for the trained-model marker.
- Pods run as non-root (uid 10001) with a read-only root filesystem, all capabilities dropped and the RuntimeDefault seccomp profile. The namespace enforces the `baseline` Pod Security level and warns on `restricted`.
- NetworkPolicies are included; kind's default network plugin may not enforce them.
- The smoke test passed 12/12 on kind, including after the GitOps change below.

**GitOps with Argo CD.** The Application `flowiq` tracks `deploy/helm/flowiq` with automated prune and self-heal. To prove the loop, a Git commit changing the gateway rate limit from 50 to 60 rolled out with no `helm` or `kubectl` command, and a revert commit rolled it back; the smoke test passed afterwards. Argo CD owns the workloads, so changes go through Git.

**CI** (GitHub Actions): unit tests, Prometheus alert-rule tests with `promtool`, and a `helm-chart` job running `helm lint`, `helm template` and `kubeconform`.

## Observability and incident drill

Prometheus scrapes every service; Grafana has a provisioned dashboard; 11 alert rules are unit-tested with `promtool` (see [`docs/monitoring.md`](docs/monitoring.md)). A forecast-outage drill and its report (INC-001) are in [`docs/incidents`](docs/incidents).

## Tests

```powershell
python -m pytest libs -q
```

## Limits

- **Synthetic data, in-sample model.** The forecast model was trained on the same history the backtest replays, so errors are probably smaller than they would be out of sample. Treat the backtest as a consistency check of the policy, not a production claim.
- **Overlapping decisions.** Consecutive decision days share protection intervals, so the confidence intervals in the backtest are narrower than they should be.
- **Simplified simulation.** Lost sales, Gaussian lead times, no pack size, MOQ or capacity limits.
- **The baseline cannot see promotions or weekly patterns** the model uses, so part of the gap is by construction of the synthetic data.
- **One laptop, one drill run.** The incident drill was run once and covers only a forecast outage. INC-001 recorded about 4 s degraded latency on the overview and promise endpoints that I have not diagnosed; adding timeouts and circuit breakers on the replenishment and order-promise calls to forecast is the open action item.
- **Resource headroom.** kind on an 8 GB Docker VM needed all unrelated containers stopped; with about 50 other containers running, the API server and MLflow health probes timed out.
- **Terraform in `infra/terraform` has not been validated.**
