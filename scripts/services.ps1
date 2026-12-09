param([ValidateSet("start", "stop", "status")][string]$Action = "status")

$root = Split-Path -Parent $PSScriptRoot
$activate = Join-Path $root ".venv\Scripts\Activate.ps1"
$services = @(
    @{ Name = "event-ingest";  Port = 34000; App = "event_ingest.main:get_app" },
    @{ Name = "feature";       Port = 34001; App = "feature_service.main:get_app" },
    @{ Name = "forecast";      Port = 34002; App = "forecast_service.main:get_app" },
    @{ Name = "replenishment"; Port = 34003; App = "replenishment_service.main:get_app" },
    @{ Name = "allocation";    Port = 34004; App = "allocation_service.main:get_app" },
    @{ Name = "order-promise"; Port = 34005; App = "order_promise_service.main:get_app" },
    @{ Name = "copilot";       Port = 34006; App = "copilot_service.main:get_app" },
    @{ Name = "api-gateway";   Port = 34007; App = "api_gateway_service.main:get_app" }
)

foreach ($s in $services) {
    $listener = Get-NetTCPConnection -LocalPort $s.Port -State Listen -ErrorAction SilentlyContinue |
        Select-Object -First 1

    if ($Action -eq "start") {
        if ($listener) {
            Write-Host "$($s.Name): already listening on $($s.Port) (pid $($listener.OwningProcess))"
        } else {
            $cmd = "Set-Location '$root'; . '$activate'; " +
                   "`$host.UI.RawUI.WindowTitle = '$($s.Name) :$($s.Port)'; " +
                   "uvicorn $($s.App) --factory --port $($s.Port)"
            Start-Process powershell -ArgumentList "-NoExit", "-Command", $cmd
            Write-Host "$($s.Name): starting on $($s.Port)"
        }
    }
    elseif ($Action -eq "stop") {
        if ($listener) {
            Stop-Process -Id $listener.OwningProcess -Force
            Write-Host "$($s.Name): stopped (pid $($listener.OwningProcess))"
        } else {
            Write-Host "$($s.Name): not running"
        }
    }
    else {
        if ($listener) {
            try {
                $h = Invoke-RestMethod "http://127.0.0.1:$($s.Port)/healthz" -TimeoutSec 3
                Write-Host "$($s.Name): UP  $($h | ConvertTo-Json -Compress)"
            } catch {
                Write-Host "$($s.Name): listening but /healthz failed"
            }
        } else {
            Write-Host "$($s.Name): DOWN"
        }
    }
}