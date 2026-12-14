# Kubernetes (kind + Helm + Argo CD)

The Helm chart in `deploy/helm/flowiq` runs the same eight services, MLflow and the seed/train step as `docker-compose.yml`,
using the same images and environment. A test (`test_k8s_chart.py`) compares each service's module, port and environment
with the Compose file so the two cannot drift.

## Run it locally

```powershell
.\scripts\compose.ps1 up        # builds the three images once
.\scripts\compose.ps1 down      # optional: free the Compose ports (kind uses 34107 and 34110, so both can run)
.\scripts\k8s.ps1 check
.\scripts\k8s.ps1 lint
.\scripts\k8s.ps1 up
.\scripts\k8s.ps1 smoke
```

Gateway: `http://127.0.0.1:34107`, MLflow: `http://127.0.0.1:34110`. `.\scripts\k8s.ps1 down` deletes the cluster.

## Design

- **Bootstrap Job** named with a hash of its inputs. Init containers run in order: fix permissions, generate data, wait for
  the services, seed, then the trainer writes `/models/.trained-<hash>`. The forecast pod waits for that marker.
- **Security**: non-root uid 10001, read-only root filesystem, all capabilities dropped, RuntimeDefault seccomp.
  Namespace labels enforce the `baseline` Pod Security level and warn on `restricted`.
- **Argo CD** (`deploy/argocd/application.yaml`) syncs the chart from GitHub with prune and self-heal. No Argo hooks are used.

## Verified

`helm lint` passes, `test_k8s_chart.py` passes (14 tests including a real `helm template` render), and the Compose smoke
test passes 12/12 against the kind cluster on `http://127.0.0.1:34107` (gateway health, forecast-backed overview, promise
quote, copilot, idempotent allocation, validation errors, metrics, internal ports not published).

## Resource note (found the hard way)

On the 8 CPU / ~7.6 GB Docker VM used for development, the first install failed while ~50 containers from other projects
and a second kind cluster were running. The API server hit TLS handshake timeouts and MLflow's `/health` timed out against
Kubernetes' default 1 s probe timeout, so the startup probe killed it and the bootstrap Job (which waits for MLflow) never
progressed. Two fixes: MLflow probes now use `timeoutSeconds: 5`, and the documented way to run this stack is with other
heavy containers stopped. After a Docker Desktop restart, run `kind export kubeconfig --name flowiq` because the API
server's host port can change. A killed `helm upgrade --wait` leaves the release in `pending-upgrade`; deleting that
revision's `sh.helm.release.v1.flowiq.vN` Secret clears it without touching workloads.

## Limits (be honest about these)

- Not yet run in CI on a real cluster: the CI job only lints and validates rendered manifests.
- Single node only: forecast and the bootstrap Job share a ReadWriteOnce volume.
- NetworkPolicies are included but kind's default CNI may not enforce them.
- No registry: images are loaded with `kind load`. Argo CD therefore needs the images already in the cluster.
- Datagen inside the cluster is assumed to be deterministic and equal to the local data.
