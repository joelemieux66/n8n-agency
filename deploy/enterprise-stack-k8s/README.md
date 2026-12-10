# Enterprise stack on Kubernetes

The Compose package (`../enterprise-stack/`) as two Helm releases in one namespace:

| Release | Chart | Holds |
|---|---|---|
| `entstack-platform` | `charts/entstack-platform` (this repo, version 0.1.0) | Postgres 17 StatefulSet with three roles and databases, Redis for n8n and for Infisical, Infisical, OpenTelemetry collector, n8n Agency (`entstack-agd`), the `agd` and `vault` Ingress, the bootstrap Job |
| `entstack-n8n` | `oci://ghcr.io/n8n-io/n8n-helm-chart/n8n` 1.11.0 | n8n main, one webhook processor, one worker, external task runners, the n8n Ingress |

n8n stays on the official chart so the release has the shape and Secret names (`entstack-n8n-core`, `-db`, `-runners`) that n8n Agency's Kubernetes module uses, and can be adopted by it. The bootstrap Job runs `../enterprise-stack/scripts/bootstrap.py` unchanged, mounted from a ConfigMap, plus two in-cluster steps: it writes the Infisical identity it minted into the platform Secret and restarts n8n Agency, then registers the cluster in n8n Agency and adopts the n8n release.

## Requirements

- A cluster with an ingress controller and a default StorageClass. Defaults assume Traefik (`ingress.className: traefik`).
- `kubectl`, `helm` 3 and `openssl` on the machine that runs `install.sh`.
- A kubeconfig whose server address is reachable from inside the cluster (not `127.0.0.1`). `install.sh` stores the file at `STACK_KUBECONFIG` (default `~/.kube/config`) as Secret `entstack-kubeconfig` so n8n Agency can adopt the release. Point `STACK_KUBECONFIG` at a file that holds only this cluster and only the access you intend to hand over; the whole file is copied.
- The n8n Agency image on every node or in a registry. Build at the repo root with `docker build -t agdenterprise:entstack .`, then load it on the nodes or push it and set `images.agd`. `agd.imagePullPolicy` is `IfNotPresent`.
- DNS for `n8n.<domain>`, `agd.<domain>` and `vault.<domain>` pointing at the ingress.

## Install

```sh
export STACK_DOMAIN=ent.example.lan
export STACK_OWNER_EMAIL=owner@example.com          # n8n owner and Infisical admin; default admin@<domain>
export N8N_LICENSE_ACTIVATION_KEY=...               # optional; blank runs Community
./install.sh entstack                               # namespace, default entstack
```

Optional variables: `STACK_TZ` (default `America/New_York`), `STACK_ORG_NAME`, `STACK_OWNER_FIRST_NAME`, `STACK_OWNER_LAST_NAME`, `STACK_KUBECONFIG`, `N8N_CHART`, `N8N_CHART_VERSION`, `OTEL_EXPORTER_TO` and `OTEL_EXPORTER_AUTH` (send traces somewhere other than n8n Agency), `PLATFORM_VALUES` and `N8N_VALUES` (extra values files for each release).

What the script does, in order:

1. Creates the namespace.
2. Creates Secret `entstack-platform` once. Every credential is generated with `openssl rand`; keys are named after the environment variables that read them. The owner password is in the Secret and never printed.
3. Creates `entstack-n8n-core`, `-db`, `-runners` and `-license` once.
4. Creates `entstack-kubeconfig` once, if the kubeconfig file exists.
5. Applies ConfigMap `entstack-bootstrap-script` from the Compose package's `bootstrap.py`.
6. Installs or upgrades `entstack-platform` with the bootstrap off.
7. Installs or upgrades `entstack-n8n` from `n8n-values.yaml` (`__DOMAIN__` and `__TZ__` substituted).
8. Upgrades `entstack-platform` with `bootstrap.enabled=true` and waits for the Job. One Job per Helm revision; done steps are skipped through the `entstack-bootstrap-state` volume.

Running it again is safe: existing Secrets are kept, releases are upgraded.

Adding a licence later:

```sh
kubectl -n entstack create secret generic entstack-n8n-license \
  --from-literal=license-key=... --dry-run=client -o yaml | kubectl apply -f -
```

Restart the n8n Deployments so they read it, then run `install.sh` again. The bootstrap then mints the key with the licensed scopes and turns on push events, the vault connection, the workspace project and OTel export.

## Sign-in

The chart runs n8n Agency with `AGD_REQUIRE_AUTH=true` (`agd.requireAuth`) and the `AGD_ADMIN_TOKEN` from the platform Secret. Two values choose how people sign in:

| Value | Default | Sets |
|---|---|---|
| `agd.authMode` | `""` (edge mode) | `AGD_AUTH_MODE`: `""` or `local`. `cloud` is not supported in this release and the pod refuses to start with it |
| `agd.publicUrl` | `""` | `AGD_PUBLIC_URL` |

Scripts and the bootstrap use `Authorization: Bearer <AGD_ADMIN_TOKEN>` in either mode.

**Edge mode (default).** The browser UI does not send the bearer, so an authenticating proxy or ingress middleware in front has to set `X-Forwarded-User`. With the default ingress class `traefik` the chart adds a `Middleware` (`entstack-strip-identity`) that removes client-sent `X-Forwarded-User` and `Cf-Access-Authenticated-User-Email` on the `agd` and `vault` hosts (`ingress.stripIdentityHeaders`, default `true`). It needs the Traefik CRDs (`traefik.io/v1alpha1`, or `traefik.containo.us/v1alpha1` on older Traefik). To add an auth middleware, set `traefik.ingress.kubernetes.io/router.middlewares` in `ingress.annotations` and list `<namespace>-entstack-strip-identity@kubernetescrd` first. With another ingress class the chart strips nothing: a client that reaches `agd.<domain>` can send its own `X-Forwarded-User` and is trusted as an operator, so strip the header at that ingress.

**Local accounts.** Accounts and a sign-in page, and `X-Forwarded-User` is no longer trusted. Put the values in a file and pass it as `PLATFORM_VALUES`:

```yaml
agd:
  authMode: local
  publicUrl: https://agd.ent.example.lan
```

The first-run setup (`POST /api/auth/setup`) creates the owner and is open to any caller until it has run once. Run it straight after the pod is Ready. Pass the same file on every later run of `install.sh`, or the release goes back to edge mode. See `docs/sign-in.md` and `docs/security.md`.

## Verify

```sh
kubectl -n entstack get pods
kubectl -n entstack get jobs -l app.kubernetes.io/part-of=entstack
curl -sk https://n8n.$STACK_DOMAIN/healthz
curl -sk https://agd.$STACK_DOMAIN/api/status
curl -sk https://vault.$STACK_DOMAIN/api/status
```

`install.sh` prints the bootstrap Job log with secret-bearing lines filtered out, and the last 40 lines if the Job fails.

## Operate

- Upgrade n8n Agency: rebuild and reload the image, then `kubectl -n entstack rollout restart deploy/entstack-agd`. The Deployment is one replica with the `Recreate` strategy; migrations run when the new pod starts.
- The pod runs as uid and gid 10001 with `runAsNonRoot`, no capabilities and no privilege escalation (`agd.podSecurityContext`, `agd.securityContext`). The `data-ownership` init container runs as root and gives a data volume written by an older image to uid 10001; it does nothing once that is done. Set `agd.fixDataOwnership: false` on a cluster that forbids root containers, after the first start on this version, or when the storage driver honours `fsGroup`. The first upgrade to an image from 2026-11-24 or later needs the chart too: run `install.sh` again, not only the restart.
- Upgrade n8n: set `image.tag` in `n8n-values.yaml` (default 2.37.10) and run `install.sh` again.
- Scale workers: set `queueMode.workerReplicaCount` in a values file, pass it as `N8N_VALUES`, run `install.sh` again.
- TLS: Traefik serves its default certificate unless `ingress.tlsSecretName` (platform chart) names a Secret. Extra annotations go in `ingress.annotations`. For the n8n Ingress use the n8n chart's own values through `N8N_VALUES`.
- Storage: `postgres.storage` 20Gi, `agd.storage` 5Gi, each with an optional `storageClass`.
- Backups: `docs/backup-restore.md`.
- Upgrade the platform release without the bootstrap: pass `--set bootstrap.enabled=false` (and the same values file as at install). The bootstrap's record of finished steps lives on PVC `entstack-bootstrap-state`, which carries `helm.sh/resource-policy: keep`, so Helm leaves it in place when the bootstrap is off. After such an upgrade Helm no longer manages that PVC: `helm uninstall` leaves it, and it is removed by hand.
- Installs made before 2026-11-23 have that PVC without the annotation, and an upgrade with the bootstrap off would delete it. Annotate the live object first: `kubectl -n entstack annotate pvc entstack-bootstrap-state helm.sh/resource-policy=keep`. Helm reads the annotation from the live object (seen with Helm 3.22.0 on a k3s cluster).
- Do not use plain `--reuse-values` across chart versions: a value the chart gained since the last revision renders empty. Use `--reset-then-reuse-values`, or pass a values file.

## Known limits

- The error and message webhooks accept a call without a token (`agd.openIngest: true`), because the error handler the app installs on n8n sends none. To close them, add `AGD_WEBHOOK_TOKEN` to the platform Secret, give n8n the same value as `AGD_WEBHOOK_TOKEN` in its environment, and set `agd.openIngest: false`.
- `AGD_TLS_VERIFY` is hard-coded to `"false"` in `templates/agd.yaml`: no certificate checks on any outbound call from n8n Agency.
- `SECRET_KEY` for n8n Agency is `AGD_SECRET_KEY` in Secret `entstack-platform`. Without that Secret the data volume cannot be decrypted.
- `n8n-values.yaml` does not set `N8N_METRICS` or `N8N_METRICS_INCLUDE_QUEUE_METRICS`; the Compose package does. Add them under `config.extraEnv` if the Workers view should read the main's queue gauges.
- Postgres is a single-replica StatefulSet with `ssl.enabled: false` on the n8n side. Redis and Infisical are single Deployments.
- `install.sh` writes the rendered n8n values to `/tmp/entstack-n8n-values.yaml` and removes it after the Helm call.
- `persistence.enabled: false` for n8n: no shared volume between n8n pods.

## Production overrides (not in the defaults)

- Postgres: an operator-managed or hosted instance. Point `database.host` (n8n values), `DB_CONNECTION_URI` (Infisical) and `DATABASE_URL` (n8n Agency) at it. The last two are set inside the chart templates, so this needs a template change.
- Redis: set `redis.host` in the n8n values.
- Secrets: create `entstack-platform` and the `entstack-n8n-*` Secrets from your secret manager before running `install.sh`; it keeps Secrets that exist.
