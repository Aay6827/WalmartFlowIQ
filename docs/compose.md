# Running WalmartFlowIQ with Docker Compose

```powershell
.\scripts\compose.ps1 up       # build, then seed + train once, then start everything
.\scripts\compose.ps1 smoke    # 10+ checks through the gateway
.\scripts\compose.ps1 down
```

Startup order is enforced with health checks: event-ingest -> seed (loads 48,970 events and
13,500 inventory snapshots) -> trainer (quantile model, promotion gate, logged to MLflow) ->
forecast -> replenishment / order-promise / copilot -> api-gateway.

| What | Where |
|---|---|
| API gateway | http://127.0.0.1:34007 |
| MLflow UI | http://127.0.0.1:34010 |
| Other services | internal network only |

Redpanda is an add-on (`.\scripts\compose.ps1 replay`): it produces events to a topic and
consumes them back into event-ingest through Redpanda's HTTP proxy. Event-ingest does not need it.

Hardening: read-only root filesystems (except the trainer), all capabilities dropped,
no-new-privileges, non-root user, ports bound to loopback.
