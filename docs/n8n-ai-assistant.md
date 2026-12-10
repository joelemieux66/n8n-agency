Last updated: 2026-11-22

# n8n AI Assistant sandbox

The n8n Assistant (n8n's `instance-ai` module) runs the code it writes inside a sandbox. Self-hosted instances get that sandbox from n8n's own [sandbox service](https://github.com/n8n-io/n8n-sandbox-service): an API in front of one or more runners, each runner starting sandboxes as containers. n8n Agency deploys the service as a managed bundle and wires n8n to it. Spec: `docs/specs/2026-10-03-n8n-ai-assistant-sandbox.md`.

Two ways in:

| | Use when |
|---|---|
| **Containers > n8n Sandbox Service** tile | an instance already exists (compose, another host, a customer's) and needs a sandbox next to it |
| **AI Assistant sandbox** section on the **n8n** tile | a new instance should carry its own sandbox inside its bundle |

Both build the same members: `sandbox-api` (HTTP `:8080` for n8n, gRPC `:9090` for runners, state in a volume) and `sandbox-runner-N` (privileged Docker-in-Docker; each sandbox is a container inside it). A one-shot init container generates the mTLS material into two volumes, one per side, before the API starts. Three secrets are minted into the secrets store per deploy: the admin API key, the runner registration token and the runner API key. After the bundle is healthy, a probe runs (create a sandbox, run `echo`, `python3 --version`, `node --version`, delete it) and its result shows in the deploy stream.

Pinned versions (`backend/n8n_topology.py`, `backend/modules/k8s_mgr/sandbox_values.py`):

| What | Version |
|---|---|
| Sandbox service images (API, runner, sandbox) | `1.6.0`, one tag for all three, editable per deploy |
| Sandbox service Helm chart | `0.8.2` |
| SearXNG image | `2026.10.2-19ffbcd30`, editable per deploy |

## Posture

Runners run **privileged** (they host their own dockerd). The tile describes this as development and single-tenant use; production runners need Sysbox or Firecracker on a Linux host. n8n calls the sandbox API; the deploy gives the sandbox no address or key for n8n.

`Ignore missing br_netfilter` (Advanced, default on) sets `DOCKER_IGNORE_BR_NETFILTER_ERROR=1` on the runner so its inner dockerd starts on hosts without the `br_netfilter` module (rootless Podman on a Mac). On a production Linux host, load the module and set the field to false.

## New instance with a bundled sandbox

Containers > Deploy > **n8n**, set **AI Assistant sandbox** to `n8n-sandbox`, pick the runner count and the sandbox service version, deploy. The instance gets `N8N_INSTANCE_AI_SANDBOX_ENABLED=true`, `N8N_INSTANCE_AI_SANDBOX_PROVIDER=n8n-sandbox`, `N8N_SANDBOX_SERVICE_URL=http://sandbox-api:8080` and the minted key. n8n does not wait on the sandbox at start. The health chips show `sandbox-api` and `sandbox-runner` next to the other roles.

| Field | Values | Effect |
|---|---|---|
| AI Assistant sandbox | `off`, `n8n-sandbox`, `external`, `daytona` | `n8n-sandbox` adds the members above. `external` points at a sandbox service you run (URL as n8n reaches it, plus a store secret holding one of its admin keys). `daytona` uses Daytona Cloud (API URL, key, optional sandbox image). |
| Sandbox runners | number, default 1 | Runner members |
| Assistant web search | `off`, `searxng`, `searxng-external`, `brave` | `searxng` adds a SearXNG member that n8n reaches as `http://searxng:8080`. `searxng-external` points at one you run. `brave` uses the Brave Search API with a key from the secrets store. |
| Assistant model, Assistant model API key (Advanced) | text, store secret | Emit `N8N_INSTANCE_AI_MODEL` and `N8N_INSTANCE_AI_MODEL_API_KEY`. Left empty, the model is connected in the n8n UI. |
| Enable Agents module (preview) (Advanced) | `false`, `true` | `true` sets `N8N_ENABLED_MODULES=instance-ai,agents` |
| Sandbox memory (MB), Sandbox CPU (% of one core) (Advanced) | 512, 100 | Per-sandbox defaults on the runner |
| Stop idle sandboxes after, Delete idle sandboxes after (Advanced) | `1h`, `24h` | Idle handling on the API |
| Inner Docker storage driver (Advanced) | empty | Passed to the runner when set |

An external SearXNG must have `json` under `search.formats` in its `settings.yml`; the bundled member is seeded with it. With web search on, the deploy stream ends with an `agd:searxng_probe` line carrying the result of one test search.

After an n8n bundle deploy, **Add to n8n Agency** registers the new instance. Since 2026-11-11 the dashboard container joins the bundle network after a local deploy and rejoins every bundle network at boot.

## Existing instance

1. Containers > Deploy > **n8n Sandbox Service**. Name it, pick a host port (`8088` by default), keep **Bind address** on `127.0.0.1`, set **Assistant web search** to `searxng` if the instance should get web search too, and under Advanced set **Join networks** to the Docker network the instance lives on (a compose project's network). The API then answers there as `http://sandbox-api:8080`, SearXNG as `http://searxng:8080`.
2. Wait for the `agd:sandbox_probe` line in the deploy stream.
3. Secrets > Local Store: the admin key is `N8N_SANDBOX_<INSTANCE>_API_KEY`. Put it where the instance reads its environment (the compose `.env`, a secret manager), never in the compose file itself.
4. Add to the instance's environment and restart it:

```
N8N_INSTANCE_AI_SANDBOX_ENABLED=true
N8N_INSTANCE_AI_SANDBOX_PROVIDER=n8n-sandbox
N8N_SANDBOX_SERVICE_URL=http://sandbox-api:8080
N8N_SANDBOX_SERVICE_API_KEY=${N8N_SANDBOX_SERVICE_API_KEY}
N8N_INSTANCE_AI_SEARXNG_URL=http://searxng:8080
```

The last line only when the tile was deployed with web search. An instance on another Docker host uses the API's published port instead of the alias (`http://<docker-host>:8088`, bind `0.0.0.0`, firewall accordingly).

## Probing and operating

| Action | Where | Role |
|---|---|---|
| Probe sandbox | Container menu of a `sandbox-api` member, or `POST /api/containers/bundle/{bundle_id}/sandbox-probe` | operator |
| Probe sandbox of a registered instance | `POST /api/n8n/instances/{id}/assistant/probe` (kinds `n8n-sandbox` and `external`; `?network=` picks the Docker network for an external one) | operator |
| Probe web search | Container menu of a `searxng` member, or `POST /api/containers/bundle/{bundle_id}/searxng-probe` | operator |
| Health | `GET /api/n8n/instances/{id}/health` lists `sandbox-api`, `sandbox-runner` and `searxng` rows for bundled members | |

- The probe runs as a one-shot `curlimages/curl` container on the bundle's network, on the Docker host that serves the bundle, so it works on remote Docker hosts too.
- The web search probe sends one JSON search. HTTP 403 means the JSON format is off in that SearXNG's settings.
- The API's own health endpoint is `GET /healthz` on `:8080`; the probe's other calls send `X-Api-Key`.
- Probes are audited as `sandbox.probe` and `searxng.probe`.

## Kubernetes

Pick a cluster as the **Deploy target** on the n8n tile and the same two selects apply. n8n Agency deploys both services into the release namespace, next to the n8n chart, and points n8n at their Services:

- **Sandbox service**: a second Helm release `<release>-sbx` from `oci://ghcr.io/n8n-io/n8n-sandbox-service/n8n-sandbox-service`. The API is `http://<release>-sandbox-api:8080` inside the namespace, with a 1Gi volume. **Sandbox runner isolation** (Kubernetes only) is `privileged` by default: n8n Agency then labels the namespace `pod-security.kubernetes.io/enforce=privileged`. `sysbox` skips the label. The same three secrets as on Docker land in the Secret `<release>-sandbox-auth`. The mTLS material is four `kubernetes.io/tls` Secrets named `<release>-sandbox-tls-*`, generated on the first deploy and kept on redeploys. To rotate, delete the four Secrets and redeploy.
- **SearXNG**: manifests named `<release>-searxng`, its secret in the Secret `<release>-searxng`; n8n gets `http://<release>-searxng:8080`.
- The deploy runs the sidecars before the n8n chart and ends with the two probes, each a one-shot curl pod in the namespace. The API key reaches the pod from the Secret by `secretKeyRef`, not the command line.
- Health lists `sandbox-api`, `sandbox-runner` and `searxng`, and the n8n task runner as a `runners` row from its sidecar container in the main pod.
- **Adopt** recognizes a `<release>-sbx` release and a `<release>-searxng` Deployment next to an n8n release and records the topology as `n8n-sandbox` plus `searxng`.
- **Uninstall** removes the n8n release and the sandbox release (both `--keep-history`) and the SearXNG workloads. Every Secret stays. The PVCs do not: Helm deletes the charts' claims with the release, and with them the SQLite database when the instance uses one. Back up first, or use an external Postgres. Verified on k3s on 2026-10-06.
- With `secrets: external` on the cluster, n8n Agency writes no Secrets: the sandbox auth Secret and the four TLS Secrets must exist before the deploy.

## Known limits

- The Agents module accepts a sandbox only from Daytona for its knowledge base (n8n 2.35). With any other sandbox kind the topology summary reads "agents (no knowledge base)".
- Firecracker runners are not deployed by n8n Agency. Sysbox runners only on Kubernetes (`sandbox_isolation=sysbox`), not on Docker.
- The Brave key variable is `INSTANCE_AI_BRAVE_SEARCH_API_KEY`, without the `N8N_` prefix (n8n 2.35); it is emitted that way.
- On Kubernetes the sandbox runner retries its registration while the API starts. This was recorded as chart behaviour in the 2026-10-06 k3s run; the chart has no startup ordering between the two.
- Destroying a Docker bundle does not remove the minted secrets from the secrets store.
