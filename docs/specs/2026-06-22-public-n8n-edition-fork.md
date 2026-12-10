# AgeniusDesk Community Edition — Public n8n-Focused Fork

**Status:** Draft spec
**Date:** 2026-06-22
**Author:** the maintainer (+ Claude)
**Target:** New public, source-available repository forked from the private `ageniusdesk` working tree.

---

## 1. Intent

Carve a streamlined, public-release fork out of the private AgeniusDesk that the maintainer
runs on localhost. The fork is squarely an **n8n control plane** ("Datto RMM for n8n"):
manage multiple n8n instances, watch executions/errors, write Code-node code with AI
help, run an AI assistant with MCP + knowledge, manage Docker containers, import/export/
backup workflows, and keep the music player.

Everything personal, infra-specific, experimental, or heavyweight that does not serve
that story is removed. The result must be cleanly installable by a stranger with `git
clone` + `docker compose up` and no Agenius/LEGACY infrastructure.

### Non-goals
- No Proxmox, no LangGraph agent fleet, no YouTube research, no in-browser terminal.
- No Pydantic AI agent runtime.
- No external phone-home telemetry.
- No dependency on Infisical, agent-vault sidecar, Qdrant, or any Agenius LXC.
- No commercial/licensing scaffolding — fully free, MIT, all features always on.

---

## 2. Repository & branding

| | |
|---|---|
| New repo | `ageniusdesk-ce` (Community Edition) |
| License | **MIT** — true open-source. Replaces the inherited Sustainable Use License. Anyone may install, modify, redistribute, or commercialize. |
| Source | Fork of current working tree at fork time, history squashed to a clean initial commit (the private tree contains infra references and beta artifacts not suitable for public history) |
| Product name in UI | "AgeniusDesk" (logo unchanged) |

**Fork procedure (history hygiene):** do **not** `git push` the existing history. Create
the new repo from a clean tree:

```bash
# from a clean checkout with all removals applied and verified
rm -rf .git
git init
git add -A
git commit -m "feat: AgeniusDesk Community Edition initial public release"
git remote add origin git@github.com:Mfrostbutter/ageniusdesk-ce.git
git push -u origin main
```

Rationale: the private history references LXC IDs, IPs, Infisical identities, beta fixtures,
and the live remediation demo. A squash is cleaner and safer than `git filter-repo` surgery.

---

## 3. Module disposition matrix

The backend auto-discovers modules from `backend/modules/{id}/` (each exposing `router`).
Removal is mostly "delete the directory" — the registry tolerates absence. The only hard
wiring lives in `backend/main.py` (terminal proxy, Slack start, dashboard MCP mount) and
`frontend/js/app.js` (static `import` + `views` map).

### 3.1 Backend modules (`backend/modules/`)

| Module | Disposition | Notes |
|---|---|---|
| `admin` | **Keep (modify)** | Users, env vars, local secrets store. Strip Infisical secret CRUD, `telemetry` endpoint, **and all license routes** (`/api/admin/license`, key activation). |
| `assistant` | **Keep** | AI chat: LLM providers, function calling, MCP client, RAG over knowledge. Headline AI surface. |
| `dashboard_mcp` | **Keep** | The dashboard's own MCP server (FastMCP streamable-HTTP). Mounted in `main.py`. |
| `docker_mgr` | **Keep** | Container lifecycle, SSE deploy/recreate, templates. Core "Containers" tile. |
| `errors` | **Keep** | Error webhook, sync, grouped aggregation. |
| `health` | **Keep** | Per-instance health checks. |
| `insights` | **Keep** | Execution analytics view. Was Pro-gated; gate removed (see §5). |
| `knowledge` | **Keep** | Knowledge sources / connectors / instructions. Explicitly retained. |
| `messages` | **Keep** | Generic notification webhook → dashboard toasts. |
| `modules` | **Keep** | Community module manager (plugin loader). Retained per decision. |
| `n8n_credentials` | **Keep** | n8n credential mirror. |
| `n8n_proxy` | **Keep** | Multi-instance proxy, workflows, executions. Core. |
| `notes` | **Keep** | Obsidian-compatible markdown vault (FTS5). Retained per decision; ungated. |
| `notifications` | **Keep** | event-class → Slack/Discord sinks (operator-configured, opt-in, no baked keys). |
| `player` | **Keep** | Music player. Explicitly retained. |
| `public_api` | **Keep** | `/api/v1` X-API-Key REST surface. Retained per decision. |
| `themes` | **Keep** | Theme JSON overrides. |
| `webhooks` | **Keep** | Inbound webhook registry. |
| `agent_chat` | **Remove** | Slack Socket-Mode invocation of the LangGraph fleet. Unwire `start_slack()` from `main.py`. |
| `agents` | **Remove** | Claude Code agent-roster run history (hook capture). Tied to the removed Agents view. |
| `analytics` | **Remove** | Cloudflare/PostHog/Meta aggregator (external phone-home). |
| `feedback` | **Remove** | Beta feedback → Discord webhook. |
| `harness` | **Remove** | Pydantic AI / agent run harness backing Agent Lab's agent mode. Verify no kept module imports it. |
| `infra_bus_adapter` | **Remove** | Live Agenius infra fleet adapter. Personal infra. |
| `langgraph_agent` | **Remove** | LangGraph ops-triage agent. Drop `langgraph.json` at repo root + Studio entrypoint. |
| `proxmox` | **Remove** | Proxmox VE cluster management. |
| `research` | **Remove** | YouTube transcribe + breakdown. Drop whisper/caption sidecars. |
| `second_brain` | **Remove** | Voyage/Qdrant hybrid memory. Personal + deprecated embeddings. |
| `telemetry` | **Remove** | Local SQLite engagement counters. Removed with all tracking. `record()` is imported by kept modules — see §16. |
| `terminal` | **Remove** | ttyd + Claude Code in-browser shell. Proxy/OAuth routes unwired from `main.py` (§8); compose service + volumes dropped (§9). |
| `vault` | **Remove** | agent-vault sidecar client/router. Secrets consolidate on the built-in store. |

**13 modules removed** (`agent_chat`, `agents`, `analytics`, `feedback`, `harness`,
`infra_bus_adapter`, `langgraph_agent`, `proxmox`, `research`, `second_brain`, `telemetry`,
`terminal`, `vault`). Several are still imported by kept modules — those line-level fixes
are enumerated in **§16**; do them in the same commit as each delete or the build breaks.

### 3.2 Frontend views (`frontend/js/views/`)

| View | Disposition | Notes |
|---|---|---|
| `dashboard.js` | Keep | Overview + custom dashboards. |
| `workflows.js` | Keep | |
| `errors.js` | Keep | Executions / Errors. |
| `containers.js` | Keep | Docker. |
| `import.js` | Keep | |
| `backup.js` | Keep | Export / Backup. |
| `knowledge.js`, `knowledge-connectors.js`, `knowledge-instructions.js` | Keep | |
| `assistant.js` | Keep | AI chat. |
| `codelab.js` | **Keep — becomes the "Code Lab" nav item** | Pure n8n Code-node editor (Monaco + AI sidebar). The new home of the old "Agents" slot. |
| `secrets.js` | Keep (modify) | Drop Infisical + Agent Vault tabs; Local Store only (see §6). |
| `settings.js` | Keep (modify) | Houses the "Models" (assistant) + "MCP Servers" (mcp) tabs reached via nav shortcuts. **Remove the License tab entirely** per §5. |
| `settings-modules.js` | Keep | Community module manager UI. |
| `admin.js` | Keep (modify) | Remove telemetry panel, Infisical config, **and license activation UI**. |
| `music.js` | Keep | "Your Vibe". |
| `notes.js` | Keep | |
| `insights.js` | Keep | |
| `analytics.js` | **Remove** | external analytics dashboard. |
| `agents.js` | **Remove** | Claude Code agent roster. |
| `agent-builder.js` | **Remove** | Agent Lab dual-mode editor; n8n functionality already lives in `codelab.js`. |
| `langgraph.js`, `langgraph-graph.js` | **Remove** | |
| `research.js` | **Remove** | |
| `pve.js` | **Remove** | Proxmox. |
| `terminal.js` | **Remove** | |
| `second-brain.js` | **Remove** | |

---

## 4. The "Agents → Code Lab" revision

**Goal:** the current `Agents` nav parent (with its `Agent Lab` child that does dual
n8n-code + Pydantic-AI-agent editing) collapses into a single flat **Code Lab** entry
for writing n8n Code-node code, with the AI assistant sidebar. No Pydantic agents.

**Implementation:**

1. In `frontend/index.html`, replace the `nav-item-group[data-item-group="agents"]`
   block (lines ~73-85, the `Agents` parent + `Agent Lab` child) with a single flat
   `nav-btn data-view="codelab"` labelled **Code Lab** (terminal/code glyph). **Also
   delete these other nav buttons** (verified present): `data-view="pve"` (Proxmox,
   Daily Ops), `data-view="research"`, `data-view="langgraph"`, `data-view="terminal"`
   (all Build/Connect), and `id="feedback-sidebar-btn"` (Beta Feedback, Admin/System).
   And remove the `license-badge` div + "upgrade" button from the sidebar footer (§5).
2. In `frontend/js/app.js`:
   - Remove the `agentsView` / `agentBuilderView` imports + their `agents` /
     `agent-builder` keys from the `views` map. Keep `codelabView` / `codelab`.
   - **Also remove these now-dangling view imports + map keys** (verified present):
     `terminalView`, `analyticsView`, `secondBrainView`, `pveView`, `researchView`,
     `langgraphView`, plus the `feedbackModal` component import (lines 11, 686-687) and
     the `feedbackModal` usage in `settings.js` (lines 9, 2202, 2206).
   - Remove `initAgentsChildren()` and its call.
   - Delete the `GATED_VIEWS` map, `applyLicenseGating()`, `loadLicense()`,
     `window.__license`, the license fetch in `init()`, the license-badge/upgrade wiring,
     and the gate-check branch inside `initKnowledgeChildren()` (lines ~221-225) and the
     nav click handler — all outright (see §5).
3. Delete `frontend/js/views/agents.js`, `agent-builder.js`, `terminal.js`,
   `analytics.js`, `second-brain.js`, `pve.js`, `research.js`, `langgraph.js`,
   `langgraph-graph.js`, and `frontend/js/components/feedback-modal.js`.
4. Backend: delete `backend/modules/agents/` and `backend/modules/harness/` (the agent
   run harness). Confirm nothing in `assistant`/`codelab` paths imports them.
5. Drop the `pydantic-ai` dependency from `pyproject.toml`/Dockerfile if present.
6. `codelab.js` already ships pure-n8n templates (Blank / Transform / Filter / HTTP /
   Aggregate / Split / Webhook Response) + JS/TS/Python + "Send to n8n". No functional
   change needed beyond verifying its `/api/...` calls don't route through the removed
   `harness`/`agents` backends (it uses `assistant` for AI; verify).

**Acceptance:** nav shows a flat "Code Lab"; opening it loads the Monaco editor with the
n8n template dropdown and a working "Send to n8n"; no "AI Agent" mode toggle anywhere.

---

## 5. Licensing — fully removed

Decision: **strip the tier/feature-gating system entirely.** It's a fully open-source
(MIT) app; there is no commercial scaffolding. Every feature is always on; instance count
is unlimited.

**Backend:** Delete `backend/license.py`. The coupling is small and fully enumerated
(verified 2026-06-23) — only **5 kept modules** import it (the other importers,
`feedback`/`terminal`, are deleted whole). There are exactly **3** `require_feature()`
call sites, two of which are in kept code:

| File | Lines | Fix |
|---|---|---|
| `admin/router.py` | 25 (import `TIER_FEATURES, get_license, save_license_key`); 434-447 `get_license_status()` | Delete the import and the entire `/api/admin/license` endpoint. |
| `n8n_proxy/router.py` | 24 (import); 102-104 `can_add_instance` check | Delete import + the instance-limit guard; adding instances is unconditional. |
| `dashboard_mcp/server.py` | 396-397 `require_feature("dashboard_mcp")`; 464-465 `get_license().has_feature()` in `mount_on` | Delete both gates; MCP is always on (also see §16 item 1). |
| `notes/router.py` | 18 (import); 27 `require_feature("notes")` | Delete import + guard (also see §16 item 3). |
| `assistant/providers.py` | 1371-1372 `get_license()` | Inspect what it conditionally enables and make it unconditional, then delete the import. |

- `_signing_key()` derives from `SECRET_KEY`; nothing else depends on it once license.py
  is gone. Final check: `grep -rn "backend.license\|require_feature\|has_feature\|can_add_instance"`
  returns nothing in shipped code.

**Frontend (`app.js`):**
- Delete `GATED_VIEWS`, `applyLicenseGating`, `loadLicense`, `window.__license`,
  `window.__applyLicenseGating`, the license-fetch in `init()`, and the
  `SETTINGS_SHORTCUTS`/gate interplay in the nav click handler (keep the shortcut map,
  drop the `featureKey` branch).
- `index.html`: remove the `license-badge` div + "upgrade" button from the sidebar footer.
- `settings.js`: remove the License tab and its panel; remove any "Pro feature" copy.
- Remove the `403 → View plans` upgrade-nudge branch in the add-instance submit handler
  (`app.js`); a 403 now only means an auth/n8n error.

Net effect: no tiers, no keys, no nags, no `nav-locked` styling. ~Several hundred lines
and one module deleted.

**Acceptance:** fresh install exposes every feature with no key and no upgrade UI anywhere;
unlimited n8n instances can be added; `grep -rn "license\|require_feature\|Pro feature"`
returns nothing in shipped code.

---

## 6. Secrets — built-in encrypted store only

Current Secrets view has three tabs: **Local Store** (Fernet `secrets.json`), **Infisical**,
**Agent Vault**. Keep **Local Store only**.

**Frontend (`secrets.js`):**
- Remove the `infisical` and `vault` tab buttons + their tab panels and all
  `_vaultToken`/`_vaultId`/Infisical state and handlers.
- Collapse to a single-pane view (no tab strip) titled "Encrypted Secrets".

**Backend:**
- Delete `backend/modules/vault/`.
- In `admin/`, remove Infisical CRUD routes + `infisical_client`.
- In `backend/main.py` lifespan, remove both `infisical_client.hydrate_env()` calls
  (default path + `/ai`). Keep `migrate_inline_to_secrets()` and `config_overlay`.
- `backend/config.py` `_resolve_secret_ref` is unchanged: it still checks
  `os.environ[NAME]` then `data/secrets.json`. Operators set env via `.env`/compose;
  the encrypted store handles `$NAME` references. Document that env still wins.
- Keep compound typed secrets (`$NAME.field`) — they're part of the built-in store, not
  Infisical. (The former `compound_secrets` Pro gate is now unlocked.)

**Compose:** remove the `vault` service, the `agents` profile block, and the
`vault-data` volume. Remove `AGENT_VAULT_MASTER_PASSWORD` from `.env.example`.

**Acceptance:** Secrets view shows one encrypted store; add/edit/delete + `$NAME`
resolution works; no Infisical/agent-vault code paths remain; boot logs show no
Infisical hydrate attempt.

---

## 7. Telemetry — full removal

Decision: **remove all tracking.**

- `frontend/index.html`: delete the entire PostHog `<script>` snippet (lines ~9-16) and
  the hardcoded `phc_...` project key.
- Delete `backend/modules/telemetry/` and `backend/modules/analytics/` and
  `frontend/js/views/analytics.js`.
- Remove the `/api/admin/telemetry` endpoint + the `telemetry.record(...)` call sites.
  Verified locations (2026-06-23): `terminal/router.py` (deleted with the module),
  `dashboard_mcp/server.py:20` import + the `_instrumented_call_tool` wrapper (§16 item 1),
  and `notes/router.py:21` import + its `_record_event(...)` calls (§16 item 3). No others.
- Remove any `posthog`/analytics references in docs and `.env.example`.

**Acceptance:** `grep -ri posthog .` and `grep -ri telemetry backend/` return nothing in
shipped code; the app makes zero outbound calls on load except to configured n8n instances.

---

## 8. `backend/main.py` edits (the hard-wired surface)

The lifespan + module-mount code references several removed pieces. Required edits:

- Remove the `agent_chat.start_slack()` block (lines ~73-79).
- Remove both `infisical_client.hydrate_env(...)` calls (lines ~37-43).
- Remove the **Terminal proxy** mount (lines ~218-226) and the **Claude OAuth callback
  proxy** mount (lines ~228-235).
- Keep: `get_db()`, `migrate_inline_to_secrets`, `config_overlay`, `baseline.ensure_baseline`
  (assistant constitution), `dashboard_mcp` session-manager drive + `mount_on`, the
  Public API v1 sub-app mount, `AGD_REQUIRE_AUTH` warning.
- `register_modules(app)` is unchanged — it simply finds fewer directories.

Verify `baseline` (assistant) and `dashboard_mcp` have no transitive import of removed
modules.

---

## 9. Docker / compose changes

Current `docker-compose.yml` services: `dashboard`, `vault`, `terminal`, `digest`,
`reflect`, `youtube-transcribe`, `youtube-whisper`; volumes `dashboard-data`,
`terminal-workspace`, `terminal-claude`, `vault-data`, `whisper-models`.

**Target compose: `dashboard` only.**

- Remove services: `vault`, `terminal`, `digest`, `reflect`, `youtube-transcribe`,
  `youtube-whisper`. (`digest`/`reflect` back second_brain/blog jobs; the youtube-* pair
  backs research.)
- Remove the `agents` profile, the `whisper` profile, and all profile gating; the
  community compose is single-service, no profiles.
- Remove volumes: `terminal-workspace`, `terminal-claude`, `vault-data`, `whisper-models`.
  Keep `dashboard-data`.
- Remove **all** Agenius-specific bind mounts on the `dashboard` service (verified):
  `RESEARCH_OUTPUT_HOST_PATH` (line ~22), `BLOG_WRITER_SOURCE_HOST_PATH`
  (`../private-monorepo/research-vault/...`, line ~27), and `BLOG_WRITER_OUTPUT_HOST_PATH`
  (`../private-monorepo/products/...`, line ~28). None resolve for a public user.
- Delete the `terminal/` build context directory and any whisper service dir
  (`services/youtube-whisper/`).
- Strip these `dashboard` `environment:` keys (verified present): `BLOG_WRITER_SOURCE_DIR`,
  `BLOG_WRITER_OUTPUT_DIR`, `BLOG_WRITER_SANDBOX` (lines ~30-32); `AGD_EXTERNAL_URL`
  (line ~92, defaults to `app.ageniusdesk.com` — terminal Claude-OAuth only); plus any
  Infisical/Slack/LangSmith/whisper-URL keys.

**Dockerfile:** install extras `.[assistant]` only (drop `langgraph`). Remove any
`pydantic-ai`, whisper, or terminal/claude-code install steps. **Also remove the
`openssh-client` apt install** (line ~11) — it existed only for the infra-bus/Proxmox
SSH reach, both removed.

**`.env.example`:** rebuild from scratch to list only: n8n connection bootstrap,
`AGD_TLS_VERIFY`, `AGD_REQUIRE_AUTH`, AI provider keys (`ANTHROPIC_KEY`, `OPEN_AI_KEY`,
`OPEN_ROUTER_KEY`, Ollama base URL), `SECRET_KEY` note, and the optional notification
sink URLs. No Infisical, Slack-fleet, LangSmith, Proxmox, whisper, or vault vars.

---

## 10. Dependencies (`pyproject.toml`)

- Keep `[project.optional-dependencies].assistant` — but drop `pydantic-ai[anthropic,
  openai]==1.99.0` from it (verified: it's only in the dep list; no `assistant/` code
  imports `pydantic_ai`, it backed the removed Agent Lab agent mode).
- Remove `slack-bolt>=1.21.0` from core deps (line ~30) — it existed solely for
  `agent_chat`'s Slack Socket Mode, which is removed.
- Remove `[project.optional-dependencies].langgraph` (langgraph==1.2.4 et al.).
- **Keep `qdrant-client>=1.12.0`** in the assistant extras — the kept `knowledge` module's
  `backends.py` uses Qdrant as its RAG backend; public users point it at their own Qdrant.
- Remove any remaining whisper/faster-whisper, ttyd/terminal, Proxmox, and Voyage deps.
- Net runtime deps trend toward: FastAPI, uvicorn, httpx, aiosqlite, cryptography,
  pydantic-settings, aiodocker, qdrant-client, the chosen LLM SDKs, FastMCP/mcp client.
  Verify by building the image and importing the app.

---

## 11. Config / env surface (final)

Documented knobs in the community edition:

| Var | Purpose | Default |
|---|---|---|
| `AGD_REQUIRE_AUTH` | enforce in-app auth on naked-port bind | `false` |
| `AGD_TLS_VERIFY` | verify TLS on outbound n8n/MCP calls | `true` |
| `SECRET_KEY` / `data/.secret_key` | Fernet master key | auto-generated |
| `ANTHROPIC_KEY` / `OPEN_AI_KEY` / `OPEN_ROUTER_KEY` / Ollama base | AI providers | unset |
| `OPS_*`, `LANGSMITH_*`, `INFISICAL_*`, `SLACK_*`, `RESEARCH_*`, `AGD_EDITION`, license keys, whisper URLs | **removed** | n/a |

---

## 12. Documentation & repo files

- `README.md`: rewrite as a public product README — n8n control plane pitch, feature
  list (instances, executions/errors, Code Lab, AI assistant + MCP + knowledge,
  containers, import/export/backup, music, themes), `docker compose up` quickstart, and
  a screenshot. State **MIT, free and open-source** (not "source-available"). Remove all
  beta/sandbox/Agenius-infra content and any Sustainable Use License wording.
- `CLAUDE.md`: replace the private operational version with a short contributor-facing
  context file (tech stack + architecture + conventions only). No infra, no LXC IDs, no
  business index.
- Remove from the public tree: `docs/handoff/`, `docs/runbooks/beta-*`, `docs/BETA_PREREQS.md`,
  `scripts/provision-*-lxc.sh`, `scripts/deploy.sh` (private host), `.claude/agents/*`
  + `.claude/skills/*` (private dev tooling), `_worklogs/`, `docs/audit/`, any
  `docs/specs/` referencing the removed features, and `langgraph.json` (repo root, the
  LangGraph Studio entrypoint — verified present). **Keep** this fork spec + its review
  (`2026-06-22-public-n8n-edition-fork.md`, `2026-06-23-ce-fork-spec-review.md`) as the
  design record, optionally under `docs/specs/archive/`.
- Add: `LICENSE` (**MIT** text, `Copyright (c) 2026 the maintainer / Agenius AI
  Labs`), `CONTRIBUTING.md` (from `docs/contributing.md`, scrubbed), `docs/CONFIG.md`
  (the §11 table), `CHANGELOG.md` reset to a `0.1.0 — Community Edition` entry.
- Search-and-replace any in-repo "Sustainable Use License" / "source-available" strings
  (README, CLAUDE.md, file headers, `docs/contributing.md`) → MIT. The conventions note
  "all new source files fall under Sustainable Use License" becomes "MIT".
- `docs/DEPLOY.md`: replace the LXC-213 runbook with generic Docker self-host instructions.

---

## 13. Build order (implementation sequence)

1. Branch the private repo (`feat/ce-extract`) and do all deletions there first so diffs
   are reviewable, then squash into the new repo.
2. **Backend deletes:** remove the 13 modules in §3.1, applying the matching §16
   line-level fix for each module that a kept module imports (do delete + fix together).
   After each batch, `python -m py_compile` the tree and boot the app to confirm
   `register_modules` is happy.
3. **`main.py` edits** (§8). Boot; confirm no import errors and MCP + public API still mount.
4. **Frontend deletes + app.js/index.html edits** (§3.2, §4). Load the app; click every
   remaining nav item; confirm no console import errors.
5. **Licensing** (§5), **Secrets** (§6), **Telemetry** (§7).
6. **Compose + Dockerfile + pyproject + .env.example** (§9, §10, §11). `docker compose
   build && up`; smoke-test the running container.
7. **Docs** (§12).
8. Squash → new public repo (§2). Run a final secret scan (`grep -ri` for keys, IPs,
   `10.99.0.`, `phc_`, Infisical IDs) before the first push.

---

## 14. Acceptance criteria (whole fork)

- `docker compose up` on a clean machine with no Agenius infra brings up a working
  dashboard at `:3000`.
- Nav groups: **Daily Ops** (Overview, Workflows, Executions/Errors, Instances,
  Containers), **Build/Connect** (Code Lab, Knowledge, Models, MCP Servers, Secrets,
  AI Assistant), **Admin/System** (Insights, Admin, Import, Export/Backup, Settings),
  footer (Your Vibe, Theme, Instances). No Proxmox, Research, LangGraph, Terminal,
  Agents, Agent Lab, Beta Feedback, second-brain.
  (Note: **Instances**, **Models**, **MCP Servers** are settings-shortcut nav buttons —
  `SETTINGS_SHORTCUTS` in `app.js` deep-links them into Settings tabs; there is no
  standalone `instances.js`/`models.js` view and none needs to be built.)
- Add an n8n instance → workflows/executions/errors populate.
- Code Lab writes JS and "Send to n8n" creates a workflow.
- AI Assistant answers with a configured provider; MCP servers attach; knowledge RAG works.
- Containers tile lists/controls Docker; Import and Export/Backup round-trip a workflow.
- Music player plays.
- Secrets has one encrypted-store pane; `$NAME` resolves.
- Zero outbound calls except to configured n8n/MCP/LLM endpoints (no PostHog).
- No license/tier/upgrade UI anywhere; unlimited instances; `LICENSE` is MIT.
- `grep -ri` finds no secrets, internal IPs, Infisical identities, `phc_` keys, or any
  "Sustainable Use License" / `require_feature` references.

---

## 15. Open risks / verify-during-build

The cross-import risks flagged here were **audited 2026-06-23** and the concrete fixes
moved into §16. Remaining judgement calls to confirm during the build:

- **`baseline.ensure_baseline()`** (assistant constitution) — confirm it doesn't pull
  removed second_brain/memory paths.
- **`config_overlay`** — Infisical-free, but it has dead `vault` entries (§16 item 4).
- **Public API v1** surface — audit its routes don't expose removed modules' endpoints
  (the HA summary already does, §16 item 5).
- **Community module loader** kept: document the trust model in the README (it executes
  third-party Python from `/data/modules`) so self-hosters understand the risk.

---

## 16. Verified cross-import cleanup (line-level)

Audited against the live tree on 2026-06-23. These are kept modules importing removed
ones — **the build breaks on boot if any is missed.** Do each in the same commit as the
corresponding delete.

**1. `dashboard_mcp/server.py`** — four removed-module imports:
- `:20` `from backend.modules.telemetry import record as _record_event` → delete; also
  delete the `_instrumented_call_tool` telemetry wrapper (lines ~434-448).
- `:314` `from backend.modules.second_brain.router import search` → **remove the entire
  `search_context` MCP tool** (lines ~306-315). Without `second_brain` it's just a thin
  wrapper over `search_notes`/`list_errors`/`list_messages`, which callers invoke directly.
- `:396-397` `require_feature("dashboard_mcp")` and `:464-465` `get_license().has_feature(...)`
  in `mount_on` → delete both gates (MCP is always on); drop `_gate_dashboard_mcp()`.

**2. `assistant/bindings/` subpackage** — `grant.py:64,121` import `backend.modules.vault.*`.
The whole `bindings/` package (schema/resolver/io/merge/grant) served the removed agent
resource-binding system. **Delete `backend/modules/assistant/bindings/` entirely.**
Verified: nothing in `assistant/` outside `bindings/` imports it; core chat/RAG/MCP is
independent.

**3. `notes/router.py`** — `:18` `require_feature` + `:21` telemetry import; `:27`
`require_feature("notes")`. Delete both imports, the guard, and the `_record_event(...)`
calls. Notes are always on.

**4. `config_overlay.py`** — `:17-18` `("vault","admin_url")` / `("vault","proxy_url")`
entries in `OVERLAY_MAP` (and the vault mention in the line ~46 comment). Remove them.
Non-fatal but dead.

**5. `public_api/summary.py`** — `_agent_run_counts()` (lines ~16-72) scans
`data/agent-runs/`; `build_ha_summary()` surfaces `agent_run_count_today`,
`agent_run_failed_24h`, `in_flight_agent_runs` (lines ~125, 133-135). With agents/harness
gone these are always zero. Remove the function and the three fields; keep version /
instance / error counts.

**6. `n8n_proxy/router.py`** — `:24` import + `:102-104` `can_add_instance` guard (covered
in §5; repeated here for the single checklist).

**7. `assistant/providers.py`** — `:1371-1372` `get_license()` gate (covered in §5).

**8. `admin/router.py`** — `:25` license import + `:434-447` license-status endpoint
(covered in §5).

---

## Appendix A — `.env.example` (concrete template)

```dotenv
# ── AgeniusDesk CE configuration ──────────────────────────────────────────────
# Copy to .env and edit. All values are optional unless noted.

# Encrypted-secrets master key. Leave unset to auto-generate at data/.secret_key
# (back it up — losing it makes stored secrets unrecoverable).
# SECRET_KEY=

# Require in-app auth on a naked-port bind. Leave false if you front the app with
# an auth proxy (e.g. Cloudflare Access, Authelia). Set true for a bare public bind.
AGD_REQUIRE_AUTH=false

# Verify TLS on outbound calls to n8n / MCP servers. Set false only for self-signed
# n8n on a trusted LAN.
AGD_TLS_VERIFY=true

# ── AI providers (set the one(s) you use) ─────────────────────────────────────
# ANTHROPIC_KEY=
# OPEN_AI_KEY=
# OPEN_ROUTER_KEY=
# OLLAMA_BASE_URL=http://host.docker.internal:11434

# ── Optional: knowledge RAG backend ───────────────────────────────────────────
# QDRANT_URL=http://your-qdrant:6333
# QDRANT_API_KEY=

# ── Optional: notification sinks (operator-supplied; no defaults) ─────────────
# SLACK_WEBHOOK_URL=
# DISCORD_WEBHOOK_URL=
```
