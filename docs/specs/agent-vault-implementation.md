# Agent Vault — Implementation Spec (Hybrid Model)

**Status:** Rewritten 2026-04-26 — supersedes the in-process build of the prior draft.
**Companion to:** `docs/specs/f-secrets-architecture.md` (high-level three-tier model — Local Store / Infisical / Agent Vault).
**Depends on:** Sprint 2 Execution Contract (`allowed_secrets` field becomes the scope-token allowlist input).
**Audience:** the engineer wiring AGD's runner + Secrets view to a managed Agent Vault container.

This spec defines how AGD adopts the upstream **Mfrostbutter/agent-vault** fork (Infisical's open-source HTTP credential proxy) as a managed L-marketplace container — instead of reimplementing Vault inside AGD's Python process.

---

## 0. Why this spec was rewritten

The 2026-04-25 draft specced building a credential broker inside AGD's `backend/modules/vault/`. Mid-sprint the maintainer forked `dangtony98/agent-vault` — a production-grade Go binary that already implements every guarantee the draft was reaching for:

- HTTP egress proxy with per-host service routing (Bearer / API key / Passthrough auth methods).
- AES-256-GCM at rest, Argon2id KDF, IMDS blocking, SSRF protection.
- TypeScript SDK (`sdks/sdk-typescript`), `web/` admin dashboard, `install.sh` one-liner.
- `cmd/`, `internal/`, `Dockerfile`, `goreleaser` packaging — ship-ready binary.
- Single `main` branch, latest `ab5507e` (2026-04-26 06:56 UTC).

Reimplementing this in Python would burn ~2 days, ship a less-tested binary, and diverge from upstream security audits. **The hybrid model wins on every axis.**

**Architecture lock (2026-04-26):** Option C — AGD deploys upstream agent-vault as a managed container; AGD's runner injects `HTTP_PROXY` + scope token into agent subprocess env; AGD's Secrets view becomes a thin UI shim over Vault's HTTP API.

---

## 1. The promise we're making real

The five security properties from the F-spec hold unchanged:

1. Agent subprocess never holds the underlying API key in memory or env.
2. Every credential access is logged with `(agent_id, scope, host, action, timestamp)`.
3. Agents can only egress to hosts in their declared scope (Execution Contract `allowed_secrets` → mapped to vault service names).
4. Underlying secret rotation does not break in-flight runs (vault re-reads from backing store on next request).
5. Admin can revoke an agent's scope mid-run by invalidating its token.

**What changes:** properties 1–5 are now properties of the upstream Vault binary, not of AGD code. AGD's job is to (a) run Vault correctly, (b) point agent subprocesses at it, and (c) keep the AGD Secrets view in sync with Vault state.

---

## 2. Topology

```
┌─────────────────────────────────────────────────────────────────────┐
│ AGD process (FastAPI, single trust domain)                          │
│   - Holds: Local Store Fernet key, Infisical token, Vault admin JWT │
│   - Internal modules call _resolve_secret_ref() directly            │
│   - Secrets view: HTTP shim over Vault admin API                    │
│   - Runner: spawns agent subprocesses with HTTP_PROXY + scope token │
└──────────────────────┬──────────────────────────┬───────────────────┘
                       │                          │
            mints scope token                pushes services /
            via Vault admin API              credentials at boot
                       │                          │
                       ↓                          ↓
┌─────────────────────────────────────────────────────────────────────┐
│ agent-vault container (Go binary, L marketplace tile)               │
│   :7080 — egress HTTP_PROXY (CONNECT + plain)                       │
│   :7081 — admin REST API (TLS, JWT-protected)                       │
│   - Holds: encrypted credentials at rest (AES-256-GCM)              │
│   - Service registry: host-pattern → auth method + credential ref   │
│   - Audit log (request metadata only, never credential values)      │
│   - Backing store: SQLite at /data/vault.db                         │
└──────────────────────┬──────────────────────────────────────────────┘
                       │ injects auth header at egress
                       ↓
              api.anthropic.com / api.openai.com / etc.

┌─────────────────────────────────────────────────────────────────────┐
│ Agent subprocess (spawned by AGD runner)                            │
│   env: HTTP_PROXY=http://vault:7080                                 │
│        HTTPS_PROXY=http://vault:7080                                │
│        AGD_SCOPE_TOKEN=<jwt>           (sent as Proxy-Authorization)│
│        AGD_AGENT_ID=<run-id>                                        │
│        AGD_ARTIFACT_DIR=<path>                                      │
│   No API keys. None.                                                │
│   Pydantic AI / OpenAI SDK / httpx — all respect HTTP_PROXY natively│
└─────────────────────────────────────────────────────────────────────┘
```

Two trust domains: (1) AGD process — anything in-process trusts itself, calls `_resolve_secret_ref()` directly. (2) Agent subprocess — outside the boundary, can only reach the network through Vault, and only to hosts on its scope token's allowlist.

---

## 3. AGD's responsibilities vs Vault's

| Concern | Owner | Notes |
|---|---|---|
| Encrypted credential storage at rest | **Vault** | AES-256-GCM, Argon2id-derived KEK, `/data/vault.db`. AGD never touches this. |
| Service registry (host pattern → auth method) | **Vault** | Configured via Vault admin API; AGD pushes the registry at bootstrap and on changes. |
| Audit log of agent egress | **Vault** | Vault writes `audit.log`. AGD optionally tails for the Secrets → Audit view. |
| Egress proxy (CONNECT + plain HTTP) | **Vault** | `:7080`. Agent subprocess's `HTTP_PROXY` points here. |
| Scope token mint / validate / revoke | **Vault** | Admin API endpoints. AGD calls these from the runner. |
| Backing-store integration (Local + Infisical) | **AGD** | Vault holds its own copy of credential values. AGD's "Mirror to Vault" action pushes the value via admin API. Rotations on the Local/Infisical side trigger re-push. |
| Secrets view UI | **AGD** | Thin shim. Reads Vault state via admin API; writes go through AGD's existing copy/mirror handlers. |
| First-run bootstrap (deploy Vault, generate root token, persist admin JWT) | **AGD** | Wraps `install.sh` flow + persists `data/.vault_admin_token` (Fernet-wrapped). |
| HTTP_PROXY injection at subprocess spawn | **AGD** | The single security-critical line of AGD code. |

The boundary is clean: AGD is the orchestrator + UI, Vault is the credential plane.

---

## 4. The L marketplace tile

Ships as a JSON tile in `data/templates/agent-vault.json`. Loaded by the existing `backend/modules/docker_mgr/templates.py` once gap #1 (multi-service template) lands — but agent-vault is single-container, so it ships as a regular tile today.

```jsonc
{
  "id": "agent-vault",
  "version": "1.0.0",
  "name": "Agent Vault",
  "category": "L2-agent-infra",
  "description": "HTTP credential proxy for agent egress. Brokers credentials so agent subprocesses never hold raw API keys.",
  "documentation_url": "https://github.com/Mfrostbutter/agent-vault",
  "icon": "vault",
  "image": "ghcr.io/mfrostbutter/agent-vault:1.0.0",
  "ports": [
    { "container": 7080, "host_default": 7080, "label": "egress proxy" },
    { "container": 7081, "host_default": 7081, "label": "admin API" }
  ],
  "volumes": [
    { "container": "/data", "named_volume": "agent_vault_data" }
  ],
  "env": [
    {
      "name": "VAULT_MASTER_PASSWORD",
      "type": "secret",
      "required": true,
      "vault_placeholder": false,
      "description": "Master password for KEK derivation. Set once at first-run; loss = unrecoverable vault."
    },
    {
      "name": "VAULT_ADMIN_TLS",
      "type": "boolean",
      "default": true,
      "description": "Require TLS on the admin API. Disable only for dev."
    }
  ],
  "post_deploy_hooks": [
    "agd:vault_bootstrap"
  ],
  "tags": ["security", "credentials", "proxy", "agent-infra"],
  "managed": true
}
```

`post_deploy_hooks: ["agd:vault_bootstrap"]` is a new template-system hook that calls `backend/modules/vault/bootstrap.py:run()` after the container is healthy — see Section 7.

---

## 5. AGD's runner — the security-critical change

### 5a. What changes at agent spawn

**Before (current state at `backend/modules/agents/builder.py:181-191, 210-216`):**
```python
env = os.environ.copy()
env["ANTHROPIC_API_KEY"] = _resolve_secret_ref("ANTHROPIC_KEY")  # raw key crosses boundary
proc = await asyncio.create_subprocess_exec("python", agent_script, env=env)
```

**After:**
```python
scope_token = await vault_client.mint_scope_token(
    agent_id=run_id,
    allowed_services=contract.allowed_secrets,  # mapped to Vault service names
    ttl_seconds=int(contract.max_wall_clock_seconds + 60),
)
env = {
    "PATH": _safe_path(),
    "HTTP_PROXY":  settings.vault_proxy_url,    # http://vault:7080
    "HTTPS_PROXY": settings.vault_proxy_url,
    "NO_PROXY": "127.0.0.1,localhost",          # never proxy loopback
    "AGD_SCOPE_TOKEN": scope_token,             # Vault reads this from Proxy-Authorization
    "AGD_AGENT_ID": run_id,
    "AGD_ARTIFACT_DIR": str(contract.artifact_dir),
    # No API keys. None.
}
proc = await asyncio.create_subprocess_exec("python", agent_script, env=env)
```

**Construct env from scratch.** No `os.environ.copy()`. Inheriting parent env is the easiest way to leak a key the operator set in their shell.

### 5b. Why HTTP_PROXY is enough

Pydantic AI uses `httpx`, which respects `HTTP_PROXY` / `HTTPS_PROXY` natively. The OpenAI SDK, Anthropic SDK, `requests`, `aiohttp` — all respect these env vars. Agent code does not need to import a Vault client; it makes ordinary HTTPS calls and Vault transparently injects `Authorization: Bearer <key>` at the egress side based on the host pattern + service registry.

The agent's `Proxy-Authorization` header carries the scope token; Vault validates it on every request and rejects host requests outside scope with `403`. From the agent's perspective: a tool call to `https://api.anthropic.com/v1/messages` either succeeds (scope allowed) or returns a 403 (scope denied). No SDK changes, no wrapper functions, no `agd_vault.client` Python module to maintain.

This is why the upstream's HTTP_PROXY model is materially better than the in-process broker we were going to build.

### 5c. Scope token shape

Vault mints a JWT (HMAC-signed by the admin key) with claims:

```json
{
  "agent_id": "run-2026-04-26-abc123",
  "allowed_services": ["anthropic", "openai", "qdrant"],
  "iat": 1714128000,
  "exp": 1714131600
}
```

Vault validates `(token signature) AND (not expired) AND (host matches an allowed service)`. Anything else → `403 Proxy Authentication Required` + audit-log row.

Tokens are stateless (signed JWT), so AGD does not need to maintain a token table. Revocation pre-expiry is handled by Vault's revocation list (small, in-memory; populated via admin API; cleared on Vault restart — runner kills any agent whose run exceeds `max_wall_clock` anyway).

### 5d. Mapping `allowed_secrets` → Vault services

Execution Contract field is `allowed_secrets: list[str]` (e.g. `["openai_api_key", "anthropic_api_key"]`). Vault thinks in terms of **services** (host pattern + auth config) — e.g., `openai` matches `api.openai.com/*`, `anthropic` matches `api.anthropic.com/*`.

AGD maintains the mapping in `backend/modules/vault/service_map.py`:

```python
SECRET_TO_SERVICE = {
    "openai_api_key":    "openai",
    "anthropic_api_key": "anthropic",
    "qdrant_api_key":    "qdrant",
    "voyage_api_key":    "voyage",   # deprecated, transitional
    # ... extend as services are added
}
```

The runner translates `contract.allowed_secrets` → `[SECRET_TO_SERVICE[s] for s in contract.allowed_secrets]` before minting.

---

## 6. AGD's Secrets view — UI shim

The existing three-tab Secrets view (Local Store / Infisical / Agent Vault) keeps its shape. What changes is what the Agent Vault tab does under the hood: it's now a UI over Vault's admin API, not a separate AGD-owned table.

### 6a. What the Agent Vault tab shows

- **Services:** list from `GET /admin/services` on Vault. Each row: host pattern, auth method (Bearer / API key / Passthrough), credential ref name, enabled toggle.
- **Credentials:** list from `GET /admin/credentials` on Vault. Each row: name, last rotated, in-use-by-N-services. Values never returned.
- **Audit:** tail of Vault's audit log via `GET /admin/audit?since=...`. AGD does not store its own copy.
- **Bootstrap status:** "Vault is healthy / unreachable / not bootstrapped." Reachability check via `GET /healthz`.

### 6b. Cross-tab "Mirror to Agent Vault" action

The F-spec's `secret_refs` table stays. Mirror semantics shift:

- **Old plan:** AGD's vault module writes a `secret_refs` row pointing at Local / Infisical; AGD's resolver fans out to that source on every request.
- **New plan:** AGD pushes the resolved value into Vault via `POST /admin/credentials` on mirror, and updates the value on rotation events. Vault holds its own encrypted copy (it has to — the proxy needs the value at egress time and AGD is not in the request path).

Rotation flow: operator rotates `OPENAI_API_KEY` in Infisical → AGD's existing Infisical webhook handler (or polling job) detects change → AGD calls `PUT /admin/credentials/openai_api_key` with the new value → Vault re-encrypts at rest → next agent egress uses the new key.

`secret_refs.last_synced` and `last_error` retain their meaning. The TTL cache from F-spec §4.1 goes away — Vault holds the value, no fan-out fetch on each agent request.

### 6c. What the operator never sees

- Vault's master password after first-run.
- Vault's admin JWT (held in `data/.vault_admin_token`, Fernet-wrapped).
- Raw credential values in any AGD UI.

### 6d. What survives from the existing AGD vault module

`backend/modules/vault/` keeps its `client.py`, `router.py`, `bootstrap.py`. Function bodies change:

- `client.py` — was an in-process credential store; becomes an HTTP client for the Vault admin API.
- `router.py` — was the `/api/vault/*` proxy; stays, but each handler delegates to `client.py` (which now goes over the network).
- `bootstrap.py` — new. Implements the `agd:vault_bootstrap` post-deploy hook (Section 7).

The existing endpoints (`/api/vault/status`, `/bootstrap`, `/token`, `/vaults`, `/vaults/{id}/credentials`) are renamed/reshaped to match Vault's admin API shape. UI updates to match. This is mostly a delete-and-replace of the in-process credential storage code.

---

## 7. First-run bootstrap

The L marketplace install delivers the container running. Bootstrap turns it into a usable Vault wired to AGD.

### 7a. Sequence

1. Operator clicks Install on the Agent Vault tile.
2. Form prompts for `VAULT_MASTER_PASSWORD` (stored in Local Store as `VAULT_MASTER_PASSWORD`, encrypted via AGD's Fernet key — needed for re-bootstrap on disaster recovery).
3. AGD deploys the container, waits for `GET :7081/healthz` to return 200.
4. `agd:vault_bootstrap` post-deploy hook fires:
   - `POST :7081/bootstrap` with the master password → Vault returns the admin JWT.
   - Persist JWT at `data/.vault_admin_token` (Fernet-wrapped via existing master key at `data/.secret_key`).
   - Push the initial service registry (anthropic, openai, ollama, qdrant) via `POST :7081/admin/services`.
   - For each existing Local Store / Infisical secret tagged as agent-accessible, push to `POST :7081/admin/credentials`. (Operator opt-in per-secret in the migration UI; no auto-push by default.)
5. AGD writes `settings.vault_proxy_url = http://vault:7080` to its runtime config.
6. Bootstrap done. Runner is now allowed to spawn subprocess agents with HTTP_PROXY injection.

### 7b. Re-bootstrap

If the operator loses `data/.vault_admin_token` (e.g., wiped `data/`), they re-run bootstrap with the master password. Vault validates the password and re-issues an admin JWT. Credentials at rest survive (the master password is the KEK input, not the JWT). If the master password is lost, the vault is unrecoverable — Argon2id is the gate, by design.

### 7c. AGD-side state if Vault is unreachable

`AGD_VAULT_REFS_REQUIRED=false` (F-spec default): runner refuses to spawn subprocess agents (fail-closed at the boundary), but in-process agents and non-agent AGD features keep working. Banner in the Secrets view: "Vault unreachable — agent runs are paused."

`AGD_VAULT_REFS_REQUIRED=true`: same behavior at this layer; this flag's role from the F-spec (strict mode) collapses into "agent runs require vault" — the dual-tier copy/mirror semantics still apply for non-agent paths.

---

## 8. Migration plan

Staged so AGD keeps working at each step. Sprint 2 ships **steps 1–4**; **steps 5–8 are Sprint 2.5 / Vault-tile launch**.

| # | Step | Effort | Sprint |
|---|------|--------|--------|
| 1 | Author the L tile JSON (`data/templates/agent-vault.json`) | 2 hrs | S2 |
| 2 | Implement `agd:vault_bootstrap` post-deploy hook + admin JWT persistence | 4 hrs | S2 |
| 3 | Replace `backend/modules/vault/client.py` with HTTP client over Vault admin API | 6 hrs | S2 |
| 4 | Service-name mapping module (`backend/modules/vault/service_map.py`) | 1 hr | S2 |
| 5 | Runner change: `_get_env()` rewrite to construct env from scratch + inject HTTP_PROXY + scope token | 3 hrs | S2.5 |
| 6 | Scope-token mint via Vault admin API | 2 hrs | S2.5 |
| 7 | Migrate `error_triage` + `error_analyzer` + `health_check` agents to subprocess + HTTP_PROXY (currently in-process; Vault adoption is the trigger to make them subprocesses) | 1 day | S2.5 |
| 8 | Unit test: subprocess env contains zero secret-shaped keys | 2 hrs | S2.5 |
| 9 | Secrets view UI rewrite for the Agent Vault tab — list services / credentials / audit from Vault admin API | 1 day | S2.5 |

**Total:** Sprint 2 contribution ~1.5 days (in addition to non-Vault Sprint 2 work). Sprint 2.5 ~2.5 days. The Vault tile becomes installable mid-Sprint-2; subprocess agents start using it in Sprint 2.5.

This is **less work than the in-process broker plan** because we're not implementing audit logging, scope-token tables, encryption-at-rest, or proxy-mode provider adapters. Vault does all of that.

---

## 9. Internal-module access (unchanged from F-spec)

In-process modules (chat dock, settings UI, knowledge ingest workers, error triage agents that haven't migrated to subprocess yet) call `_resolve_secret_ref(name)` directly. They live inside AGD's trust domain.

The boundary is the **process** boundary. Vault sits in front of subprocesses only. This is unchanged.

When the F2 cross-tab "Mirror to Agent Vault" action fires, AGD pushes the value to Vault via admin API. AGD still holds the value in Local Store / Infisical — Vault becomes a second copy at rest, kept in sync by AGD's rotation handlers.

---

## 10. What this spec deliberately does NOT cover

- **Pydantic AI provider wrappers.** Not needed — HTTP_PROXY at the subprocess level is transparent to the SDKs.
- **In-process audit logging.** Vault writes the audit log; AGD reads it. No second source of truth.
- **Token mode (raw JWT in agent memory).** Not needed at v1 — proxy mode is sufficient for Pydantic AI, OpenAI SDK, Anthropic SDK, MCP tool calls (MCPs make HTTP calls, same proxy story).
- **Multi-tenant Vault.** Single-tenant for v1. C1 tenancy work extends scope-token claims with `tenant_id`; that's its own future spec.
- **Network segmentation.** Vault container binds to the AGD-private docker network. Egress proxy is not exposed to the host. Operators who expose `:7080` are misconfiguring; document it but don't defend against it from the code.
- **HSM / TPM key sealing.** Out of scope for AGD's threat model.

---

## 11. The success criterion

> Status 2026-09-06: holds. The runner no longer resolves any secret. The
> child gets `HTTPS_PROXY` with the scope token as proxy auth, CA trust for
> the proxy's root certificate, and placeholder SDK keys; the MITM proxy
> injects provider credentials at egress. Anthropic's service is registered
> with custom headers (`x-api-key` plus a pinned `anthropic-version`)
> because the proxy forwards only an allowlist of client headers. History:
> `docs/specs/2026-09-05-lint-and-defect-remediation.md` section 2.5.

After Sprint 2.5 ships, all of the following pass:

```python
def test_agent_subprocess_env_has_no_secrets():
    """The Vault boundary is real, not just documented."""
    contract = ExecutionContract(allowed_secrets=["openai_api_key"])
    env = build_subprocess_env(contract, run_id="test-run")

    forbidden = re.compile(
        r'(_KEY|_TOKEN|_SECRET|OPENAI|ANTHROPIC|VOYAGE|INFISICAL)',
        re.IGNORECASE,
    )
    allow = {"AGD_SCOPE_TOKEN", "AGD_AGENT_ID", "AGD_ARTIFACT_DIR",
             "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "PATH"}
    for k in env:
        if k in allow:
            continue
        assert not forbidden.search(k), f"Subprocess env contains secret-shaped key: {k}"


def test_agent_egress_to_disallowed_host_is_403():
    """Scope tokens enforce the allowlist."""
    contract = ExecutionContract(allowed_secrets=["anthropic_api_key"])
    env = build_subprocess_env(contract, run_id="test-2")
    # Subprocess attempts api.openai.com → Vault returns 403.
    result = run_subprocess_with_egress(env, target="https://api.openai.com/v1/models")
    assert result.status == 403
    assert "scope_denied" in result.body


def test_in_flight_rotation_does_not_break_run():
    """Property 4: rotation mid-run."""
    # Start a long-running agent that calls Anthropic every 5s.
    # Rotate ANTHROPIC_API_KEY in Infisical at t=10s.
    # Assert all calls succeed; calls at t<10s use old key, calls at t>=10s use new key.
```

These three tests are the entire enforcement story made executable.

---

## 12. Open questions for the maintainer

None — three decisions locked 2026-04-26 (hybrid model, two-tier API key scopes for the Sprint 2 public API, all working session screenshots in `M:\Code\LEGACY-DEV\TEMP`). Sprint 2 prompt next.
