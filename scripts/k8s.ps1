<#
  Helper for the kind + Helm deployment. Run from the repo root with the venv active.
    .\scripts\k8s.ps1 check        show which tools are installed (kind, helm, kubectl, docker)
    .\scripts\k8s.ps1 lint         helm lint + helm template (no cluster needed)
    .\scripts\k8s.ps1 up           create the kind cluster, load the images, helm install
    .\scripts\k8s.ps1 status       pods, jobs and services in namespace flowiq
    .\scripts\k8s.ps1 smoke        smoke test through the gateway on http://127.0.0.1:34107
    .\scripts\k8s.ps1 logs [name]  logs of a deployment (default: bootstrap job)
    .\scripts\k8s.ps1 argocd       install Argo CD and apply deploy\argocd\application.yaml
    .\scripts\k8s.ps1 down         delete the kind cluster (and everything in it)
  Images come from the Compose build (flowiq-app:local etc.), so run `.\scripts\compose.ps1 up` once first.
#>
param([Parameter(Position = 0)][string]$Action = "check", [Parameter(Position = 1)][string]$Arg,
      [string]$ArgoVersion = "stable")
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)
$cluster = "flowiq"; $ns = "flowiq"; $chart = "deploy\helm\flowiq"
$images = "flowiq-app:local", "flowiq-trainer:local", "flowiq-mlflow:local"

function Need($tool) { if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) { throw "$tool is not installed or not on PATH." } }
function Run { $exe, $rest = $args; & $exe @rest; if ($LASTEXITCODE -ne 0) { throw "$exe $($rest -join ' ') failed ($LASTEXITCODE)" } }

switch ($Action) {
  "check" {
    foreach ($t in "docker", "kind", "helm", "kubectl") {
      $c = Get-Command $t -ErrorAction SilentlyContinue
      if ($c) { Write-Host ("{0,-8} OK   {1}" -f $t, $c.Source) } else { Write-Host ("{0,-8} MISSING" -f $t) -ForegroundColor Yellow }
    }
    Write-Host "Install missing ones with winget, e.g.:  winget install Kubernetes.kind Helm.Helm Kubernetes.kubectl"
  }
  "lint" {
    Need helm
    Run helm lint $chart
    Run helm template flowiq $chart --namespace $ns | Out-Null
    Write-Host "helm lint and helm template: OK"
  }
  "up" {
    Need docker; Need kind; Need helm; Need kubectl
    foreach ($i in $images) {
      & docker image inspect $i *> $null
      if ($LASTEXITCODE -ne 0) { throw "Image $i is missing. Run: .\scripts\compose.ps1 up" }
    }
    $existing = & kind get clusters 2>$null
    if ($existing -notcontains $cluster) { Run kind create cluster --name $cluster --config deploy\kind\kind-config.yaml }
    foreach ($i in $images) { Run kind load docker-image $i --name $cluster }
    Run helm upgrade --install flowiq $chart --namespace $ns --create-namespace --wait --timeout 15m
    Write-Host "Deployed. Gateway: http://127.0.0.1:34107   MLflow: http://127.0.0.1:34110"
    Write-Host "Next: .\scripts\k8s.ps1 smoke"
  }
  "status" {
    Need kubectl
    Run kubectl -n $ns get "pods,jobs,svc,pvc"
  }
  "smoke" { python scripts\compose_smoke.py --url http://127.0.0.1:34107 --wait 600 }
  "logs" {
    Need kubectl
    if ($Arg) { Run kubectl -n $ns logs "deploy/$Arg" --tail 100 }
    else { Run kubectl -n $ns logs -l app.kubernetes.io/name=bootstrap --all-containers --tail 60 --prefix }
  }
  "argocd" {
    Need kubectl
    & kubectl create namespace argocd --dry-run=client -o yaml | & kubectl apply -f -
    $url = if ($ArgoVersion -eq "stable") { "https://raw.githubusercontent.com/argoproj/argo-cd/stable/manifests/install.yaml" }
           else { "https://raw.githubusercontent.com/argoproj/argo-cd/$ArgoVersion/manifests/install.yaml" }
    Run kubectl apply -n argocd --server-side --force-conflicts -f $url
    Run kubectl -n argocd rollout status deploy/argocd-server --timeout=300s
    Run kubectl apply -f deploy\argocd\application.yaml
    Write-Host "Argo CD installed. UI: kubectl -n argocd port-forward svc/argocd-server 34120:443  (https://127.0.0.1:34120)"
    Write-Host "Password: kubectl -n argocd get secret argocd-initial-admin-secret -o jsonpath='{.data.password}' | % { [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String(`$_)) }"
    Write-Host "Note: Argo CD syncs from GitHub, so the chart must be pushed first; it reuses the images already loaded in kind."
  }
  "down" { Need kind; Run kind delete cluster --name $cluster }
  default { throw "Unknown action '$Action'. See the header of this script." }
}

