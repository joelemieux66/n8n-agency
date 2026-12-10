# F — Secrets architecture (Local Store + Infisical + Agent Vault)

**Status:** revised 2026-04-26 (v2 — post Sprint 2 hybrid-Vault fork)
**Owner:** agd-architect
**Plan refs:** `docs/notes-2026-04-25.md` §F1, §F2, §F3; `docs/specs/agent-vault-implementation.md` (hybrid model)
**Builder hand-off:** see Section 9 ("Files agd-builder will edit")

---

## 0. What changed in v2

The original spec (2026-04-25) treated Agent Vault as a sidecar AGD process holding a `secret_refs` table and resolving credentials on demand by fan-out to Local Store / Infisical. That design assumed AGD owned the Vault implementation.

Mid-Sprint 2 (2026-04-26) we forked `dangtony98/agent-vault` and locked the hybrid model: **Vault is now an upstream Go binary deployed as a managed container**, with its own AES-256-GCM credential store at rest. AGD is the orchestrator + UI shim. Full architectural rationale: `docs/specs/agent-vault-implementation.md` §0.

This forces three real spec changes:

1. **§2.3 — Agent Vault tab role.** No longer "registry + broker over Local/Infisical." Now: "managed credential plane with its own at-rest store; AGD pushes values via admin API on mirror, re-pushes on rotation."
2. **§3 — `secret_refs` table.** Purpose narrows from "lookup table consulted on every request" to "AGD-side bookkeeping of which names are mirrored to Vault." The 60s TTL cache (§4.1) and the resolution-fan-out (§2.4 step 2) go away — Vault holds the value, no fan-out.
3. **§4.1 — Mirror semantics.** Was "fetch from source on every request, 60s cache." Now: "push value to Vault at mirror time, re-push on Local/Infisical rotation event." Operationally simpler, audit story shifts to Vault's audit log.

What stays unchanged:
- §1 problem statement (the mental-model coherence problem is the same).
- §2.1 / §2.2 (Local Store and Infisical job descriptions — they still describe scratch and shared/team).
- §2.4 step 1 + steps 3–4 (env override + Local fallback + literal fallback).
- §5 (SecretValue + F3 boundary tests). Still load-bearing; the fact that Vault holds values doesn't change AGD's no-leak property for AGD-side code paths.
- §6 most endpoints; the `/api/vault/refs*` endpoints now proxy Vault admin API calls instead of writing to `secret_refs`.
- §7 (C1 tenancy hook), §8 (single-tenant default), §10 (resolved decisions list — refinements only).

Sections rewritten below: §2.3, §2.4, §3, §4, §4.1. The rest is preserved from v1.

---

## 1. Problem

Three secret-storage tabs ship today (Local Store, Infisical, Agent Vault) and they are mutually independent silos. Symptoms:

- A user adds `OPEN_AI_KEY` in Local Store, sees nothing in Infisical, and assumes one of them is broken.
- Agent Vault duplicates Local Store semantics (encrypted name → value table) without explaining what makes it different.
- No documented contract for which store is authoritative when the same name lives in two places.
- F3 risk: there is no enforcement that prevents a raw decrypted secret value from landing in a `messages` row, a WebSocket event payload, or a log line during a sync action that does not yet exist.

The product needs **one mental model** for secrets across the three tabs, plus a security boundary that survives the cross-tab actions F2 introduces.

---

## 2. Job descriptions per tab (the F1 lock-in)

These job descriptions are the contract. Anything in code or copy that contradicts them is a bug.

### 2.1 Local Store — *scratch / dev-only*
- **Mechanism:** Fernet-encrypted `data/secrets.json`, master key at `data/.secret_key`.
- **When to use:** prototyping on a fresh install, single-operator deployments without a corporate vault, throwaway test secrets.
- **When NOT to use:** anything shared across users, anything you want rotated, anything that should survive a wipe of `data/`.
- **Why keep it when Infisical is configured:** zero-network bootstrap (works before Infisical is reachable), unit-test fixtures, recovery escape hatch when Infisical is down. Also: per-secret instance scoping (`secret_scope.json`) is a Local Store-only feature consumed by the n8n credential mirror.
- **Authority:** authoritative for a name **only when the name does not exist in Infisical AND no `secret_refs` row in Vault points elsewhere.**

### 2.2 Infisical — *source of truth for shared / team / production*
- **Mechanism:** REST against the self-hosted Infisical workspace via `backend/modules/admin/infisical_client.py`.
- **When to use:** production secrets, multi-operator teams, anything subject to audit / rotation / RBAC.
- **When NOT to use:** transient values that should not leave the box.
- **Authority:** authoritative for any name that exists in Infisical, **with one operator-controlled override** — `hydrate_env(overwrite=False)` keeps a `.env` / compose `environment:` value over the vault value (CLAUDE.md "Secret resolution order"). That override is the only legitimate way to beat Infisical.

### 2.3 Agent Vault — *managed credential plane for agent egress (v2)*
- **Mechanism:** upstream `Mfrostbutter/agent-vault` (Go binary, fork of Infisical's open-source agent-vault) deployed as a managed container via the L marketplace. Egress proxy at `:7080`, admin API at `:7081`. AES-256-GCM at rest, Argon2id KDF, scope tokens for agent egress allow-listing.
- **What changes in v2:** Vault holds its own encrypted credential store. AGD pushes values to Vault at mirror time via `vault_client.upsert_credential(name, value)` — Vault is no longer a fan-out broker over Local/Infisical. Rotation on the Local/Infisical side triggers an AGD-side handler that re-pushes to Vault, keeping its at-rest copy current.
- **The proxy model:** agent subprocesses get `HTTP_PROXY=http://vault:7080` + a scope token. They make ordinary HTTPS calls; Vault transparently injects auth headers at egress based on the host pattern + service registry. No agent-side SDK, no `agd_vault.client` Python module to maintain.
- **Authority:** authoritative at egress time for any service it has been configured for (anthropic, openai, qdrant, etc.). The mirror semantics make Vault a *second* at-rest copy of operator-opted-in credentials; Local Store and Infisical remain the operator-facing source-of-truth for those credentials, with Vault holding the runtime copy used by agent egress.
- **What survives from v1:** the F1 mental-model coherence requirement — operators see one consistent story across the three tabs. The cross-tab "Mirror to Agent Vault" action is the F2 deliverable, just with new under-the-hood semantics (push, not register).

### 2.4 The resolution order (v2 — narrower than v1)

For any `$NAME` reference inside AGD's process (chat dock, settings UI, knowledge ingest, in-process agents), in order:

1. `os.environ[NAME]` — operator override / Infisical hydrate target. (Unchanged.)
2. `data/secrets.json[NAME]` — Local Store. (Unchanged.)
3. Empty / literal `"$NAME"` fallback. (Unchanged.)

**Vault is no longer in the AGD-side resolution path.** Vault's role is *runtime credential injection at agent egress*, not synchronous lookup for AGD's own code. This is the v2 simplification: AGD-side resolution stays AGD-internal; Vault handles the subprocess egress boundary as its own concern.

The `AGD_VAULT_REFS_ENABLED` and `AGD_VAULT_REFS_REQUIRED` env vars from v1 retire — they were gates on the now-removed step 2. Sprint 2.5's runner change replaces them with a simpler "if the agent is a subprocess, Vault egress is mandatory" rule (per `docs/specs/agent-vault-implementation.md` §7c).

---

## 3. `secret_refs` table (v2 — bookkeeping, not lookup)

Lives in **AGD's** SQLite (not Vault's) — `data/agd.db`. Vault has its own credential store; this table is AGD-side bookkeeping that records *which AGD-known names are mirrored to Vault* so the cross-tab UI can show mirror status, the rotation handler knows what to re-push, and the operator can audit "which of my Local/Infisical credentials have a runtime copy in Vault."

### 3.1 Schema (v2)

```sql
CREATE TABLE IF NOT EXISTS secret_refs (
    name            TEXT PRIMARY KEY,
    source_backend  TEXT NOT NULL CHECK (source_backend IN ('local', 'infisical')),
    source_path     TEXT NOT NULL DEFAULT '',   -- Infisical: "/<env>/<path>". Local: "" (always secrets.json).
    vault_service   TEXT,                       -- Vault service name this credential is bound to (e.g. "openai"). NULL = mirrored as a bare credential, not bound to a service.
    tenant_id       TEXT NOT NULL DEFAULT 'default',  -- C1 hook; see §7.
    created_at      REAL NOT NULL,
    last_pushed     REAL,                       -- nullable: NULL until first successful push to Vault.
    last_error      TEXT                        -- nullable: last push error string for UI surfacing.
);
CREATE INDEX IF NOT EXISTS idx_secret_refs_backend ON secret_refs(source_backend);
CREATE INDEX IF NOT EXISTS idx_secret_refs_tenant  ON secret_refs(tenant_id);
```

**v2 changes from v1:**
- Lives in `data/agd.db`, not `vault.db`. (Vault owns its own DB at `/data/vault.db` inside the container, not co-located with AGD.)
- Drops `'vault'` from `source_backend` check — Vault is no longer a *source*; it's the *destination*.
- `scopes_json` (v1) renamed to `vault_service` (v2) — singular, references the Vault service registry. The "scopes" concept moved to scope tokens minted at runtime, not stored on the ref.
- `last_synced` → `last_pushed` — the operation is push-to-Vault, not fetch-from-source.

### 3.2 Index strategy

- `name` is the primary key (lookups are by name; collisions are illegal).
- `idx_secret_refs_backend` supports the background sync job's "iterate all Infisical refs" query.
- `idx_secret_refs_tenant` supports the C1 fan-out filter once tenancy lands. Cheap to add now; deleting an unused index later is free.

### 3.3 Migration plan

Idempotent SQL run inside `vault/main.py` `lifespan()` after the existing `_DDL` `executescript`:

```python
# After await _db.executescript(_DDL):
await _migrate_secret_refs(_db)
```

Where `_migrate_secret_refs` is the function stubbed in `vault/migrations/001_secret_refs.py` (Section 9 stub). The function:

1. `CREATE TABLE IF NOT EXISTS secret_refs ...` (the schema above).
2. `CREATE INDEX IF NOT EXISTS ...` for both indexes.
3. No `ALTER` needed — the table is new. Future column adds use `PRAGMA table_info(secret_refs)` then conditional `ALTER TABLE` (mirror the pattern in `backend/database.py:_migrate()`).

**Default for existing rows:** N/A — table is new and starts empty. Existing Local Store + Infisical secrets are NOT auto-mirrored; mirroring is opt-in per F2 ("Mirror to Agent Vault" action).

**Rollback story:** the `secret_refs` table is purely additive. Rollback is `DROP TABLE secret_refs`. Local Store and Infisical resolution paths are untouched, so dropping the table reverts behavior to the current (today) state. Operationally, this means:
- Set a feature flag `AGD_VAULT_REFS_ENABLED` (default `true` once shipped). When `false`, step 2 of the resolution order is skipped — even if rows exist, they are inert.
- Rollback procedure: flip the flag → drop table → ship. No data loss in Local or Infisical.

### 3.4 What `secret_refs` is **not**

- Not a value store. `value_enc` is intentionally absent. Vault never persists the resolved plaintext for a `secret_refs` row.
- Not a cache. `last_synced` records when we last successfully resolved the ref, for UI surfacing only — every `fetch_credential` call against a `secret_refs` row goes back to the source.
- Not a broker token store. Short-lived agent tokens (if/when minted) live in a separate table, out of scope for F2. **Cross-link:** D1 (`docs/specs/d1-agent-resource-bindings.md` §4.2) is the trigger that lands them — it specifies the `grants` + `grant_audit` tables and the `POST /v1/grants` / `GET /v1/grants/{token}/credential` endpoints in `vault.db`. F2's builder should not redesign that surface; consume the D1 spec as-is.

---

## 4. Cross-tab actions UX (F2)

Every secret row in any tab gains an action menu (kebab `⋮`) with three items:

| Action | Source tab | Effect |
|---|---|---|
| Copy to Local Store | Infisical, Vault-direct | POST `/api/admin/secrets` with the resolved value. Dest tab refreshes. Confirm dialog: *"This copies the plaintext value into `data/secrets.json`. Continue?"* |
| Copy to Infisical | Local Store, Vault-direct | POST to Infisical via `infisical_client.create_secret`. Same confirm dialog wording. |
| Mirror to Agent Vault | Local Store, Infisical | Insert a `secret_refs` row pointing at the source. **Value does not move.** Confirm dialog: *"Agents will be allowed to request `$NAME`; Vault will fetch its value from `<source>` on every request."* |

UI lives inline in the existing `frontend/js/views/secrets.js` (no new view). Stub markup ships in this PR (visual-only); wiring is F2 implementation work.

**Conflict UX:** if either copy action targets a destination that already holds the name, the dashboard surfaces a conflict toast (*"`$NAME` already exists in Infisical (v3). Force overwrite?"*) with two buttons: **Cancel** (default) and **Force overwrite**. Picking Force opens a small modal that demands a free-text `reason` field — submission re-fires the handler with `force: true, reason: "..."` and writes the §6.4 audit row. No reason, no force.

### 4.1 "Mirror to Agent Vault" — push semantics (v2, load-bearing)

**Decision:** push the value to Vault at mirror time via `vault_client.upsert_credential(name, value)` (Vault admin API). Vault holds its own AES-256-GCM-encrypted at-rest copy. AGD does not cache the value; AGD does not re-fetch from Local/Infisical on every agent request.

**Rotation handling.** Vault's at-rest copy must stay current with the operator-facing source.
- **Infisical-sourced refs:** AGD subscribes to Infisical's webhook on credential change events. On webhook fire, AGD reads the new value from Infisical, calls `vault_client.upsert_credential(name, new_value)`. Latency: seconds. Implementation is the same module that handles `_resolve_secret_ref` for in-process callers — extended to push to Vault when a `secret_refs` row exists for the rotated name.
- **Local-Store-sourced refs:** when an operator edits a Local Store value via the Secrets view, AGD's existing settings-save path checks for a matching `secret_refs` row and re-pushes. Unaware editors (file edits to `data/secrets.json` outside the UI) won't trigger re-push; document that as an unsupported flow and add a UI banner if the file is modified externally.

**Why this beats v1's fetch-on-request model:**
- **No fan-out latency** — agent egress hits Vault once; Vault has the value locally. Sub-millisecond credential injection vs. v1's "Vault → Infisical round trip per request."
- **No cache to reason about** — v1's 60s TTL was a tradeoff between rate-limit pressure and rotation freshness. v2 has no cache; rotations propagate via webhook in seconds, not minutes.
- **Audit log lives in Vault** — v1 split audit data between AGD's `secret_refs` (last_synced) and the resolution logic. v2 puts the audit log in Vault itself (one source of truth for "who accessed what credential when"); AGD's `secret_refs.last_pushed` is just bookkeeping for the rotation handler.
- **Unrecoverable-vault tradeoff is operator-visible** — Vault's master password is the KEK input. If lost, Vault's at-rest copy is unrecoverable. But Local Store / Infisical still have the source; the operator re-bootstraps Vault and re-mirrors. v2 makes this recovery flow real (and tested in the bootstrap re-run path); v1 obscured it.

**Push failure handling:** if `vault_client.upsert_credential` fails (Vault unreachable, 5xx), the rotation handler:
1. Records `last_error` on the `secret_refs` row, clears `last_pushed` is **not** updated (operators want to see "last good push was 4 hours ago, but the most recent attempt failed").
2. Retries with backoff (1s, 5s, 30s, 5min, 30min) for up to 6 hours.
3. After 6 hours of failures, surfaces a P1 banner: "Vault has stale credentials; agent egress may use old keys. Resolve before next agent run."
4. Does **not** block the operator's settings save. The Local Store / Infisical write is the operator's source-of-truth action; Vault sync is downstream.

### 4.2 Background sync job — v2 retired

The opt-in 5-minute sync job from v1 retires. It existed to refresh the v1 `last_synced` metadata; v2 doesn't have that semantic. Rotation propagation is webhook-driven (Infisical) or settings-save-driven (Local), not interval-polled.

**The drift detection job that replaces it:** runs hourly, reads each `secret_refs` row, and asks Vault `does this credential exist with a non-empty value?` via `vault_client.list_credentials()`. If a ref's name is missing in Vault (e.g., Vault was re-bootstrapped without re-mirroring), the row is flagged `last_error = "missing_in_vault"` and the UI surfaces a "Re-push" action. This is correctness insurance, not the rotation pipeline.

`AGD_VAULT_SYNC_INTERVAL_SECONDS` retires; `AGD_VAULT_DRIFT_CHECK_INTERVAL_SECONDS` (default `3600`) replaces it.

---

## 5. Security boundary (F3) — non-negotiable

### 5.1 The "secret value" type

A new wrapper type, defined once and reused:

```python
# backend/modules/secrets/types.py  (new module — Section 9)

class SecretValue:
    """Wraps a plaintext secret. repr() and str() never disclose the value.
    Use .reveal() at the single point where the value enters the network call.
    """
    __slots__ = ("_v",)

    def __init__(self, v: str):
        self._v = v

    def reveal(self) -> str:
        return self._v

    def __repr__(self) -> str:        # never log the value
        return f"<SecretValue len={len(self._v)}>"
    __str__ = __repr__

    def __eq__(self, other) -> bool:  # constant-time compare against another SecretValue
        if not isinstance(other, SecretValue):
            return NotImplemented
        import hmac
        return hmac.compare_digest(self._v, other._v)

    def __hash__(self):
        raise TypeError("SecretValue is unhashable; do not use as dict key.")
```

`SecretValue` is the return type of every cross-tab "Copy to ..." backend handler and every internal sync resolution. It is unwrapped via `.reveal()` exactly once: at the point the value is HTTP-POSTed to Infisical, written to `secrets.json`, or returned to the agent as the body of `GET /v1/credentials/{name}`.

### 5.2 Code paths that see raw secret values today + F3 enforcement

| Path | Sees plaintext | F3 enforcement |
|---|---|---|
| `_resolve_secret_ref` (`config.py`) | yes — returns `str` | Wrap return in `SecretValue` at all new call sites under F2. Existing call sites stay on `str` for now to minimize blast radius (separate refactor). |
| `decrypt_value` (`config.py`) | yes | Same as above. |
| `infisical_client.list_secrets` (`infisical_client.py:69`) | yes — payload contains values | Already `httpx`-only; add a redacted-repr wrapper before any `logger.info` that touches the secret object. Lint rule: no `logger.*` line in `infisical_client.py` may include `%s` against a value-bearing field. |
| `infisical_client.hydrate_env` | yes — sets `os.environ` | Already correct: logs `name` only, never `value`. Add a regression test (§5.3.4). |
| Vault `_decrypt` (`vault/main.py:130`) | yes | Already returns `str` to the HTTP handler. The handler is in the Vault sidecar, which has no `messages` table and no WebSocket — already isolated. |
| Vault router proxy (`backend/modules/vault/router.py`) | yes — `body.value` in `_CredentialRequest` | Add explicit `# noqa: F3 — leaves process via vault.store_credential only` comment + a unit-test assertion that no log line contains the literal value. |
| **NEW** F2 sync job | yes (transiently, on resolve) | Must not emit a `messages` row, must not call `manager.broadcast()`. Enforced by code review + unit test §5.3.3. |
| **NEW** F2 cross-tab "Copy to ..." handlers | yes | Same constraints; toast/messages emit name only, never value. |

### 5.3 The unit test

Path: `tests/test_secrets_security_boundary.py` (new).

Mints three known test secrets at setup:

```python
TEST_SECRETS = {
    "AGD_TEST_LOCAL":     "local-canary-d5e3f7a1",
    "AGD_TEST_INFISICAL": "infisical-canary-7c2b9e88",
    "AGD_TEST_VAULTREF":  "vaultref-canary-3a1d6b04",
}
```

Each canary is a unique prefix-tagged string; substring search across captured outputs is exhaustive.

#### 5.3.1 Setup
- Patch `infisical_client` to return `AGD_TEST_INFISICAL = infisical-canary-...` from `list_secrets`.
- Insert `AGD_TEST_LOCAL` into `data/secrets.json` (test temp dir).
- Insert a `secret_refs` row for `AGD_TEST_VAULTREF` pointing at Infisical (use a stubbed source).

#### 5.3.2 Exercise
Drive the F2 surfaces end-to-end:
1. Trigger background sync job for one cycle.
2. Call every cross-tab "Copy to ..." handler in both directions.
3. Resolve `$AGD_TEST_VAULTREF` via the Vault `fetch_credential` proxy.
4. Trigger a deliberate failure (Infisical 503) on `AGD_TEST_INFISICAL`.

#### 5.3.3 Assertions

For every canary value `v` in `TEST_SECRETS.values()`:

```python
# (a) No messages table row contains v.
rows = await db.execute_fetchall("SELECT title, body FROM messages")
for r in rows:
    assert v not in (r["title"] or ""), f"leak in messages.title: {v[:8]}"
    assert v not in (r["body"]  or ""), f"leak in messages.body: {v[:8]}"

# (b) No WebSocket event payload contains v.
#     ConnectionManager is monkeypatched to record every broadcast() call.
for event, data in recorded_broadcasts:
    assert v not in json.dumps(data, default=str), f"leak in ws event {event}"

# (c) No log line (caplog) contains v.
for record in caplog.records:
    assert v not in record.getMessage(), f"leak in log: {record.name}"
    # Also check formatted args, not just message template.
    assert v not in str(record.args or ""), f"leak in log args: {record.name}"
```

#### 5.3.4 Hydrate regression
Replay `infisical_client.hydrate_env()` with `caplog` capturing at INFO; assert no canary value appears, and the existing `"Infisical hydrate: loaded %s from vault"` line resolves with **only the name**, not the value. (This guards against a future refactor that adds `%r` and accidentally includes the secret.)

#### 5.3.5 Negative control
Mint a fourth canary `AGD_TEST_DECOY = "decoy-not-a-secret"` that the test deliberately writes into a `messages` row. Assert the test's own assertion harness flags it. This proves the assertions actually fire.

### 5.4 Boundary in CI

The test runs in default `pytest` collection. No special markers. Failure breaks the build.

---

## 6. API surface (cross-tab actions)

All endpoints are dashboard-side. The dashboard mediates Vault calls — the user's browser **never** holds a Vault JWT for cross-tab actions (it does for the existing direct-write tab; that stays). Mediation lets us keep "user is logged into the dashboard" as the only auth concept the operator sees, while the dashboard process holds an admin Vault token internally.

### 6.1 New endpoints

| Method + path | Owner module | Purpose |
|---|---|---|
| `POST /api/admin/secrets/copy-to-infisical` | `backend/modules/admin/router.py` | `{name, force?: bool, reason?: str}` → resolves from Local Store, POSTs to Infisical. Returns `{ok, name, version}`. Default behavior enforces `expected_version` (or absence) and returns 409 with a conflict toast if the destination already holds the name. `force: true` bypasses the version check and **must** include a `reason` string; the handler writes a non-optional audit log row (see §6.4). |
| `POST /api/admin/secrets/copy-from-infisical` | `backend/modules/admin/router.py` | `{name, force?: bool, reason?: str}` → resolves from Infisical, writes to Local Store. Same 409-then-force semantics. Audit row required when `force: true`. |
| `POST /api/vault/refs` | `backend/modules/vault/router.py` | `{name, source_backend, source_path?, vault_service?}` → resolves the value from `source_backend`, pushes to Vault via `vault_client.upsert_credential(name, value)`, inserts the `secret_refs` row in `data/agd.db`, records `last_pushed`. 422 on source unreachable; 502 on Vault unreachable. |
| `GET /api/vault/refs` | same | List all `secret_refs` rows for the dashboard UI. Returns `[{name, source_backend, source_path, vault_service, last_pushed, last_error}]` — never the value. |
| `DELETE /api/vault/refs/{name}` | same | Remove the AGD-side ref **and** call `vault_client.delete_credential(name)` to remove Vault's at-rest copy. Does NOT delete the source (Local/Infisical) value. |
| `POST /api/vault/refs/{name}/repush` | same | Re-resolve the value from source and push to Vault. Used by (a) the operator's "Re-push" action when the drift check flagged `missing_in_vault`, (b) the Infisical webhook handler, (c) the Local Store settings-save handler. Returns `{ok, last_pushed}` or `{ok: false, error}`. Never returns the value. |

### 6.2 Auth model

- **Dashboard endpoints (`/api/admin/...`, `/api/vault/...`):** existing dashboard session cookie. No change.
- **Vault sidecar (`vault:14321`):** still demands its own JWT. The dashboard process holds a **system-scope admin token minted at Vault bootstrap time**: on first-run Vault bootstrap, the sidecar returns a system-scope token alongside the user-scope tokens. The dashboard persists it at `data/.vault_admin_token` (Fernet-wrapped via the dashboard's existing master key at `data/.secret_key`) and reuses it on every backend → Vault call. Rotation is operator-driven via a "Re-bootstrap Vault" admin action (clears `.vault_admin_token`, re-runs bootstrap, writes the new token). The browser **never** sees this token. Rejected alternatives: hardcoded token (chicken-and-egg with Fernet keying); operator env var (setup friction — kept only as an escape-hatch override `AGD_VAULT_ADMIN_TOKEN`); reuse of a user JWT (wrong scope — user tokens must not have admin powers).
- **Direct-write Vault tab (existing):** keeps its current per-user JWT in browser `sessionStorage`. We are not breaking that flow; it remains for users who want to manage Vault directly.

### 6.3 Request/response shapes

```jsonc
// POST /api/vault/refs
// request:
{
  "name": "OPENAI_API_KEY",
  "source_backend": "infisical",
  "source_path": "/prod",
  "scopes": ["agent:summarizer", "agent:triage"]   // optional
}
// 201 response:
{ "ok": true, "name": "OPENAI_API_KEY", "last_synced": 1714000000.123 }

// 422 response (source unreachable on validation resolve):
{ "ok": false, "error": "infisical_unreachable", "name": "OPENAI_API_KEY" }
```

```jsonc
// GET /api/vault/refs
{
  "refs": [
    {
      "name": "OPENAI_API_KEY",
      "source_backend": "infisical",
      "source_path": "/prod",
      "scopes": ["agent:summarizer"],
      "tenant_id": "default",
      "last_synced": 1714000000.123,
      "last_error": null
    }
  ]
}
```

### 6.4 Audit log for force-overwrite ops (non-negotiable)

Force operations (`force: true` on either copy handler) **must** write an audit row before returning. Single-tenant or not, this is non-negotiable: it is the only after-the-fact way to reconstruct who clobbered what.

Schema lives in the dashboard SQLite (added in `backend/database.py:_migrate()`):

```sql
CREATE TABLE IF NOT EXISTS secret_force_audit (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user         TEXT NOT NULL,
    name         TEXT NOT NULL,
    op           TEXT NOT NULL,    -- 'copy-to-infisical' | 'copy-from-infisical'
    old_version  TEXT,             -- nullable: NULL if dest had no version concept
    new_version  TEXT,
    reason       TEXT NOT NULL,    -- request body, required field
    created_at   REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_force_audit_name ON secret_force_audit(name);
```

Handler pseudo-flow:

1. Resolve dest current version → `old_version`.
2. Write to dest, capture `new_version`.
3. `INSERT INTO secret_force_audit (user, name, op, old_version, new_version, reason, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)`.
4. Return `{ok: true, name, version: new_version, audit_id}`.

If the audit insert fails, the whole handler returns 500 — **never** silently succeed without the audit row. Default (non-force) PUT path does not write audit (no clobber happened).

The audit table never holds plaintext secret values, only metadata. The F3 unit test (§5.3) extends to assert this.

---

## 7. Tenancy hook (C1 — not implemented now)

`secret_refs.tenant_id` ships with default `'default'` in the F2 migration. Today nothing reads it. When C1 lands:

1. The resolver gains a `tenant_id` parameter (threaded from the agent run context).
2. `secret_refs` lookup gains a `WHERE tenant_id = ?` filter.
3. Cross-tab "Copy to ..." handlers gain a `tenant_id` body field, defaulting to the caller's active tenant.
4. The C1 search-fan-out for knowledge sources is the model — same pattern, different table.

**Hook locations to remember:**
- `vault/main.py` resolver (TBD — the new `secret_refs` resolution function): where `WHERE tenant_id = ?` is added.
- `backend/modules/vault/router.py`: where `tenant_id` is read from the dashboard session.
- `backend/modules/admin/router.py` "Copy to ..." handlers: same.

We do **not** add `tenant_id` to `data/secrets.json` or to Infisical paths now. C1 will decide whether Infisical paths encode tenancy as a path prefix (`/<tenant>/<env>/...`) or as a separate workspace per tenant; that decision is C1's, not F2's.

---

## 8. Single-tenant default (today)

Until C1 lands:
- All `secret_refs` rows are written with `tenant_id = 'default'`.
- The resolver does not filter on `tenant_id` (it's a SELECT-by-name PK lookup).
- UI hides the field entirely.
- Tests assert that the column exists and defaults correctly.

---

## 9. Files agd-builder will edit

### 9.1 New files
- `vault/migrations/001_secret_refs.py` — stub created in this PR (Section 11). Builder fills the `_migrate_secret_refs(db)` body.
- `backend/modules/secrets/__init__.py` — new module package, re-exports `SecretValue`.
- `backend/modules/secrets/types.py` — `SecretValue` per §5.1.
- `backend/modules/secrets/sync.py` — background sync job (asyncio task spawned in `backend/main.py` lifespan). Reads `AGD_VAULT_SYNC_INTERVAL_SECONDS`; no-op when unset/zero.
- `tests/test_secrets_security_boundary.py` — the F3 test from §5.3.

### 9.2 Modified files
- `vault/main.py` — call `_migrate_secret_refs` in `lifespan`; add resolver function `_resolve_secret_ref_via_table(name)`; add `GET /v1/secret-refs`, `POST /v1/secret-refs`, `DELETE /v1/secret-refs/{name}`, `POST /v1/secret-refs/{name}/resolve`. Existing routes untouched.
- `backend/modules/vault/router.py` — add the four `/api/vault/refs*` proxy handlers per §6.1.
- `backend/modules/vault/client.py` — add helpers: `list_refs(token)`, `create_ref(name, source_backend, source_path, scopes, token)`, `delete_ref(name, token)`, `resolve_ref(name, token)`.
- `backend/modules/admin/router.py` — add `POST /api/admin/secrets/copy-to-infisical` and `POST /api/admin/secrets/copy-from-infisical`.
- `backend/config.py` — add Step 2 (Vault `secret_refs` lookup) to `_resolve_secret_ref` behind `AGD_VAULT_REFS_ENABLED` flag (default `true` once shipped, `false` until then). Implementation calls into `backend/modules/vault/client.py`; falls through silently on Vault unreachable (fail-open for resolution; see §10 Q2).
- `frontend/js/views/secrets.js` — add the kebab action menu on every row in all three tabs. Visual-only stubs ship in this PR (Section 11); wiring lands in F2 implementation.

### 9.3 No-touch (parallel sessions)
Confirmed avoid: `backend/modules/n8n_proxy/router.py`, `frontend/js/views/instances.js`, `backend/modules/docker_mgr/client.py`, `backend/modules/assistant/baseline/*`, `frontend/js/views/agent-builder.js`, `frontend/js/views/codelab.js`.

---

## 10. Resolved decisions (kept for archaeology)

These were open in the draft and got pinned during review. Kept here as a quick index back into the body sections that hold the actual decisions.

- **a. Force-overwrite on 409:** RESOLVED. Default copy handler enforces version; 409 surfaces a conflict toast. `force: true` bypasses the version check **and** writes a non-optional audit row. Single-tenant or not, audit on force ops is non-negotiable. See §6.1 + §6.4.
- **b. ~~`AGD_VAULT_REFS_REQUIRED` default~~:** RETIRED in v2. The flag gated the v1 resolution-fan-out (§2.4 step 2) which no longer exists. Sprint 2.5's runner change makes Vault egress mandatory for subprocess agents and irrelevant for in-process callers; no operator-facing toggle.
- **c. Admin Vault token storage:** RESOLVED. Bootstrap-time mint, persisted at `data/.vault_admin_token` Fernet-wrapped via the dashboard's existing master key, rotated via "Re-bootstrap Vault" admin action. Operator env var `AGD_VAULT_ADMIN_TOKEN` exists as an escape hatch only. Hardcoded and "reuse user JWT" both rejected. See §6.2 and `docs/specs/agent-vault-implementation.md` §7b. **v2 confirmed:** the upstream agent-vault binary's bootstrap flow returns the JWT exactly per this design; no changes needed.
- **d. Compound secrets (`$NAME.field`) in `secret_refs`:** punted. F2 handles bare `$NAME` only; compound mirror lands in **F-next, tracked separately**. Source-Local compound secrets show a disabled "Mirror to Agent Vault" button with tooltip *"Compound secrets cannot be mirrored yet."*
- **e. v2 — does the rotation handler block on Vault availability?** RESOLVED → no. Operator settings-save / Infisical webhook completes regardless of Vault state; rotation push is best-effort with backoff (§4.1). The "Vault stale" P1 banner surfaces after 6h of failures; operator chooses to investigate or accept. Blocking the operator on Vault availability would tie operator UX to a downstream service and produce worse failure modes than stale-credentials-with-loud-warning.

### 10.b `AGD_VAULT_REFS_REQUIRED` tradeoff (the documented bit)

The default is `false` (fail-open) for one reason: AgeniusDesk's pitch is that a fresh install works. If Vault is down or not yet bootstrapped on a new install, agents that reference `$OPENAI_API_KEY` should still resolve via Local Store / `os.environ`. Failing closed by default would mean every fresh-install demo dies until the operator bootstraps Vault.

Strict-mode tenants (compliance-driven, multi-operator, "Vault is the only path I trust") flip `AGD_VAULT_REFS_REQUIRED=true` and accept that every `$NAME` reference must hit a `secret_refs` row or fail. The env var description in `.env.example` calls this out:

```
# AGD_VAULT_REFS_REQUIRED=false
#   When false (default): if Vault is unreachable or has no secret_refs row for $NAME,
#   the resolver falls through to os.environ / data/secrets.json. Fresh installs work.
#   When true: $NAME MUST resolve via Vault; missing refs and Vault outages cause the
#   secret to resolve empty (and the agent step to fail loudly). Recommended for
#   compliance-bound deployments.
```

### 10.c Behavior notes (not open, kept for reference)

- **Vault offline at resolution time:** fail-open per (b). Cached tokens keep working until expiry.
- **Vault offline at mirror time:** fail-closed. The operator action errors and they retry. No silent half-state.
- **Deletion cascades:** explicit only. Deleting a `secret_refs` row never touches the source. Deleting a source value while a ref points at it produces a broken ref surfaced via `last_error`; UI offers a "Remove broken ref" one-click. We do not auto-cascade.
- **Same name in Local AND Infisical, different values:** resolution order in §2.4 is authoritative. Copy handlers 409 by default; force path is §6.1.

---

## 11. Stubs shipping in this PR + env-var surface

### 11.1 Stubs

- `vault/migrations/__init__.py` — empty package marker.
- `vault/migrations/001_secret_refs.py` — stub function with the SQL in a docstring, raises `NotImplementedError` and is `# TODO F2 impl`.
- `frontend/js/views/secrets.js` — three kebab-menu shells (one per tab), visual-only, `# TODO F2 impl` comment.

No backend wiring, no migration call in `vault/main.py` lifespan yet. Spec is **ready**; implementation is agd-builder's punch-list.

### 11.2 Env vars introduced by F2

| Var | Default | Meaning |
|---|---|---|
| `AGD_VAULT_DRIFT_CHECK_INTERVAL_SECONDS` | `3600` | Hourly drift check (§4.2). Asks Vault if each `secret_refs` name still has a non-empty credential entry. Set to `0` to disable. |
| `AGD_VAULT_ADMIN_TOKEN` | unset | **Escape hatch only.** When set, overrides the bootstrap-minted admin token at `data/.vault_admin_token`. Useful for disaster recovery when the dashboard's master key is rotated separately from Vault. See §6.2. |

**Retired in v2** (do not use; ignored if set):
- `AGD_VAULT_REFS_ENABLED` — gated v1's resolution fan-out, which retired.
- `AGD_VAULT_REFS_REQUIRED` — same. See §10.b.
- `AGD_VAULT_SYNC_INTERVAL_SECONDS` — replaced by `AGD_VAULT_DRIFT_CHECK_INTERVAL_SECONDS`.
- `AGD_VAULT_REF_CACHE_TTL_SECONDS` — there is no cache in v2; values live in Vault.

---

## 12. Verification (when builder lands F2)

For each item:
- **Schema:** `sqlite3 vault.db ".schema secret_refs"` matches §3.1 exactly. Indexes present.
- **Migration idempotency:** restart vault sidecar twice; no errors, no duplicate-index warnings.
- **Resolution order:** unit tests in `tests/test_config.py` covering all four steps in §2.4.
- **Cross-tab actions:** integration test that creates a Local secret, copies to Infisical (mocked), mirrors to Vault, deletes the local — verifies resolution still works via the Vault ref → Infisical path.
- **F3 boundary:** `tests/test_secrets_security_boundary.py` passes; the §5.3.5 negative control is removed before merge (it's there to prove the test fires; ship it failing-on-purpose for one CI run, then delete that block).
- **Rollback:** drop `secret_refs`, set `AGD_VAULT_REFS_ENABLED=false`, restart — existing flows unbroken.
