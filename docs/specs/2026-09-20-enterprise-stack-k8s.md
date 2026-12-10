# Enterprise stack on Kubernetes

Status: BUILT 2026-09-20 (running licensed on VM 104 agd-ent-k3s). Phase 3 of `2026-09-20-enterprise-stack-compose.md`. Test target: VM 104 `agd-ent-k3s` (single-node k3s, pve04). Package: `deploy/enterprise-stack-k8s/`.

## Shape

Two Helm releases in one namespace, same service map as the Compose package.

| Release | Source | Contents |
|---|---|---|
| `entstack-platform` | `charts/entstack-platform` (ours) | Postgres 17 StatefulSet with the three-role init script, Redis for n8n and for Infisical, Infisical, otel-collector, AGD Enterprise (PVC), agd + vault Ingress, bootstrap Job |
| `entstack-n8n` | official `n8n-io/n8n-helm-chart` 1.11.0 | main, webhook processor, worker, runner sidecars, n8n + webhook Ingress |

## Decisions

- **n8n stays on the official chart.** AGD's `k8s_mgr` renders that chart from a topology and adopts existing releases by reading `helm get values`. Wrapping n8n in our own templates would break both. Secret names follow `k8s_secrets.py` (`<release>-core`, `-db`, `-runners`, plus `-license`) so the adopted release looks like one AGD deployed.
- **Own StatefulSet for Postgres and plain Deployments for Redis in the lab.** CloudNativePG and a managed Redis are the production overrides (README). Bitnami images changed distribution terms in 2025, so nothing here depends on them.
- **Infisical templated directly** (same image as Compose, our Postgres and Redis) rather than its bundled chart, which brings its own database.
- **One bootstrap.** The Job runs the Compose `bootstrap.py` unchanged from a ConfigMap. Two steps activate only when a kubeconfig is mounted: patch the vault identity into the platform Secret and restart AGD (stdlib HTTPS client against the API server using the kubeconfig's client certificate), then register the cluster in AGD and adopt the n8n release.
- **Secrets are created by `install.sh`, not by Helm**, so a `helm uninstall` never deletes them and a re-run never rotates them. Keys are the env var names that consume them; the Job uses `envFrom`.
- **Sequencing** is install platform (bootstrap off), install n8n, upgrade platform with `bootstrap.enabled=true`, wait for the Job. A new Job per Helm revision makes re-runs explicit.
- **Ingress** is standard `networking.k8s.io/v1` with Traefik annotations (websecure + TLS). Traefik's default certificate stands in for the Compose internal CA; a TLS Secret or cert-manager annotation replaces it.
- **AGD image** is imported into containerd on the lab node (`k3s ctr images import`); a registry is the production path.

## Sizing (lab)

Requests total about 2.3 CPU and 3.5 GiB; limits about 9 GiB. Fits the 4 vCPU / 12 GB VM with one worker. Second worker is `queueMode.workerReplicaCount=2`.

## Open

- AGD Enterprise OTLP receiver (collector default targets in-cluster AGD, lab overrides to CE :3066).
- AGD deploys the n8n release itself from a topology (`/api/k8s/deploy`) instead of `install.sh` installing it; the platform chart then becomes the only thing the installer applies.
- External Secrets Operator seeding of the platform Secret from the stack's Infisical.
