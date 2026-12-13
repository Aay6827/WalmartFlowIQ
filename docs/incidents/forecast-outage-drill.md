# Forecast outage drill

Run at 2026-12-13 18:59:36 against the Compose stack. Load: 2.0 requests/s through the gateway, mixed across overview, promise, ask, allocate and direct forecast calls. Baseline 60.0 s, outage 120.0 s, recovery 120.0 s.

## Invariants

| | Check | Result |
|---|---|---|
| PASS | Gateway never returns 5xx for overview, promise, ask or allocation during the outage | 190/190 succeeded |
| PASS | Every overview that starts during the outage is HTTP 200 and marked degraded | 45/45 (2 in flight at the stop excluded) |
| PASS | Allocation (inventory only) is unaffected by the forecast outage | 48/48 created |
| PASS | Direct forecast calls fail with 502/503 and never return a stale 200 | codes [502, 503] |
| PASS | Once the breaker is open, forecast calls fail fast (p95 under 250 ms) | p95 31 ms over 38 calls |
| PASS | The forecast circuit breaker opened during the outage | opened 7.1s after stop |
| PASS | Overview returns to fully healthy after the restart | first healthy overview 13.9s after start |
| PASS | The ServiceDown alert for forecast fires within 60 s of the stop | fired 26.7s after stop |
| PASS | The ServiceDown alert resolves after recovery | resolved 12.3s after start |

## Timings

- breaker_opened_at: 67.1
- alert_fired_at: 86.7
- alert_resolved_at: 192.3
- t_stop_s: 60.0
- t_start_s: 180.0
- stack_healthy_s_after_start: 10.5

## Requests by phase

| Phase | Kind | n | Status codes | p50 ms | p95 ms | Degraded |
|---|---|---|---|---|---|---|
| baseline | overview | 24 | {'200': 24} | 786.2 | 1541.4 | 0 |
| baseline | promise | 24 | {'200': 24} | 569.8 | 1081.8 | 0 |
| baseline | ask | 24 | {'200': 24} | 49.0 | 101.5 | 0 |
| baseline | allocate | 24 | {'201': 24} | 71.8 | 160.4 | 0 |
| baseline | forecast | 24 | {'200': 24} | 214.7 | 342.8 | 0 |
| outage | overview | 47 | {'200': 47} | 3974.1 | 4167.7 | 46 |
| outage | promise | 47 | {'200': 47} | 3936.0 | 4022.8 | 46 |
| outage | ask | 48 | {'200': 48} | 58.0 | 152.9 | 0 |
| outage | allocate | 48 | {'201': 48} | 80.5 | 357.5 | 0 |
| outage | forecast | 48 | {'502': 10, '503': 38} | 12.7 | 3902.6 | 0 |
| recovery | overview | 50 | {'200': 50} | 1316.9 | 5744.5 | 6 |
| recovery | promise | 50 | {'200': 50} | 1011.5 | 5257.4 | 7 |
| recovery | ask | 49 | {'200': 49} | 61.0 | 316.1 | 0 |
| recovery | allocate | 49 | {'201': 49} | 101.4 | 583.3 | 0 |
| recovery | forecast | 49 | {'503': 2, '200': 47} | 253.6 | 4377.4 | 0 |
