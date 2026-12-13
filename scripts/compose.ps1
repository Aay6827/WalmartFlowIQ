<#
  Helper for the Compose stack. Run from the repo root with the venv active.
    .\scripts\compose.ps1 up        stop local services, check data, build and start the stack
    .\scripts\compose.ps1 smoke     run the smoke test against the gateway
    .\scripts\compose.ps1 status    container state
    .\scripts\compose.ps1 logs [service]
    .\scripts\compose.ps1 replay    produce events to Redpanda and consume them into ingest
    .\scripts\compose.ps1 monitor   start Prometheus (34090) and Grafana (34030)
    .\scripts\compose.ps1 drill     stop the forecast service under load and write docs\incidents\ report
    .\scripts\compose.ps1 down      stop the stack (keeps volumes)
    .\scripts\compose.ps1 reset     stop the stack and DELETE its volumes (data, models, MLflow)
#>
param([Parameter(Position = 0)][string]$Action = "status", [Parameter(Position = 1)][string]$Arg)
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)

function Invoke-Docker { & docker @args; if ($LASTEXITCODE -ne 0) { throw "docker $($args -join ' ') failed ($LASTEXITCODE)" } }

switch ($Action) {
  "up" {
    & docker info *> $null
    if ($LASTEXITCODE -ne 0) { throw "Docker is not running. Start Docker Desktop and wait until it says Engine running." }
    foreach ($f in "catalog.json", "promos.json", "events.jsonl", "inventory.jsonl") {
      if (-not (Test-Path "data\synth\$f")) { throw "data\synth\$f is missing. Run: python -m flowiq_datagen --out data\synth" }
    }
    if (Test-Path scripts\services.ps1) { & .\scripts\services.ps1 stop | Out-Null }   # free ports 34000-34007
    # Build one image at a time: parallel pip downloads inside Docker timed out on slow links.
    $env:COMPOSE_PARALLEL_LIMIT = "1"
    Invoke-Docker compose build event-ingest     # flowiq-app:local, shared by all 8 services
    Invoke-Docker compose build trainer          # adds the MLflow client
    Invoke-Docker compose build mlflow
    Invoke-Docker compose up -d
    Write-Host "Started. Seeding and training run once (a few minutes). Check with:  .\scripts\compose.ps1 smoke"
  }
  "smoke"  { python scripts\compose_smoke.py }
  "status" { Invoke-Docker compose --profile streaming ps -a }
  "logs"   { if ($Arg) { Invoke-Docker compose logs --tail 100 $Arg } else { Invoke-Docker compose logs --tail 40 } }
  "replay" { Invoke-Docker compose --profile streaming up -d --wait redpanda
             & docker compose --profile streaming exec -T redpanda rpk topic create flowiq.demand-events -p 1 -r 1
             Invoke-Docker compose --profile streaming run --rm replay }
  "monitor" { Invoke-Docker compose --profile monitoring up -d --wait prometheus grafana
              Write-Host "Prometheus http://127.0.0.1:34090   Grafana http://127.0.0.1:34030 (admin / flowiq-local)" }
  "drill"   { python scripts\run_incident_drill.py }
  "down"   { Invoke-Docker compose --profile streaming --profile monitoring down }
  "reset"  { Invoke-Docker compose --profile streaming --profile monitoring down -v }
  default  { throw "Unknown action '$Action'. Use up, smoke, status, logs, replay, monitor, drill, down or reset." }
}
