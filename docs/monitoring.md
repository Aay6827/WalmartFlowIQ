# Monitoring and incident drill

Start: `.\scripts\compose.ps1 up`, then `.\scripts\compose.ps1 monitor`.
Prometheus: http://127.0.0.1:34090 · Grafana: http://127.0.0.1:34030 (admin / `flowiq-local`, override with `GRAFANA_ADMIN_PASSWORD`). Both bind to loopback only.

## What is in the repo
- `monitoring/prometheus/prometheus.yml` scrapes the 8 services every 5 s.
- `monitoring/prometheus/alerts.yml` has 11 alerts (service down, gateway 5xx, p95 latency, breaker open, rate limiting, degraded overview, no model, degraded promise quotes, promise-confidence drift, ungrounded copilot answers, upstream errors).
- `monitoring/prometheus/tests/alerts_test.yml` holds promtool unit tests; CI runs `check config`, `check rules` and `test rules`.
- `monitoring/grafana/` holds the provisioned datasource and the 19-panel `flowiq-overview` dashboard, as code.
- `libs/flowiq_common/tests/test_monitoring_files.py` fails if a dashboard or alert references a metric no service exports.

## Incident drill
`.\scripts\compose.ps1 drill` sends mixed traffic through the gateway at 2 rps (60 s baseline), stops the forecast service (120 s), restarts it (120 s), and checks 9 invariants about degradation, breaker behaviour, alert timing and recovery. It writes `docs/incidents/forecast-outage-drill.md` and `.json` from the measured numbers.

## Limits
- "Drift" is a proxy: mean promise confidence, not a true coverage metric.
- Traffic is synthetic and the stack runs on one machine, so latencies are indicative only.

## Why 2 requests per second
`python scripts/latency_probe.py` measures what the stack sustains on a laptop: overview tops out near
1.4 req/s and promise near 2.2 req/s, and adding concurrency only lengthens the queue. A first drill at
10 req/s overloaded the stack before any fault was injected, so its results meant nothing. The drill now
checks that the baseline is healthy and aborts, touching nothing, if it is not.

The report of the run is in `docs/incidents/INC-001-forecast-outage-drill.md`.
