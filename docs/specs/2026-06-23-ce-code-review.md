# AgeniusDesk CE — Code Review (WIP)

**Review date:** 2026-06-23
**Reviewer:** Claude (full codebase audit against spec `2026-06-22-public-n8n-edition-fork.md`)

---

## Verdict:  ✅ Clean — no blocking issues

The CE fork is in excellent shape. All 13 removed modules are gone, all cross-imports are cleaned up, licensing/telemetry/Infisical/vault are fully stripped, and the Docker/compose/docs surface is public-ready. The issues below are all cosmetic — dead comments, stale docstrings, and one dead code path. Nothing will break at import time or runtime.

---

## ✅ Verified Clean (What Was Checked)

### Backend modules (19 kept, 0 removed remain)
`admin, assistant, dashboard_mcp, docker_mgr, errors, health, insights, knowledge, messages, modules, n8n_credentials, n8n_proxy, notes, notifications, player, public_api, themes, webhooks`

### Frontend views (18 kept, 0 removed remain)
`admin, assistant, backup, codelab, containers, dashboard, errors, import, insights, knowledge, knowledge-connectors, knowledge-instructions, music, notes, secrets, settings, settings-modules, workflows`

### `main.py` — all removed references gone
- ✅ No Infisical `hydrate_env()` calls
- ✅ No `agent_chat.start_slack()`
- ✅ No terminal proxy mount
- ✅ No Claude OAuth callback proxy mount

### `app.js` — all removed imports gone
- ✅ No `agentsView`, `agentBuilderView`, `terminalView`, `analyticsView`, `secondBrainView`, `pveView`, `researchView`, `langgraphView`, `feedbackModal`
- ✅ No `GATED_VIEWS`, `applyLicenseGating`, `loadLicense`, `window.__license`
- ✅ No `initAgentsChildren()`
- ✅ No license-badge/upgrade wiring

### `index.html` — all removed nav items gone
- ✅ No PostHog script or `phc_` key
- ✅ No Proxmox, Agents/Agent Lab, Research, LangGraph, Terminal, Beta Feedback
- ✅ No license-badge div or upgrade button
- ✅ Code Lab is a flat nav item (not under Agents parent)

### `docker-compose.yml` — single service
- ✅ Only `dashboard` service
- ✅ No vault, terminal, digest, reflect, youtube-transcribe, youtube-whisper
- ✅ No profiles
- ✅ No research/blog bind mounts or BLOG_WRITER env vars
- ✅ `extra_hosts` for `host.docker.internal:host-gateway` (Linux-friendly)

### `Dockerfile` — minimal
- ✅ Only `.[assistant]` extra
- ✅ No `openssh-client`, no `scripts/` copy

### `pyproject.toml` — clean deps
- ✅ No `slack-bolt`, `pydantic-ai`, `langgraph` extras
- ✅ Core deps: fastapi, uvicorn, httpx, aiosqlite, pydantic-settings, websockets, python-multipart, cryptography, mcp, aiodocker
- ✅ Assistant extras: qdrant-client, anthropic, openai, fastembed

### Cross-import audit (all 5 critical items from spec review resolved)

| # | File | Issue | Status |
|---|---|---|---|
| 1 | `dashboard_mcp/server.py` | telemetry/second_brain/license imports | ✅ Removed |
| 2 | `assistant/bindings/grant.py` | vault imports | ✅ Entire bindings/ subpackage deleted |
| 3 | `notes/router.py` | license/telemetry imports | ✅ Removed |
| 4 | `config_overlay.py` | vault entries in OVERLAY_MAP | ✅ Removed |
| 5 | `public_api/summary.py` | agent_run_counts | ✅ Removed |

### License/telemetry removal
- ✅ No `backend/license.py`
- ✅ No `backend/modules/telemetry/`
- ✅ No `require_feature` or `get_license` anywhere in backend
- ✅ No `GATED_VIEWS` or `__license` in frontend
- ✅ No PostHog in index.html
- ✅ `LICENSE` file is MIT

### Secrets
- ✅ `secrets.js` is single-pane "Encrypted Secrets" — no Infisical/Agent Vault tabs
- ✅ `admin/router.py` has no Infisical routes or license routes
- ✅ `settings.js` has no License tab, no Infisical tab

### Docs & repo hygiene
- ✅ `langgraph.json` — not present
- ✅ `.claude/` — not present
- ✅ `scripts/` — not present
- ✅ `services/` — not present
- ✅ `terminal/` — not present
- ✅ `README.md` — public product pitch, MIT, docker compose quickstart
- ✅ `CLAUDE.md` — contributor-facing, no infra/LXC/business references
- ✅ `CHANGELOG.md` — reset to 0.1.0 Community Edition
- ✅ `CONTRIBUTING.md` — scrubbed, dev setup, code style
- ✅ `docs/DEPLOY.md` — generic Docker self-host, no LXC-213
- ✅ `docs/CONFIG.md` — clean config reference
- ✅ No "Sustainable Use License" or "source-available" strings in any doc

---

## ⚠️ Minor Issues (Cosmetic — No Runtime Impact)

### 1. `config_overlay.py` line 1 — stale vault reference in docstring
```python
"""Non-secret runtime configuration discovered by post-deploy hooks. Secrets live in data/secrets.json (Fernet-encrypted) or data/.vault_admin_token. Never write a secret here."""
```
**Fix:** Remove `or data/.vault_admin_token`.

### 2. `public_api/router.py` line 226 — stale LangGraph comment
```python
    LangGraph triage agent's fleet_health tool (in-process, no self-HTTP).
```
**Fix:** Reword to remove LangGraph reference (e.g., "fleet_health tool for external monitoring").

### 3. `n8n_proxy/router.py` lines 37, 80 — stale "beta LXC fleet" comments
```python
    # Optional UI login for this n8n instance. Used on the beta LXC fleet where
    # beta LXC fleet that's a compose-internal hostname (e.g.
```
**Fix:** Reword to remove beta LXC references.

### 4. `notes/router.py` line 3 — stale spec reference
```python
API contract frozen by docs/specs/second-brain-integration-2026-04-18.md §2.
```
**Fix:** Remove or update — the second-brain spec doesn't exist in the CE repo.

### 5. `assistant/providers.py` — dead `_agent_lab_persona()` code path
The `_agent_lab_persona()` function and `surface == "agent-lab"` branch still exist. Since Agent Lab was removed, `surface` will never be `"agent-lab"`, so this code is never reached. The fallback text references "Pydantic AI agent Python" which is misleading for CE.
**Fix:** Remove `_agent_lab_persona()`, the `_AGENT_LAB_PERSONA_CACHE` global, and the `surface == "agent-lab"` branch in `chat()`. Also remove the Dev-MCP grounding note that follows it.

### 6. `settings.js` line 1431 — stale comment
```javascript
      // Notify other open views (e.g. Agent Lab) that AI config changed so
```
**Fix:** Remove "Agent Lab" reference.

### 7. `dashboard_mcp/server.py` — stale terminal references in comments
- `list_secrets_metadata` tool docstring: "or the local agdctl CLI inside the terminal"
- Transport security comment: "The terminal sidecar reaches us as `dashboard:3000`"
**Fix:** Remove terminal references.

---

## Summary

| Category | Count |
|---|---|
| Blocking issues | **0** |
| Minor cosmetic issues | **7** |
| Verified-clean checks | **30+** |

The CE fork is ready for a `docker compose build && up` smoke test. The 7 cosmetic issues are all dead comments/docstrings — zero impact on functionality. Fix them at leisure before the first public tag.