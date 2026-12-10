# Spec Review: `2026-06-22-public-n8n-edition-fork.md`

**Review date:** 2026-06-23
**Reviewer:** Claude (codebase audit against live `ageniusdesk` working tree)

---

## Overall Assessment

The spec is **architecturally sound** — the module disposition is correct, the licensing/secrets/telemetry removal plan is thorough, and the build order is logical. The issues are all in the **cross-import cleanup detail** — the spec correctly identifies the risk areas (§15) but doesn't enumerate the specific line-level fixes needed. Addressing the 8 critical items below before the squash will prevent a broken build on first `docker compose up`.

---

## Critical: Cross-Import Breakage (Will Fail at Import Time)

These are imports from modules the spec marks as **Remove** that are still referenced by modules marked as **Keep**. Deleting the source module without fixing these will crash the app on boot.

### 1. `dashboard_mcp/server.py` — 3 removed-module imports

```python
# Line 20 — telemetry is removed (§3.1, §7)
from backend.modules.telemetry import record as _record_event

# Line 314 — second_brain is removed (§3.1)
from backend.modules.second_brain.router import search as _sb_search

# Line 396 — license is removed (§5)
from backend.license import require_feature

# Line 464 — license is removed (§5)
from backend.license import get_license
```

**Impact:** The `search_context` MCP tool (lines 306-315) is entirely dependent on `second_brain`. The `_gate_dashboard_mcp()` function (lines 394-397) calls `require_feature`. The `mount_on` function (lines 460-479) calls `get_license().has_feature()`. The telemetry instrumentation wrapper (lines 436-448) calls `_record_event`.

**What the spec says:** §15 mentions checking `dashboard_mcp` for `second_brain` and `telemetry` but doesn't specify the resolution for each.

**Recommended resolution:**
- Remove the `search_context` tool entirely (it depends on `second_brain` which is gone)
- Remove the `_gate_dashboard_mcp()` function and its call site in `mount_on`
- Remove the `require_feature`/`get_license` gate from `mount_on` — MCP is always on
- Remove the telemetry import and the `_instrumented_call_tool` wrapper (lines 436-448)

### 2. `assistant/bindings/grant.py` — imports from `vault` (removed)

```python
# Line 64
from backend.modules.vault.client import (...)

# Line 121
from backend.modules.vault.service_map import SECRET_TO_SERVICE
```

**Impact:** The entire `assistant/bindings/` subpackage exists to serve the agent binding/resolution system (D1 agent resource bindings). With `agents`, `harness`, and `vault` all removed, this subpackage is dead code.

**What the spec says:** §15 mentions checking `assistant` for `vault` but doesn't specify the resolution.

**Recommended resolution:** Delete the entire `backend/modules/assistant/bindings/` subpackage. Verify no code in `assistant/` (outside `bindings/`) imports from it. The `assistant` module's core chat/RAG/MCP functionality doesn't depend on bindings.

### 3. `notes/router.py` — imports from `license` and `telemetry` (both removed)

```python
# Line 18
from backend.license import require_feature

# Line 21
from backend.modules.telemetry import record as _record_event

# Line 27
require_feature("notes")
```

**Impact:** Notes module won't load. The spec correctly identifies `notes` as **Keep** but doesn't flag these imports.

**Recommended resolution:** Remove the `require_feature` guard (notes are always on). Remove the telemetry import and any `_record_event(...)` call sites in the router.

### 4. `config_overlay.py` — vault entries

```python
# Lines 17-18
("vault", "admin_url"): "vault_admin_url",
("vault", "proxy_url"): "vault_proxy_url",
```

**Impact:** Non-fatal (these are just config keys that won't be populated), but dead config. The spec's §15 asks about `config_overlay` and Infisical but misses the vault entries.

**Recommended resolution:** Remove the vault entries from the `OVERLAY_MAP`.

### 5. `public_api/summary.py` — agent run counts

The `_agent_run_counts()` function (lines 16-72) scans `data/agent-runs/` and returns `agent_run_count_today`, `agent_run_failed_24h`, `in_flight_agent_runs`. With agents/harness removed, this will always return zeros.

**Recommended resolution:** Remove `_agent_run_counts()` and the three agent-run fields from the `build_ha_summary()` response. The rest of the summary (version, instance count, error counts) is still useful.

---

## High: Missing from the Spec (Will Cause Build/Runtime Failures)

### 6. `app.js` — incomplete import removal list

§4 says to remove `agentsView` and `agentBuilderView` imports. But the following imports also need removal and aren't explicitly listed:

| Import | Reason |
|---|---|
| `import * as terminalView from './views/terminal.js'` | terminal removed |
| `import * as analyticsView from './views/analytics.js'` | analytics removed |
| `import * as secondBrainView from './views/second-brain.js'` | second_brain removed |
| `import * as pveView from './views/pve.js'` | proxmox removed |
| `import * as researchView from './views/research.js'` | research removed |
| `import * as langgraphView from './views/langgraph.js'` | langgraph removed |
| `import * as feedbackModal from './components/feedback-modal.js'` | feedback removed |

Plus their corresponding keys in the `views` map (lines 47-72).

### 7. `index.html` — incomplete nav item removal list

§4 covers the Agents → Code Lab revision. But these nav items also need removal and aren't explicitly listed:

- Proxmox button (`data-view="pve"`) in Daily Ops group
- Research button (`data-view="research"`) in Build/Connect group
- LangGraph button (`data-view="langgraph"`) in Build/Connect group
- Terminal button (`data-view="terminal"`) in Build/Connect group
- Beta Feedback button (`id="feedback-sidebar-btn"`) in Admin/System group

### 8. `pyproject.toml` — `slack-bolt` not mentioned

The core dependencies include `slack-bolt>=1.21.0` which exists solely for `agent_chat`'s Slack Socket Mode. The spec removes `agent_chat` (§3.1) but doesn't mention removing `slack-bolt` from dependencies.

### 9. `Dockerfile` — `openssh-client` not mentioned

```dockerfile
RUN apt-get update && apt-get install -y --no-install-recommends openssh-client \
    && rm -rf /var/lib/apt/lists/*
```

The comment says this is "for the infra-bus real effects (Proxmox/LXC/Pi-hole reach over ssh)". With `infra_bus_adapter` and `proxmox` removed, this is dead weight.

### 10. `docker-compose.yml` dashboard service — Agenius-specific bind mounts

The dashboard service has these bind mounts that reference `../private-monorepo/` paths which won't exist for public users:

```yaml
- ${RESEARCH_OUTPUT_HOST_PATH:-./data/research}:/app/research-output
- ${BLOG_WRITER_SOURCE_HOST_PATH:-../private-monorepo/research-vault/research/ai-engineering}:/app/blog/sources:ro
- ${BLOG_WRITER_OUTPUT_HOST_PATH:-../private-monorepo/products/apps/ageniusdesk-site/src/content/blog}:/app/blog/output
```

And these environment variables:
```yaml
BLOG_WRITER_SOURCE_DIR: /app/blog/sources
BLOG_WRITER_OUTPUT_DIR: /app/blog/output
BLOG_WRITER_SANDBOX: "1"
```

The spec mentions removing "research/blog bind mounts" in §9 but the language is vague ("the `../private-monorepo/research-vault/...` paths"). The BLOG_WRITER paths are different from the research-vault path and need explicit mention.

### 11. `docker-compose.yml` — `AGD_EXTERNAL_URL` env var

The dashboard service likely has `AGD_EXTERNAL_URL` in its environment (used by the terminal's Claude OAuth). With terminal removed, this should be removed.

---

## Medium: Spec Gaps & Ambiguities

### 12. Module count mismatch

§13 step 2 says "remove the 13 modules in §3.1". The matrix actually lists **14** modules for removal (agent_chat, agents, analytics, feedback, harness, infra_bus_adapter, langgraph_agent, proxmox, research, second_brain, telemetry, vault — that's 12 — plus terminal which isn't in the matrix at all). The actual count is 13 if you include terminal, but the matrix doesn't list it.

**Fix:** Add `terminal` to the §3.1 disposition matrix as **Remove**, bringing the total to 13.

### 13. `search_context` MCP tool — fate unclear

The `dashboard_mcp/server.py` `search_context` tool is the "unified context store" that fans out across notes, Qdrant memory, errors, messages, and agent_runs. With `second_brain` removed, the Qdrant memory path dies. The spec doesn't say whether to:
- Remove the tool entirely
- Refactor it to only search notes/errors/messages (no Qdrant)

**Recommendation:** Remove the tool. Without `second_brain`, it's just a thin wrapper over `search_notes` + `list_errors` + `list_messages`, which the caller can invoke separately. This also removes the `second_brain` import.

### 14. `assistant/bindings/` subpackage — fate unclear

The entire `bindings/` subpackage (schema, resolver, io, merge, grant) exists to serve the D1 agent resource binding system. With `agents`, `harness`, and `vault` all removed, this is dead code. The spec doesn't address it.

**Recommendation:** Delete `backend/modules/assistant/bindings/` entirely. Verify no code outside `bindings/` imports from it (the grep confirmed only internal cross-references).

### 15. "Instances" nav item — design ambiguity

§14 acceptance criteria lists "Instances" as a separate nav item under Daily Ops. In the current codebase, "Instances" is a settings shortcut (`data-view="instances"` → `SETTINGS_SHORTCUTS` → `window.__goSettings('instances')`). The spec implies it should become a direct nav button with its own view.

**Question:** Is there an `instances.js` view? No — it's a settings tab. Either the acceptance criteria needs updating, or an instances view needs to be built.

### 16. `initKnowledgeChildren()` — gate check

In `app.js`, `initKnowledgeChildren()` (lines 217-228) checks `GATED_VIEWS[viewName]` before navigating. After license removal, this gate check becomes dead code. The spec mentions removing `GATED_VIEWS` but doesn't call out this specific function.

### 17. `pydantic-ai` in assistant extras

`pyproject.toml` line: `"pydantic-ai[anthropic,openai]==1.99.0"` is in the `assistant` optional dependencies. The spec says to remove `pydantic-ai` from `pyproject.toml`/Dockerfile "if present" (§4 step 5). The grep confirmed no code in `assistant/` actually imports `pydantic_ai` — it's only in the dependency list. Safe to remove.

### 18. `qdrant-client` in assistant extras

`pyproject.toml` has `qdrant-client>=1.12.0` in the assistant extras. The `knowledge` module's `backends.py` uses Qdrant as its only backend. This is fine — the knowledge module is kept, and users can point it at their own Qdrant instance. But the spec should note that `qdrant-client` stays.

---

## Low: Documentation & Polish

### 19. Spec self-referencing

§12 says to remove `docs/specs/` referencing removed features. This spec itself is in `docs/specs/`. It should be kept (or moved to `docs/specs/archive/`) as the design record for the fork.

### 20. `langgraph.json` at repo root

§3.1 says to drop `langgraph.json` at repo root. Verified: this file exists and is the LangGraph Studio entrypoint. Should be added to the §12 removal list explicitly.

### 21. `.env.example` rebuild

§9 says to rebuild `.env.example` from scratch. The spec lists what to keep (§11) but doesn't provide the actual content. Consider adding a concrete `.env.example` template to the spec appendix.

### 22. `frontend/js/components/feedback-modal.js`

The `feedback` module is removed (§3.1), and the feedback sidebar button should be removed from `index.html`. But `app.js` also imports `feedbackModal` from `./components/feedback-modal.js`. This import needs removal, and the component file itself should be deleted (or kept if it's used elsewhere — verify).

---

## Summary of Required Spec Updates

| # | Severity | Section | Issue |
|---|---|---|---|
| 1 | Critical | §3.1/§15 | `dashboard_mcp/server.py` imports from telemetry, second_brain, license |
| 2 | Critical | §3.1/§15 | `assistant/bindings/grant.py` imports from vault |
| 3 | Critical | §3.1/§15 | `notes/router.py` imports from license, telemetry |
| 4 | Critical | §15 | `config_overlay.py` vault entries |
| 5 | Critical | §3.1 | `public_api/summary.py` agent_run_counts references |
| 6 | High | §4 | Incomplete `app.js` import removal list |
| 7 | High | §4 | Incomplete `index.html` nav item removal list |
| 8 | High | §10 | `slack-bolt` dependency not mentioned |
| 9 | High | §9 | Dockerfile `openssh-client` not mentioned |
| 10 | High | §9 | docker-compose BLOG_WRITER/RESEARCH bind mounts |
| 11 | High | §9 | `AGD_EXTERNAL_URL` env var |
| 12 | Medium | §3.1 | `terminal` missing from module matrix |
| 13 | Medium | §15 | `search_context` MCP tool fate unclear |
| 14 | Medium | — | `assistant/bindings/` subpackage fate unclear |
| 15 | Medium | §14 | "Instances" nav item design ambiguity |
| 16 | Medium | §5 | `initKnowledgeChildren()` gate check |
| 17 | Medium | §10 | `pydantic-ai` in assistant extras (safe to remove) |
| 18 | Low | §10 | `qdrant-client` stays (worth noting) |

---

## Verdict

The spec is **architecturally sound** — the module disposition is correct, the licensing/secrets/telemetry removal plan is thorough, and the build order is logical. The issues are all in the **cross-import cleanup detail** — the spec correctly identifies the risk areas (§15) but doesn't enumerate the specific line-level fixes needed. Addressing the 8 critical items above before the squash will prevent a broken build on first `docker compose up`.