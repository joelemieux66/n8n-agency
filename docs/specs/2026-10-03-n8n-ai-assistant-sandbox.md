# Spec: n8n AI Assistant sandbox as an AGD Enterprise deploy target

Status: IMPLEMENTED 2026-10-03 (phases 0 through 7 of section 6; phase 7, Kubernetes, is coded and unit-tested against the published chart's keys, its live run on the k3s lab is verification H and still open). Verification A through G passed the same day on the Podman machine: spike, standalone tile joined to `workflow-lab_default`, n8n-lab attached (the Assistant created two sandboxes for one task; Code sandbox and Web search both "Found in server configuration" on an Enterprise-licensed 2.35.5), `n8n-sbx` deployed with the bundled sandbox and SearXNG (six members healthy, both probes ok, topology derived back as `n8n-sandbox` + `searxng`, six health roles), then destroyed with volumes. Docker Hub's unauthenticated pull limit interrupted phase D once; the deployer now falls back to a local image when the registry refuses.
Date: 2026-10-03
Owner: The maintainer
Scope: `~/Developer/agdenterprise` (main).

Reference material, all read 2026-10-03:

- `n8n-io/n8n-sandbox-service` at service `v1.6.0` (released 2026-10-02): `README.md`, `docs/configuration.md`, `docs/API.md`, `docs/security-model.md`, `docs/quickstart-linux.md`, `docs/quickstart-macos.md`, `docs/examples/compose.macos.yaml`, `docs/examples/.env.example`, `charts/n8n-sandbox-service/values.yaml`, `BUNDLE.md`. Images on Docker Hub, multi-arch (amd64, arm64): `n8nio/n8n-sandbox-service-api`, `-runner-dind`, `-runner-firecracker` (amd64 only), `-sandbox`, all tagged `1.6.0`, `stable`, `latest`.
- `docs.n8n.io/deploy/host-n8n/configure-n8n/set-up-n8n-assistant` (n8n Assistant self-hosted: model, sandbox, web search, agents module).
- n8n `2.35.5` as shipped in `n8n-lab`: `@n8n/config/dist/configs/instance-ai.config.js`, `agents.config.js`, `dist/modules/instance-ai/sandbox-provider.js`, `@n8n/backend-common/dist/modules/module-registry.js`.

> The "AI Assistant sandbox" is n8n's own sandbox service: a small Go API in front of one or more runners, each runner a Docker-in-Docker (or Sysbox, or Firecracker) host that starts one container per sandbox and runs the Assistant's code inside it. n8n only needs a URL and an admin key. Everything else is packaging, which is what the Containers module already does for n8n itself.

## 1. Goal

1. **One tile deploys the sandbox service** as a managed bundle (certificate bootstrap, API, N runners) on any registered Docker host, secrets minted into the store, health-gated, destroyable as a unit. An existing instance (n8n-lab today, a customer's instance later) points at it with four environment variables.
2. **The n8n template gains an AI Assistant section.** `off`, `n8n-sandbox` (sandbox members join the instance's own bundle), `external` (an existing sandbox service URL plus key), or `daytona`. The env lands through `n8n_topology.env_for`, so the Docker bundle and the Helm values generator emit the same variables and `from_members` recovers the setting from a running bundle.
3. **Verification is part of the deploy.** AGD proves the sandbox executes (create, run, delete) before anyone opens the Assistant, and the instance's health chips show the sandbox roles.

Non-goals for this spec: Firecracker runners (KVM, amd64, golden-snapshot bundle; a later host type), Sysbox on macOS (not supported upstream), the Agents module's knowledge base (Daytona only in 2.35.5, section 3.2), web search providers (SearXNG or Brave; one env var each, left to the operator), and managing the model provider key beyond passing a `$ref` through.

## 2. Vocabulary

- **Assistant.** n8n's `instance-ai` module: the in-product AI assistant (preview). Default-on in 2.35.5, no license flag, main process only.
- **Sandbox service.** `n8n-sandbox-service`: `api` (HTTP `:8080` for clients, gRPC `:9090` for runner registration) plus `runner` processes (HTTPS `:8080` and gRPC `:9091`, mTLS to the API). The API keeps sandbox metadata in SQLite (one API) or Postgres (several).
- **Runner backend.** How a runner hosts sandboxes: `dind` (privileged container running its own dockerd), `sysbox` (unprivileged Docker-in-Docker, Linux hosts with sysbox-runc), `firecracker` (microVMs, KVM). Only `dind` runs on the Podman machine.
- **Sandbox.** One container (or microVM) per Assistant session, created by n8n through the API, id a UUID, `egress` `public` (RFC1918, loopback, link-local blocked) or `none`.
- **tls-init.** The one-shot `bootstrap-mtls.sh` in the API image: writes a private CA and four leaf certificates into `api/` and `runner/` directories. Reruns reuse existing material.

## 3. What was measured

### 3.1 n8n side (2.35.5)

| Variable | Default | Meaning |
|---|---|---|
| `N8N_ENABLED_MODULES` | `instance-ai` is in `defaultModules` | explicit `instance-ai` keeps it on if an operator sets the list; `agents` is opt-in |
| `N8N_INSTANCE_AI_SANDBOX_ENABLED` | `false` | the Assistant refuses to run code without it |
| `N8N_INSTANCE_AI_SANDBOX_PROVIDER` | `n8n-sandbox` | `n8n-sandbox` or `daytona` |
| `N8N_SANDBOX_SERVICE_URL` | empty | required when provider is `n8n-sandbox` (`sandbox-provider.js` throws otherwise) |
| `N8N_SANDBOX_SERVICE_API_KEY` | empty | one of the API's `SANDBOX_API_KEYS`, sent as `X-Api-Key` |
| `DAYTONA_API_URL`, `DAYTONA_API_KEY`, `N8N_INSTANCE_AI_SANDBOX_IMAGE` | | Daytona provider only |
| `N8N_INSTANCE_AI_MODEL`, `N8N_INSTANCE_AI_MODEL_API_KEY`, `N8N_INSTANCE_AI_MODEL_URL` | `anthropic/claude-opus-4-8` | the model can also be connected in the UI; the key falls back to `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `OPENROUTER_API_KEY` |
| `N8N_INSTANCE_AI_SEARXNG_URL`, `INSTANCE_AI_BRAVE_SEARCH_API_KEY` | | web search, optional |

The `instance-ai` module registers as `{ name: 'instance-ai', instanceTypes: ['main'] }` with no `licenseFlag`, so the Enterprise key on n8n-lab does not gate it in code. The docs still say Enterprise is "not yet ready" for the Assistant; whether the UI hides it on an Enterprise plan is verified in phase C, not assumed.

The `agents` module (`N8N_AGENTS_AI_SANDBOX_*`) accepts the sandbox only when `sandboxProvider === 'daytona'`; the n8n-sandbox provider does not serve the agents knowledge base in 2.35.5.

### 3.2 Sandbox service contract

| Item | Value |
|---|---|
| API secrets | `SANDBOX_API_KEYS` (admin keys, comma-separated), `SANDBOX_API_RUNNER_REGISTRATION_TOKEN`, `SANDBOX_API_RUNNER_API_KEY` |
| Runner secrets | `SANDBOX_RUNNER_REGISTRATION_TOKEN` = the API's registration token, `SANDBOX_RUNNER_API_KEYS` contains the API's runner key |
| API TLS files | `/tls/grpc-server.{crt,key}`, `/tls/control-grpc-api-client.{crt,key}`, `/tls/ca.crt` (the `api/` output of tls-init) |
| Runner TLS files | `/tls/grpc-client.{crt,key}`, `/tls/control-grpc-server.{crt,key}`, `/tls/ca.crt` (the `runner/` output) |
| SAN rule | the host in `SANDBOX_RUNNER_HTTP_BASE_URL` and the API host the runner dials must be SANs on the respective certs: tls-init takes `--api-san <api alias>` and `--control-san-prefix <runner alias prefix>` with `NUM_RUNNERS` |
| Runner env | `SANDBOX_RUNNER_API_GRPC_ADDR=<api>:9090`, `SANDBOX_RUNNER_HTTP_BASE_URL=https://<runner-N>:8080`, `SANDBOX_RUNNER_CONTROL_GRPC_LISTEN_ADDR=:9091`, `SANDBOX_RUNNER_CONTROL_GRPC_ADVERTISE_ADDR=<runner-N>:9091`, `SANDBOX_RUNNER_DOCKER_SANDBOX_IMAGE=n8nio/n8n-sandbox-service-sandbox:<tag>` |
| Health | API `GET /healthz` (no auth) `{"status":"ok"}`; runner `GET /readyz` over HTTPS, self-signed |
| State | API: `/var/lib/n8n-sandbox-api` (SQLite) or `SANDBOX_API_STORE=postgres`; runner: `/var/sandboxes` |
| Lifecycle | `SANDBOX_API_IDLE_STOP_AFTER=1h`, `SANDBOX_API_IDLE_DELETE_AFTER=24h`; per-sandbox `SANDBOX_RUNNER_DEFAULT_MEMORY_MB=512`, `_CPU_PERCENT=100`, `_PIDS_MAX=256`, `_DISK_QUOTA_MB=0` |
| API | `POST /sandboxes {id (UUID), ephemeral, egress}`, `POST /sandboxes/{id}/executions {command, env, workdir, timeout_ms}` (NDJSON stream), files CRUD, `DELETE /sandboxes/{id}`, `/admin/tenants` for per-tenant keys |

### 3.3 Runner backends and hosts

| Backend | Image | Host needs | Isolation (upstream's words) |
|---|---|---|---|
| dind | `-runner-dind`, `Privileged: true` | any Docker API, kernel with bridge netfilter or `DOCKER_IGNORE_BR_NETFILTER_ERROR=1` | "local development, privileged containers"; "not an isolation boundary at all" |
| sysbox | `-runner-dind`, `Runtime: sysbox-runc` | Ubuntu 18-24 or Debian 10-11, kernel > 5.19, sysbox v0.7.x installed by `scripts/setup-sysbox.sh`, not an immutable rootfs | production, container boundary |
| firecracker | `-runner-firecracker` (amd64) | `/dev/kvm`, golden-build tarball per `BUNDLE.md` | production, multi-tenant |

The Podman machine on the Mac (Fedora CoreOS, kernel 7.1.4 aarch64, rootless, crun): no `sysbox-runc`, no `/dev/kvm`, `br_netfilter` present on disk but not loaded, no `CONFIG_XFS_QUOTA` check done (disk quotas are off by default anyway). Only `dind` applies. Host port `8080` is taken by OpenProject on this Mac.

### 3.4 AGD Enterprise today

| Area | Today | Gap |
|---|---|---|
| `docker_mgr/templates.py` | built-in Python templates (`_build_n8n` is a bundle on `nt.env_for`), JSON community templates in `/app/data/templates` | the JSON bundle shape has no `init`, no `healthcheck`, no privileged flag; the sandbox needs all three, so it is a built-in |
| `docker_mgr/bundle.py` | `ContainerSpec(name, config, volumes, depends_on, role, healthcheck, expose_port, init)`; `mint_shared_secrets` names `<TEMPLATE>_<INSTANCE>_<KEY>` in the store | `config` is the raw create payload, so `HostConfig.Privileged` and `ExtraHosts` already pass through; no way to join an existing network |
| `docker_mgr/deployer.py` | `deploy_bundle`: network per bundle, init container (no `Env`, root by default), healthcheck wait, partial-failure error, snapshot for recreate | post-deploy hooks fire only on the single-container `deploy()` path |
| `n8n_topology.py` | `Topology`, `EnvContext`, `env_for`, `from_members`, `topology_from_form`; `ROLES = main, worker, webhook, runners, postgres, redis, proxy` | no assistant or sandbox |
| `k8s_mgr/values.py` | `render` from the same Topology; `config.extraEnv` for http-only and OTel | nothing for the Assistant |
| `health/roles.py` | per-role chips for the bundle roles | sandbox roles unknown |
| Frontend `views/containers.js` | fields with `group`, `show_when`, type `secret` (secretfield component), bundle badge | fine as is |

### 3.5 Spike (2026-10-03, scratchpad compose, rootless Podman)

`tls-init` + `api` + one `runner-dind`, images `1.6.0`, API on `127.0.0.1:8088`.

- First runner start failed: inner dockerd `cannot restrict inter-container communication or run without the userland proxy: stat /proc/sys/net/bridge/bridge-nf-call-iptables: no such file or directory`. `DOCKER_IGNORE_BR_NETFILTER_ERROR=1` on the runner fixed it; loading `br_netfilter` in the machine (`/etc/modules-load.d/`) is the host-side alternative.
- With that, the runner registered over mTLS, pulled the sandbox image inside its dockerd, and reported healthy.
- `POST /sandboxes` with a UUID id: `201` in 0.35 s (`"spike-1"` is rejected with `invalid sandbox id`). Execution: `uname` (host kernel, aarch64), `uid=1000(user)`, Python 3.11.2, Node v24.21.0, 17 ms. Egress: `https://docs.n8n.io` 200, `host.docker.internal:5678` (192.168.127.254, RFC1918) blocked. `DELETE` 204.

Conclusion: dind runners work under rootless Podman with the override. Sandboxes cannot reach the host, the LAN, or the instance itself in `public` egress mode; that is the documented security model, and the test in phase C shows whether the Assistant needs anything else.

## 4. Design

### 4.1 Topology model (phase 0)

```python
@dataclass(frozen=True)
class AssistantRef:
    kind: str = "none"            # none | n8n-sandbox | external | daytona
    runners: int = 1              # n8n-sandbox: runner members in the bundle
    version: str = "1.6.0"        # n8n-sandbox: sandbox service image tag
    service_url: str = ""         # external: http(s)://host:8080
    api_key_ref: str = ""         # external: $ref to an admin key; n8n-sandbox: minted
    daytona_api_url: str = ""     # daytona
    daytona_api_key_ref: str = ""
    daytona_image: str = ""       # daytona; empty = n8n default
    model: str = ""               # optional N8N_INSTANCE_AI_MODEL
    model_api_key_ref: str = ""   # optional $ref
    agents_module: bool = False   # adds "agents" to N8N_ENABLED_MODULES
```

`Topology.assistant: AssistantRef`. `validate()` adds: `n8n-sandbox` needs `runners >= 1`; `external` needs `service_url`; `daytona` needs `daytona_api_key_ref`; `agents_module` with a non-Daytona kind is allowed but `summary()` marks it `agents (no knowledge base)`. `summary()` appends `assistant (n8n-sandbox, 1 runner)` or `assistant (daytona)`. `ROLES` gains `sandbox-api` and `sandbox-runner`.

`from_members`: `N8N_INSTANCE_AI_SANDBOX_ENABLED=true` with provider `n8n-sandbox` and a `sandbox-api` member is `n8n-sandbox` (runners = count of `sandbox-runner-N`, version from the api image tag); without the member it is `external` with the URL; provider `daytona` is `daytona`. `agents_module` from `N8N_ENABLED_MODULES`.

`topology_from_form`: fields `ai_assistant`, `sandbox_runners`, `sandbox_version`, `sandbox_service_url`, `sandbox_api_key_ref`, `daytona_api_url`, `daytona_api_key_ref`, `daytona_sandbox_image`, `ai_model`, `ai_model_api_key_ref`, `agents_module`. Passwords stay `$refs` here, as today.

### 4.2 Environment (phase 0)

`EnvContext` gains `sandbox_service_url`, `sandbox_api_key`, `daytona_api_url`, `daytona_api_key`, `ai_model`, `ai_model_api_key` (resolved values, as the other secrets). `env_for(t, "main", ctx)` appends, after the OTel block:

| kind | emitted |
|---|---|
| any with `agents_module` | `N8N_ENABLED_MODULES=instance-ai,agents` (plain `instance-ai` is not emitted: it is a default module) |
| `n8n-sandbox` | `N8N_INSTANCE_AI_SANDBOX_ENABLED=true`, `N8N_INSTANCE_AI_SANDBOX_PROVIDER=n8n-sandbox`, `N8N_SANDBOX_SERVICE_URL=http://sandbox-api:8080` (bundle alias), `N8N_SANDBOX_SERVICE_API_KEY=<resolved>` |
| `external` | same, `N8N_SANDBOX_SERVICE_URL=<ctx.sandbox_service_url>` |
| `daytona` | `N8N_INSTANCE_AI_SANDBOX_ENABLED=true`, `N8N_INSTANCE_AI_SANDBOX_PROVIDER=daytona`, `DAYTONA_API_URL`, `DAYTONA_API_KEY`, `N8N_INSTANCE_AI_SANDBOX_IMAGE` when set |
| any non-`none` with `model` | `N8N_INSTANCE_AI_MODEL`, and `N8N_INSTANCE_AI_MODEL_API_KEY` when a key is given |

Workers and webhook processors get nothing: the module is `instanceTypes: ['main']`.

Kubernetes (`k8s_mgr/values.py`): `external` and `daytona` render as `config.extraEnv`, secrets from a new `<release>-assistant` Secret (`sandbox-api-key`, `daytona-api-key`, `model-api-key`). `n8n-sandbox` is refused by `render` with "deploy the sandbox service as its own release and use external" until phase 6 wires the upstream chart.

### 4.3 Sandbox members: one builder, two tiles (phase 2 and 3)

`templates._build_sandbox(prefix, *, version, runners, api_key, reg_token, runner_key, labels, publish_port=None, publish_ip="127.0.0.1", ignore_br_netfilter=True, storage_driver="", memory_mb=512, cpu_percent=100, idle_stop_after="1h", idle_delete_after="24h") -> list[ContainerSpec]`:

- `sandbox-api`: image `n8nio/n8n-sandbox-service-api:<version>`. `init` on the same image, user `0`, binds `<prefix>-tls-api:/tls/api` and `<prefix>-tls-runner:/tls/runner`, cmd `NUM_RUNNERS=<n> bootstrap-mtls.sh --out-dir /tls --api-san sandbox-api --control-san-prefix sandbox-runner && chown -R sandbox-api:sandbox-api /tls/api` (the init container has no `Env` field, so the count rides in the command). Two volumes, so the API never mounts the runner keys and the runner never mounts the API's. Binds `<prefix>-tls-api:/tls:ro`, `<prefix>-api-data:/var/lib/n8n-sandbox-api`. Env: the three secrets, the six TLS paths, `SANDBOX_API_IDLE_*`. Healthcheck `wget -q -O /dev/null http://localhost:8080/healthz`, `wait_timeout_s=60`. `PortBindings` only when `publish_port` is set: `{"8080/tcp": [{"HostIp": publish_ip, "HostPort": str(publish_port)}]}`.
- `sandbox-runner-N` (N from 1): image `-runner-dind:<version>`, `HostConfig.Privileged=true`, `ExtraHosts=["host.docker.internal:host-gateway"]`, binds `<prefix>-tls-runner:/tls:ro` plus `<prefix>-runner-N-data:/var/sandboxes`, `depends_on=["sandbox-api"]`. Env: `SANDBOX_RUNNER_API_KEYS`, `SANDBOX_RUNNER_REGISTRATION_TOKEN`, `SANDBOX_RUNNER_DOCKER_SANDBOX_IMAGE=n8nio/n8n-sandbox-service-sandbox:<version>`, `SANDBOX_RUNNER_API_GRPC_ADDR=sandbox-api:9090`, `SANDBOX_RUNNER_REGISTRATION_GRPC_SERVER_NAME=sandbox-api`, `SANDBOX_RUNNER_HTTP_BASE_URL=https://sandbox-runner-N:8080`, `SANDBOX_RUNNER_CONTROL_GRPC_LISTEN_ADDR=:9091`, `SANDBOX_RUNNER_CONTROL_GRPC_ADVERTISE_ADDR=sandbox-runner-N:9091`, `SANDBOX_RUNNER_ID=sandbox-runner-N`, the six TLS paths, `SANDBOX_RUNNER_DEFAULT_MEMORY_MB`, `SANDBOX_RUNNER_DEFAULT_CPU_PERCENT`, `DOCKER_IGNORE_BR_NETFILTER_ERROR=1` when `ignore_br_netfilter`, `SANDBOX_RUNNER_DOCKER_STORAGE_DRIVER` when set. Healthcheck `wget -q -O /dev/null --no-check-certificate https://localhost:8080/readyz`, `start_period_s=20`, `wait_timeout_s=180` (the first start pulls the sandbox image inside dockerd).

The member names double as the DNS aliases on the bundle network and as the certificate SANs, which is why they are fixed strings and not derived from the instance name.

**Standalone tile `n8n-sandbox`** (category `ai`, icon 🧪, `bundle_id="n8n-sandbox"`, `auto_secrets=["api_key", "runner_registration_token", "runner_api_key"]`, primary `sandbox-api` with `expose_port=port`):

| Field | Default | Notes |
|---|---|---|
| `instance_name` | `sandbox-1` | container and volume prefix `agd-n8n-sandbox-<name>-` |
| `port` | `8088` | host port for the API; `8080` is a common collision |
| `bind` | `127.0.0.1` (select `127.0.0.1`, `0.0.0.0`) | admin API behind one key; loopback unless the operator says otherwise |
| `runners` | `1` | |
| `version` | `1.6.0` | one tag drives api, runner, sandbox image |
| `join_networks` | empty | advanced; comma-separated existing Docker networks the API joins (`workflow-lab_default` for n8n-lab), see 4.4 |
| `ignore_br_netfilter` | `true` | advanced; needed on hosts without `br_netfilter` (the Podman machine); harmless where it is loaded |
| `storage_driver` | empty | advanced; `vfs` where nested overlayfs fails |
| `memory_mb`, `cpu_percent` | `512`, `100` | advanced; per-sandbox limits |
| `idle_stop_after`, `idle_delete_after` | `1h`, `24h` | advanced |

The tile description states the posture in one line: "Runners run privileged (Docker-in-Docker). Development and single-tenant use; production runners need Sysbox or Firecracker on Linux."

**n8n template** adds a group `assistant`: `ai_assistant` select `off | n8n-sandbox | external | daytona` (default `off`), then the fields of 4.1 with `show_when`, plus `sandbox_runners`, `sandbox_version`, and the advanced runner knobs reused from the standalone tile. `_n8n_auto_secrets` adds `sandbox_api_key`, `sandbox_runner_registration_token`, `sandbox_runner_api_key` when `ai_assistant == n8n-sandbox`. `_build_n8n` appends `_build_sandbox(prefix=f"agd-n8n-{instance_name}", publish_port=None, ...)` members and sets `ctx.sandbox_service_url="http://sandbox-api:8080"`. The n8n main member does not depend on `sandbox-api`: the Assistant uses the sandbox lazily, and a slow runner pull must not hold the instance. Health shows it instead (4.6).

### 4.4 Deployer: join existing networks (phase 1)

`ContainerSpec.networks: list[str] = []`. After `container.start()`, `deploy_bundle` and `recreate_bundle` call `POST /networks/{name}/connect` with `{"Container": id, "EndpointConfig": {"Aliases": [spec.name, container_name]}}` for each name; a missing network is a per-spec error (partial-bundle event), not a silent skip. This is how the standalone sandbox becomes reachable from a compose-managed instance on the same host as `http://sandbox-api:8080` without publishing to the LAN. `from_members` ignores extra networks; the snapshot keeps the field for recreate.

### 4.5 Probe (phase 4)

`POST /api/n8n/instances/{id}/assistant/probe` (operator, audited) and `POST /api/containers/bundle/{bundle_id}/sandbox-probe` for the standalone tile: AGD resolves the key, then `POST /sandboxes` with a fresh UUID and `ephemeral: true`, `POST .../executions` with `echo agd-probe && python3 --version && node --version`, `DELETE`. Returns `{ok, create_ms, exec_ms, stdout, runner_id, egress}`. `deploy_bundle` gains the same `post_deploy_hooks` call the single path has, on the primary container, and the sandbox tile declares `agd:sandbox_probe`, so the deploy stream ends with the probe result. The frontend shows it in the deploy panel and as a "Test sandbox" button on the instance's Settings card.

### 4.6 Health (phase 3)

`health/roles.py`: `sandbox-api` is probed at `http://sandbox-api:8080/healthz` from AGD when AGD shares a network with it, else from the Docker healthcheck status; `sandbox-runner` from the Docker healthcheck status (its listener is HTTPS with a private CA). `ROLE_ORDER` gets the two roles after `redis`. The dashboard chips and `GET /api/n8n/instances/{id}/health` carry them.

### 4.7 Attaching an existing instance (n8n-lab)

1. Deploy the `n8n-sandbox` tile from AGD (`localhost:3100`) to the local Podman host with `join_networks=workflow-lab_default`, `port=8088`.
2. The admin key lands in the store as `N8N-SANDBOX_SANDBOX-1_API_KEY` (`secret_ref_name` slugs the template id). The operator copies it from Secrets into `workflow-lab/.env` as `N8N_SANDBOX_SERVICE_API_KEY` (gitignored, like the other lab secrets).
3. `workflow-lab/docker-compose.yml` gets four env lines on `n8n`: `N8N_INSTANCE_AI_SANDBOX_ENABLED=true`, `N8N_INSTANCE_AI_SANDBOX_PROVIDER=n8n-sandbox`, `N8N_SANDBOX_SERVICE_URL=http://sandbox-api:8080`, `N8N_SANDBOX_SERVICE_API_KEY=${N8N_SANDBOX_SERVICE_API_KEY}`; `podman compose up -d n8n`.
4. The instance record in AGD is `external` runtime, so `topology` stays derived; the probe in 4.5 runs against the stored URL and key and is the acceptance test.

The same three steps are the customer handoff for an instance AGD does not run: deploy the tile on their Docker host, hand over the key through their secret manager, add four variables.

### 4.8 Security posture, stated once

- The dind runner is a privileged container with its own dockerd. It is the only backend the Podman machine can run. The tile says so; the instance Settings card shows a `privileged` chip on the sandbox roles. A production handoff names Sysbox (Linux) or Firecracker as the runner host type and leaves the API, secrets, and n8n env unchanged.
- Sandboxes get `egress: public`: the internet, not the host, the LAN, or the instance (verified in 3.5). The Assistant's own calls to n8n happen from n8n, not from the sandbox.
- Secrets: three per sandbox (admin key, registration token, runner key), minted into the store, resolved only into container env at deploy, never persisted in `template_state`. Certificates live in named volumes, never bind mounts, so a destroy with volumes removes them.
- `DOCKER_IGNORE_BR_NETFILTER_ERROR=1` means the inner dockerd cannot enforce inter-container isolation between sandbox containers on hosts without `br_netfilter`. Acceptable on the dev Mac; the Linux runbook loads the module instead and the field is set to `false` there.

### 4.9 Web search (added 2026-10-03 after phase C)

The Assistant's setup wizard offers web search ("lets the Assistant read docs and API changes") from Brave Search (API key) or SearXNG (open source metasearch, a URL, no key). n8n 2.35.5 reads `N8N_INSTANCE_AI_SEARXNG_URL` and `INSTANCE_AI_BRAVE_SEARCH_API_KEY` (the Brave variable has no `N8N_` prefix; measured in `@n8n/config` `instance-ai.config.js`), and calls SearXNG as `GET <url>/search?q=…&format=json&pageno=1` with `Accept: application/json` (`@n8n/ai-utilities` `searxngSearch`). SearXNG answers `format=json` only when `search.formats` includes `json` in `settings.yml`; the image has no env switch for that, and it refuses to start on the template `secret_key` unless `SEARXNG_SECRET` overrides it.

`AssistantRef` gains `web_search: none | searxng | searxng-external | brave`, `searxng_url`, `searxng_version` (image tag, pinned `2026.10.2-19ffbcd30`, multi-arch), `brave_api_key_ref`. `web_search` is independent of `kind`: an instance can have search without a sandbox. `validate()`: `searxng-external` needs a URL. `summary()` appends `web search (<kind>)`. `web_search_env(a, ctx)` is called from `assistant_env` before the kind switch and emits the one variable; `EnvContext` gains `searxng_url` and `brave_api_key`. `from_members`: a `searxng` member is the bundled kind (version from its image tag), else the env decides; the Brave key is never recovered, only that one is set.

`templates._build_searxng(prefix, *, version, secret, labels, networks=None)` is one member named `searxng` (the alias n8n uses as `http://searxng:8080`): image `searxng/searxng:<version>`, init on the same image as user `0` writing `/etc/searxng/settings.yml` into `<prefix>-searxng-config` when absent (`use_default_settings: true`, `server.limiter: false`, `server.image_proxy: false`, `search.formats: [html, json]`), volumes `-searxng-config` and `-searxng-cache`, env `SEARXNG_SECRET=<minted>` and `SEARXNG_BASE_URL=http://searxng:8080/`, healthcheck `wget -q -O /dev/null http://localhost:8080/healthz`. No host port: n8n reaches it on the bundle network or the joined networks. The n8n tile adds `web_search` to the `assistant` group with `searxng_url`, `brave_api_key_ref` and (advanced) `searxng_version`; `_n8n_auto_secrets` mints `searxng_secret` for the bundled kind; `_build_n8n` appends the member (n8n does not depend on it). The standalone `n8n-sandbox` tile gets `web_search: off | searxng` and appends the member on the same joined networks, which is how n8n-lab gets search: one more env line, `N8N_INSTANCE_AI_SEARXNG_URL=http://searxng:8080`.

Probe: `agd:searxng_probe` (one JSON search for `n8n workflow automation` from the curl container on the bundle network, result count and engines; 403 is reported as "json format not enabled"), added by `bundle_hook_names` whenever a `searxng` member exists; `POST /api/containers/bundle/{id}/searxng-probe`; "Probe web search" in the member's menu. Health role `searxng`. Kubernetes: `searxng` bundled deploys SearXNG as manifests next to the release (4.10); `searxng-external` renders the URL; `brave` renders the key from the `<release>-assistant` Secret (`brave-api-key`).

Measured on the Podman machine (2026-10-03): the first JSON search returned 20 results from Google CSE in about 1 s; Brave and DuckDuckGo were suspended (rate limit, CAPTCHA), which is normal for a fresh SearXNG without a browser user agent in front of it. SearXNG logs `X-Forwarded-For nor X-Real-IP header is set!` on every direct request; it is an error-level log line with no effect while `limiter: false`.

### 4.10 Kubernetes (phase 7, coded 2026-10-03)

The n8n chart (1.11.0) bundles neither service, so AGD deploys them next to the n8n release in the same namespace and points n8n at their Services. `k8s_mgr/sandbox_values.py` holds the names and the pure renderers, `k8s_mgr/sandbox_tls.py` the certificates, `k8s_mgr/deployer.py` the steps.

**Sandbox service.** A sibling Helm release `<release>-sbx` of the upstream chart `oci://ghcr.io/n8n-io/n8n-sandbox-service/n8n-sandbox-service` 0.8.2 (appVersion 1.6.0) with `fullnameOverride=<release>-sandbox`, so the API Service is `<release>-sandbox-api` and n8n gets `N8N_SANDBOX_SERVICE_URL=http://<release>-sandbox-api:8080` (`EnvContext.sandbox_service_url` overrides the Docker alias for the bundled kind; `assistant_env` is still the single mapping). `dataPlane.mode=in-cluster`; `runner.isolation` from the new `sandbox_isolation` field (`privileged` default, `sysbox`; Kubernetes-only, `TemplateField.k8s_only`), `acknowledgePrivileged` set for privileged and the namespace labelled `pod-security.kubernetes.io/enforce=privileged` as the chart README requires; `replicaCount` = runners; every image tag = `assistant.version`; `api.persistence` with the cluster's storage class. Secrets: `auth.existingSecret=<release>-sandbox-auth` with the chart's key names (`api-keys`, `runner-registration-token`, `runner-api-key`, `runner-api-keys`) from the same three minted refs the Docker tile uses (`auto_secret_keys(fields)` extends `AUTO_SECRET_KEYS`), so the key n8n presents from `<release>-assistant` is the key the API accepts. TLS: `tls.mode=existingSecret` with four `kubernetes.io/tls` Secrets (`-tls-api-registration`, `-tls-api-control-client`, `-tls-runner-registration`, `-tls-runner-control`, each with `ca.crt`) from one AGD-generated P-256 CA; SANs mirror the chart's cert-manager template (`<api>`, `.<ns>`, `.svc`, `.svc.cluster.local`; the runner server adds `*.<runner>.<ns>.svc.cluster.local` for the StatefulSet pods). Created only when any of the four is missing; a redeploy keeps the CA. Every rendered key is checked against `tests/golden/sandbox-chart/values-keys.txt` (190 paths from the published chart's values.yaml; `fullnameOverride` is honoured by the fullname helper but not listed).

**SearXNG.** Plain manifests from `searxng_manifests`: ConfigMap `<release>-searxng-settings` (the same `SEARXNG_SETTINGS` as Docker, JSON on), Deployment and Service `<release>-searxng` (component label `searxng`, `/healthz` probes, `emptyDir` cache), `SEARXNG_SECRET` by `secretKeyRef` from Secret `<release>-searxng` (minted `searxng_secret`). n8n gets `N8N_INSTANCE_AI_SEARXNG_URL=http://<release>-searxng:8080` through `EnvContext.searxng_url`. `kubectl rollout status` gates the step.

**Deploy order and probes.** Steps: n8n secrets, PSA label + sandbox Secrets + `helm upgrade --install <release>-sbx`, SearXNG Secret + manifests + rollout, values record, `helm upgrade --install <release>`, status, then one probe per sidecar. Probes are the Docker probe scripts (`sandbox_probe.SCRIPT`, `SEARXNG_SCRIPT`) run in a one-shot `curlimages/curl` pod via `kubectl run --rm -i --overrides` (`helm.run_pod`); the API key reaches the pod by `secretKeyRef` from the auth Secret, never on the command line. Results ride the `done` event as `probes.sandbox` and `probes.searxng`, next to `sidecars`. The release record stores `sandbox` (release, chart, version, isolation, service URL) and `searxng` (name, URL, secret). `plan` lists both under `sidecars` and the extra Secret names.

**Status, uninstall, adopt.** `helm.workloads` now lists StatefulSets with the Deployments (`kind`, first `image`) and maps the chart components `api` → `sandbox-api`, `privileged-runner`/`sysbox-runner` → `sandbox-runner`, so the health roles are the Docker ones. `uninstall` cascades: `helm uninstall <release>-sbx --keep-history` when the record or `helm list` knows it, then `kubectl delete deployment,service,configmap -l ageniusdesk.io/release=<release>,app.kubernetes.io/component=searxng`; Secrets stay, like n8n's. `adopt`: `topology_from_values` reads `config.extraEnv` and calls `nt.assistant_from_env` (public now; a `secretKeyRef` entry counts as "key set"), and `sidecars_of(release, rows, work)` recognises the `<release>-sbx` row (chart `n8n-sandbox-service`, version from `app_version`, runners and isolation from the StatefulSet) and the `<release>-searxng` Deployment (version from its image tag), so the adopted topology comes back as `n8n-sandbox` + `searxng` rather than `external` + `searxng-external`.

Not done on Kubernetes: Firecracker runners (chart does not offer them), cert-manager mode (AGD's own CA is simpler and needs no cluster add-on; `tls.mode=certManager` stays available through `values_extra`), a NetworkPolicy for SearXNG (the sandbox chart ships its own).

## 5. Verification plan (dev first, each step a fresh execution)

| Phase | Where | Pass when |
|---|---|---|
| A. Spike | scratchpad compose on the Podman machine | done 2026-10-03, section 3.5 |
| B. Standalone tile | AGD `localhost:3100`, Containers, deploy `n8n-sandbox` as `sandbox-1`, `join_networks=workflow-lab_default` | three members healthy in the deploy stream; `GET /api/containers/bundle/n8n-sandbox:sandbox-1` lists them; probe returns `ok` with Python and Node versions; `podman exec n8n-lab wget -qO- http://sandbox-api:8080/healthz` answers |
| C. n8n-lab attached | 4.7 steps; browser on `localhost:5678` | the Assistant panel shows no "sandbox required" message; one Assistant task that runs code produces a sandbox in `GET /sandboxes` on the API and a container inside the runner (`podman exec <runner> docker ps`); it is deleted afterwards; the Enterprise-plan question in 3.1 is answered either way |
| D. New instance | AGD deploy `n8n` as `n8n-sbx`, port `5680`, `ai_assistant=n8n-sandbox`, one runner, `n8n_version=2.35.5` | bundle of n8n, runners, postgres, sandbox-api, sandbox-runner-1 healthy; instance registered with `topology.assistant.kind=n8n-sandbox`; health chips include both sandbox roles; probe ok; the Assistant works after the model is connected in the UI; destroy with volumes removes the tls and data volumes |
| E. Recovery | `GET /api/n8n/instances/{id}/topology` after dropping the stored topology | `from_members` recovers `n8n-sandbox`, 1 runner, version `1.6.0` |
| G. Web search | redeploy `n8n-sandbox:sandbox-1` with `web_search=searxng`; n8n-lab gets `N8N_INSTANCE_AI_SEARXNG_URL`; `n8n-sbx` deployed with `web_search=searxng` | `agd:searxng_probe` ok in both deploy streams; n8n-lab Settings > AI Assistant shows web search found in server configuration and its test search returns results; `from_members` recovers `web_search=searxng` |
| F. Tests | `tests/test_n8n_topology.py`, new `tests/test_sandbox_bundle.py`, `tests/test_n8n_bundle_assistant.py`, `tests/test_web_search.py`, `tests/test_k8s_sandbox.py`, k8s golden | env tables of 4.2 for every kind; builder specs valid and topologically sorted (`sandbox-api` before runners); `render` points bundled at the sibling Services, renders external and daytona; sandbox chart values use only published keys; `ruff` clean; suite green (1658 passed 2026-10-03) |
| H. Kubernetes | k3s lab registered in the local AGD by the maintainer (kubeconfig from Infisical `K3S_LAB_KUBECONFIG`, `POST /api/k8s/clusters`); deploy `n8n` to it with `database=sqlite`, `ai_assistant=n8n-sandbox`, `web_search=searxng` | stream shows the PSA label, the four TLS Secrets, `helm upgrade --install <release>-sbx`, the SearXNG rollout, then both probes ok; `kubectl get sts,deploy -n <ns>` shows api, runner, searxng ready; register and health list `sandbox-api`, `sandbox-runner`, `searxng`; adopt of the same release recovers `n8n-sandbox` + `searxng`; uninstall removes both sidecars and leaves the Secrets. **Run 2026-10-06 on k3s-lab (v1.36.4+k3s1) from AGD :3100 at 42a0605: PASS.** Stream matched this row line for line; sandbox probe create/exec/delete 201/200/204 (Python 3.11.2, node 24.21.0), searxng 200 with 20 results; `kubectl get` showed api Deployment, runner StatefulSet 1/1, searxng Deployment, the nine Secrets (four `kubernetes.io/tls`), two PVCs Bound; register + health listed `main`, `sandbox-api`, `sandbox-runner`, `searxng` 1/1; adopt recovered `n8n-sandbox` 1.6.0 + `searxng`; uninstall ran both `helm uninstall --keep-history` and the searxng label delete and left the Secrets. Deviations: (1) no `runners` health row on Kubernetes because the task runner is a sidecar in the main pod and `roles._kubernetes()` is one role per pod (same on lab1); (2) adopt blanks `assistant.api_key_ref` although `<release>-sandbox-auth` is still in the cluster; (3) the two chart-templated PVCs were deleted by `helm uninstall` despite the "PVCs left in place" message, so an uninstall on `database=sqlite` loses the database; (4) runner registration retries ~7 s against the API's :9090 at first start with one readiness 503 event, self-heals. Full notes in PR #1. |

## 6. Rollout phases (code)

0. `n8n_topology.py`: `AssistantRef`, env, form, recovery, tests.
1. `bundle.py` + `deployer.py`: `ContainerSpec.networks`, network connect on deploy and recreate, hooks on `deploy_bundle`.
2. `templates.py`: `_build_sandbox`, the `n8n-sandbox` tile, tests.
3. `templates.py` n8n fields and members; `health/roles.py`; Settings summary and chips; `containers.js` posture line.
4. Probe endpoints and hook; "Test sandbox" button.
5. `docs/n8n-ai-assistant.md` (operator guide: tile, attach an existing instance, Linux Sysbox runbook, Podman notes), `CHANGELOG.md`, `CLAUDE.md` quick-orient row.
6. Web search (4.9): `web_search` on `AssistantRef`, `_build_searxng`, both tiles, `agd:searxng_probe`, health role, chart values. Landed 2026-10-03.
7. Kubernetes (4.10): sandbox service as the sibling release `<release>-sbx` of the upstream chart with AGD-issued mTLS, SearXNG as manifests, probes from a one-shot pod, uninstall cascade, adopt recovery, `sandbox_isolation` field. Coded 2026-10-03; live run is verification H.

## 7. Decisions for the maintainer

1. **Model provider for the test.** The Assistant needs a model key. Connect it by hand in the n8n UI on n8n-lab, or pass `ai_model` + `ai_model_api_key_ref` from a store secret (which provider and key: the OpenRouter key the LangGraph fleet uses, an Anthropic key, or LM Studio over `N8N_INSTANCE_AI_MODEL_URL`)?
2. **Two tiles or one.** Proposed: both the standalone `n8n-sandbox` tile and the `ai_assistant` option on the n8n template, sharing `_build_sandbox`. The standalone tile is what attaches n8n-lab and what a customer with an existing instance gets.
3. **Privileged default and the netfilter override.** Proposed: ship dind with `ignore_br_netfilter=true` and the posture line, no host changes. Alternative: load `br_netfilter` persistently in the Podman machine and default the field to `false`.
4. **Bind default.** Proposed `127.0.0.1` plus `join_networks`; `0.0.0.0` stays selectable.
5. **n8n-lab changes.** Phase C edits `workflow-lab/docker-compose.yml` and restarts `n8n-lab`. Confirm, and confirm the new instance's name and port for phase D (`n8n-sbx`, `5680`).
6. **Agents module toggle.** Include `agents_module` now (opt-in, knowledge base unavailable without Daytona) or leave it out of the first cut.
7. **Version pin.** `1.6.0` (released 2026-10-02) as the default, or `stable`. The n8n side pins `2.35.5` on the lab and the test instance.
8. **Kubernetes scope.** Phase 6 as listed, or drop it from this spec.
9. **PVCs on uninstall (from verification H, finding 5).** Both charts template their PVCs without `helm.sh/resource-policy: keep`, so `helm uninstall` deletes `<release>-n8n` (the SQLite database) and `<release>-sandbox-api`. Fixed for now by saying so in the stream, the modal and the guide. The real fix: AGD creates the n8n claim itself at deploy time and passes `persistence.existingClaim` (the n8n chart schema supports it; the sandbox chart does not), so the claim outlives the release. That changes the claim name for existing releases and must not be applied to a release that already runs on a chart-managed claim (the upgrade would delete it), so it needs a per-release flag in `release.json` and applies to new releases only. Decide whether to build it or to rely on external Postgres for anything that matters.

## 8. Follow-ups from verification H (2026-10-06)

Fixed the same day on `fix/k8s-verification-h`: (1) health lists the n8n task runner as a `runners` row from the sidecar container in the main pod (`helm.workloads` now carries per-container status, `roles._kubernetes` emits the sidecar); (2) adopt keeps `assistant.api_key_ref` when the secrets store still holds the minted name for the release (`adopt.minted_ref`); (5) the uninstall step, the modal, the guide and the API reference say that chart-managed PVCs are deleted. Left as is: (3) an Ingress from the cluster's `host_suffix` is correct; (4) the runner's registration retry at first start is chart behaviour.

## 9. Open questions (verified in phase C, not decided here)

- Does the Assistant UI on an Enterprise-licensed self-hosted instance expose the sandbox-backed features at all in 2.35.5, given the docs' "not yet ready" note and the code's absence of a license gate.
- What the Assistant actually runs in the sandbox for a typical task, and whether `egress: public` is enough for it (the sandbox cannot reach the instance; n8n proxies files and results through the API).
- Whether `n8n-sandbox` is accepted for the Agents module in a later n8n version; the env mapping is ready for it (`N8N_AGENTS_AI_SANDBOX_*` would mirror the instance-ai block).
