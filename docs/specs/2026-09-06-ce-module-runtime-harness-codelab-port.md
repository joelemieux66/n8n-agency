# Spec: Port the CE module runtime, the Harness, and Code Lab into AGD Enterprise

Status: APPROVED 2026-09-06 (The maintainer: rename harness to execution_contracts, use the roles shim). Phases 0 through 6 landed 2026-09-06; see CHANGELOG. Not taken: `tools_mcp` (MCP tools bound to fleet agents), the per-job API key ref in Settings (jobs use the provider convention key).
Date: 2026-09-06
Owner: The maintainer
Scope: `M:\Code\agdenterprise-v2` (this repo, v0.1.0 on the 2026-08-21 re-fork of upstream AgeniusDesk). Source of the port: AgeniusDesk CE 0.6.0 (`M:\Code\ageniusdesk-ce`, the stack on localhost:3066) and `ageniusdesk-community-modules` (the `proxmox` and `youtube-research` modules).
Companion CE specs (read these before building; they are the design and this document is the delta): `2026-06-26-community-module-security-and-youtube-research.md`, `2026-06-27-out-of-process-backend-isolation.md`, `2026-06-28-http-request-bridge.md`, `2026-09-05-host-http-bridge-build.md`, `2026-09-05-proxmox-community-module-v3-host-support.md`, `docs/architecture/modules.md`, `docs/guide/code-lab.md`.

> Written to be attacked. Section 3 states what v2 has and does not have without softening, and Section 9 lists what this port does not fix. The point of the exercise is a structure a team can extend without forking the host, so the honest test of every section is "could a second developer add a module from the docs alone?"

## 1. Goal

Three things, in one architecture:

1. **The module system is the product's extension structure.** Every optional capability is a module with a manifest, a declared capability surface, a scan-and-consent install, and an isolation mode the operator picks. First-party optional features ship as modules in the repo, not as built-ins, so a team customizes by adding, removing, or replacing a folder.
2. **YouTube research and Proxmox become modules.** Both are built-ins in v2 today (`backend/modules/research`, `backend/modules/proxmox`). They move to the module contract, credentialless under isolation, with private storage.
3. **The Harness and Code Lab reach CE parity.** The notes vault becomes the Harness (the workspace every agent reads and writes, with the AGENTS.md constitution and a seeded n8n skill library), and Code Lab gains CE's three modes, Prompt Builder, and "Register to Agent Fleet" against this repo's LangGraph fleet.

Design principle, inherited from the CE isolation spec and load-bearing here:

> **The bridge is the contract. The sandbox underneath it is swappable.** A module is written once against `_host.py`; in-process, subprocess, and container modes run the same code.

## 2. Vocabulary (two collisions to settle first)

- **Harness.** In CE, the Harness is the agents' workspace: the notes vault plus the constitution (`AGENTS.md`), the skill library (`skills/`), and the `workspace_*` tools every agent gets. In v2, `backend/modules/harness/` means per-run execution contracts, artifact bundles, and the evaluator gate. These are different things with one name. **Decision proposed:** the workspace takes the name. `backend/modules/harness` is renamed to `backend/modules/execution_contracts` in phase 0 (imports in `agents/builder.py`, `agents/pydantic_runner.py`, `agents/router.py`, `assistant/bindings/resolver.py`, `assistant/providers.py`, four test modules). Nothing user-facing changes; the old package name never appeared in the UI.
- **Module tiers.** CE has two: built-in (in `backend/modules/`, always loaded) and community (downloaded into `data/modules/`). This spec adds a third, **bundled**: first-party optional modules that live in the repo at `modules/<id>/` in the community-module layout, are installable from the local path through the same inspect/consent flow, and are what a team edits. Built-ins are the host (proxying, errors, admin, assistant, the fleet). Bundled is where research, Proxmox, and future integrations go.

## 3. Current state (the delta, measured)

Compared file by file against CE 0.6.0 on 2026-09-06.

| Area | CE 0.6.0 | v2 today | Gap |
|---|---|---|---|
| `backend/module_registry.py` | 431 lines: capabilities (network, filesystem read/write, subprocess, docker, env, host.assistant, host.broadcast, host.http endpoints), route policy, contributes, signature, strict id validation | 183 lines: id, name, version, secrets, frontend nav only | Whole capability model missing |
| `backend/modules/modules/` | scanner (627 lines, AST capability scan), installer (517, two-phase inspect/consent/install, endpoint grants), router (288: discover, inspect, install, isolation get/set, endpoints, fleet-health), static router | installer 244, router 102 (list, nav, detail, install, uninstall), no scanner | Scan, consent, isolation toggle, endpoint panel missing |
| `backend/modules/_runtime/` | supervisor, proxy, bridge, http_bridge, endpoints, identity, containers, contrib (about 2,400 lines) | absent | No isolation, no host bridge, no identity middleware |
| `agd_module_worker/` | worker bootstrap outside `backend` (sandbox, host-import blocker) | absent | |
| `backend/modules/__init__.py` | 344 lines, isolation-aware registration, deferred worker spawn, endpoint seeding | 172 lines, in-process only | |
| `frontend/js/community-modules.js` | 348 lines: sandboxed iframe, postMessage bridge (fetch, notify, navigate, openInHarness), theme push | older host-context object, no iframe | Frontend boundary missing |
| `frontend/js/views/settings-modules.js` | 761 lines: consent modal, scan findings, isolation toggle, endpoints panel | present, older | |
| Research | community module `youtube-research` 0.2.0 (captions transcription, notes-bridge filing, `host.assistant`) | built-in `research/` (whisper GPU sidecar + captions fallback, deep-dive panel, folder picker, `research_jobs` host table, bind-mounted output dir) | v2 has more features; CE has the contract |
| Proxmox | community module `proxmox` 0.2.0 (`host.http` endpoint grant, route policy, gated power and provisioning, fleet-health contribution) | built-in `proxmox/` (token in `config.json`, own httpx connection, nodes/lxc/vms/storage/action) plus `pve.js` (460 lines) | CE module strictly better; v2 has nothing the module lacks except the bespoke view |
| Notes / Harness | notes vault at `data/workspace/` framed as the Harness: `workspace_tools.py` (assistant tools), `AGENTS.md` constitution seeded by `assistant/baseline`, skills seeded from `backend/skills_seed/` (16 n8n skills, MIT), `openInHarness` bridge method, onboarding tour | notes vault at `data/notes/`, `assistant/baseline` present (constitution seed exists), no workspace tools, no skills seed, no bridge method | Tools, skills, framing missing |
| Code Lab | 1,597 lines: Code Node / Workflow Builder / Agent Builder modes, Prompt Builder, n8n-aware autocomplete, `surface: "codelab"` chat, tool approvals, Register to Agent Fleet | 826 lines: Code Node only with provider and fallback picker; plus a separate `agent-builder.js` (1,414 lines, "Agent Lab", Pydantic AI subprocess run) | Two views doing half each |
| Auth roles | `auth` module: accounts, sessions, TOTP, CSRF, viewer/operator/admin | `auth_gate.py`: `AGD_REQUIRE_AUTH`, edge identity header, admin bearer token; no roles | Identity middleware needs a role source |
| Storage | SQLite | Postgres (asyncpg + aiosqlite-shaped shim) | Module-private storage is per-module SQLite in both; host tables differ |

Two more facts that shape the plan:

- v2's `main` is a re-fork of upstream AgeniusDesk (Pro), not of CE. CE is ahead of upstream on the module system. This port therefore vendors from CE directly and records lineage per file (Section 8) so later CE releases can be diffed in.
- CE is MIT; this repo is Sustainable Use License. Vendoring MIT code into an SUL repo is permitted with attribution. Add `NOTICES-ageniusdesk-ce.txt` at the repo root listing the vendored paths and the CE MIT text. The skills seed already carries its own notices files.

## 4. Design

### 4.1 Module system (vendor CE, then adapt)

Port these CE paths with as little change as possible, in this order, because each later piece imports the earlier one:

1. `backend/module_registry.py` (replace). Brings `Capabilities`, `HostBridgeCapability`, `HttpEndpointDecl`, `RoutePolicyDecl`, `ContributesDecl`, strict `MODULE_ID_RE`.
2. `backend/modules/modules/scanner.py` (new), `installer.py` (replace), `router.py` (replace), `static_router.py` (replace). Two-phase inspect and install, consent record, discover from a GitHub repo, isolation get/set, endpoint grants, uninstall that stops the worker and revokes its token.
3. `agd_module_worker/` (new, repo root), `backend/modules/_runtime/` (new): supervisor, proxy, bridge, http_bridge, endpoints, identity, containers, contrib.
4. `backend/modules/__init__.py` (replace): isolation mode resolution (`AGD_MODULE_ISOLATION` env, then `module_isolation` in config, default `in_process`), deferred `start_isolated_workers()` after `start_bridge()` in the lifespan, endpoint seeding, orphan sweep.
5. `backend/main.py` lifespan additions: `start_bridge()`, `start_isolated_workers()`, identity middleware registration, `ensure_skills()`.
6. Frontend: `community-modules.js` (replace), `settings-modules.js` (replace), theme push hook in `app.js`, nav group for community and bundled modules.

**Adaptations v2 needs (the real work in this phase):**

- **Roles.** `identity.py` authorizes by role class (reads at viewer, writes at operator, manifest `routes` can raise the floor). v2 has no role model. Add `backend/roles.py` with one function, `resolve_role(request) -> "viewer" | "operator" | "admin" | ""`: admin bearer token gives `admin`; an edge identity (Cloudflare Access email) gives `operator`, or `admin` when listed in `AGD_EDGE_ADMINS`; with `AGD_REQUIRE_AUTH=false` every request is `operator` (the current effective posture, now explicit). `require_role(name)` wraps it as a FastAPI dependency so the vendored routers work unchanged. Porting CE's full `auth` module (accounts, sessions, TOTP) is a separate decision and not a prerequisite.
- **Bridge namespaces.** `notes.*` maps onto v2's `notes.storage` and `notes.index` (v2 vault is `data/notes/`, CE's is `data/workspace/`; Section 4.5 moves v2 to `data/workspace/` with a one-time rename on boot). `assistant.complete` maps onto v2's `assistant/providers.py` through a tool-free executor; verify v2 has no equivalent of CE's `completion.py` and vendor it.
- **Postgres.** Nothing in `_runtime` touches the host DB except the install audit row (CE writes it through the host DB helper). Point that at v2's `get_db()`; the shim accepts the same call shape.
- **Windows.** The supervisor uses loopback TCP on Windows and UDS on POSIX; the container tier needs the Docker socket and Docker 25+. Both already documented in CE; the local playground on 3100 runs Docker Desktop, so the container tier is testable here.

### 4.2 The bundled tier: `modules/` in the repo

New top-level directory `modules/`, laid out exactly like the community repo:

```
modules/
  README.md               the module contract (vendored from community CONTRIBUTING.md, adapted)
  AI-SETUP-PROMPT.md      paste-into-an-assistant version of the contract
  _template/              scaffold: manifest.json, __init__.py, _host.py, static/, tests/
  proxmox/
  youtube-research/
```

- The installer gains a `source: "local"` form: `POST /api/modules/inspect {"path": "modules/proxmox"}` scans the subtree in place, and `POST /api/modules/install` copies it into `data/modules/<id>/` exactly like a downloaded module. Same consent, same scan, same isolation. The repo copy is the source; the data copy is the installed revision. `settings-modules.js` lists bundled modules in their own group with an Install button before they are installed.
- Optional convenience for fresh installs: `AGD_BUNDLED_AUTO_INSTALL=proxmox,youtube-research` installs listed bundled modules on first boot with the scan report written to the audit log instead of a consent modal. Off by default; the sandbox and playground turn it on.
- Ruff and pytest cover `modules/**` (community repo has `pytest.ini` with co-located `tests/`; mirror it in `pyproject.toml` testpaths). CI runs both trees.
- Nothing in `backend/` imports from `modules/`. The scanner enforces the reverse (no `backend.*` in a module) as HIGH.

This is the answer to "the team can customize": a module is a folder with a manifest, a router, a `_host.py`, and a static view. Adding an integration means copying `_template/`.

### 4.3 Proxmox as a module

Adopt the community `proxmox` module as `modules/proxmox/` (vendored, lineage recorded). It already does what v2's built-in does and more, without holding the token:

- `capabilities.host.http.endpoints[proxmox]` with `PROXMOX_TOKEN` as the secret ref, `verify_tls` per endpoint, methods granted at install (reads only by default; the operator enables POST/DELETE for power and provisioning).
- Route policy in the manifest: reads at viewer, settings, power, provision at operator.
- `contributes.fleet_health` feeds the fleet-health pane. v2 has no fleet-health view; map the contribution onto the Dashboard's instance grid as an "Infrastructure" tile group (Section 4.7), or defer and leave the contribution declared but unread. Recommend defer.

Retire `backend/modules/proxmox/` and `frontend/js/views/pve.js` to `Archive/<date>-builtin-proxmox/` once the module passes the acceptance in Section 7 in all three isolation modes. The `infra_bus_adapter` real effects reach Proxmox over SSH independently and are out of scope.

Config migration: the built-in stores host, node list, and the encrypted token in `config.json` under its own keys. A one-time installer hook reads them, seeds the endpoint base URL as PENDING (the operator confirms it in the endpoints panel, which is the consent moment), and copies the token into the secrets store as `PROXMOX_TOKEN` if absent. Old keys are left in place until the built-in is archived.

### 4.4 YouTube research as a module

Base: the community `youtube-research` module (bridge-native, dual-mode `_host.py`, private `jobs.db`, iframe view). Merge in what v2's built-in has that the community module lacks:

| v2 feature | How it lands in the module |
|---|---|
| Whisper GPU sidecar (`youtube-whisper:8096`) with captions fallback (`youtube-transcribe:8095`) | Two `host.http` endpoints, ids `whisper` and `captions`, no auth, base URLs defaulting to the compose service names. Works in the container tier because the host dials them, not the worker. `engines.py` calls `_host.http_request("whisper", ...)` |
| Deep-dive panel (`deepdive.py`, `POST /jobs/{id}/deepdive`) | Port as is; uses `assistant.complete` like the single-pass breakdown |
| Destination folder picker (`GET/POST /folders`, `_safe_segment`, `_resolve_within`) | Port; folder ops go through `notes.list_folders` and `notes.make_folder` on the bridge, path math stays in the module |
| Output under a host bind mount (`RESEARCH_OUTPUT_HOST_PATH`) | Replaced by `filesystem.write_paths: ["research"]` in the vault. The maintainer's research-vault target becomes a vault subtree symlink or a Syncthing folder pointed at `data/workspace/research/`; the bind mount leaves `docker-compose.yml` |
| `research_jobs` host table and `research:job` WebSocket events | Private `jobs.db`; the iframe polls `/api/youtube-research/jobs` (CE decision, `broadcast` deferred). A one-time importer copies host rows into `jobs.db` on first isolated boot; the host table is dropped in a later migration |

Frontend: the module's `static/research.html` plus `module.js` replaces `views/research.js`. Compose keeps the `whisper` and `transcribe` profiles as they are; they are host-side services the module reaches through granted endpoints.

Retire `backend/modules/research/`, `views/research.js`, and the `research_jobs` table (migration 006 drops it after the importer has run once; rollback recreates it empty) to the Archive on acceptance.

### 4.5 The Harness

Adopt CE's framing on top of v2's notes module:

- **Vault path:** move from `data/notes/` to `data/workspace/` with a one-time rename on boot when the old dir exists and the new one does not. The conventions CE bakes into `_LAYOUT_HINT` apply: `user/`, `agent/`, `docs/`, `workflows/`, `research/`, `shared/`, `sessions/`, `skills/`, and `AGENTS.md` at the root.
- **Constitution:** v2 already has `assistant/baseline` (loader, merge, schema, seed). Keep it; verify `ensure_baseline()` runs in the lifespan and writes `AGENTS.md` at the workspace root, and that the Harness view has the Instructions panel that edits it.
- **Skills:** vendor `backend/skills_seed/` (16 n8n skills, MIT, with its notices files) and `notes/skills_seed.py`. Seeds `skills/` on first run only; `AGD_SEED_SKILLS=false` opts out.
- **Workspace tools:** vendor `assistant/workspace_tools.py` and wire it into `assistant/tools.py` so chat and Code Lab can read and write the workspace. Add the same six tools to the LangGraph fleet's `tools_local.py` as async wrappers, so error-triage can save a triage note and the auditor can file a report. Guard writes behind a `workspace_write` capability per agent (a new `AgentDef` flag, default off) so a read-only agent stays read-only.
- **Bridge:** `openInHarness(path)` in the frontend bridge, `__harnessOpenPath` in the Harness view, and `notes.*` on the host bridge for modules.
- **UI:** the sidebar entry reads "Harness"; the view title is "Workspace". Port CE's onboarding tour steps for the Harness and Code Lab if v2 keeps the onboarding module (it currently does not; skip otherwise).

### 4.6 Code Lab

Replace v2's `codelab.js` with CE's, then adapt:

- **Modes:** Code Node, Workflow Builder, Agent Builder. Agent Builder shows when the `langgraph` extra is installed or `AGD_AGENTS_ENABLED=true` (same gate CE uses).
- **Register to Agent Fleet:** CE writes `vault/agents/<id>/{agent.json, graph.py}` and its registry re-discovers vault agents on every read (`agent_fleet/vault_agents.py`). Port `vault_agents.py` into `langgraph_agent/` so operator-authored graphs appear in this repo's catalog beside the six curated agents. The discovered graph must be a pure factory (the langgraph-agent skill's rules); the registration endpoint compiles it, refuses a syntax error, and the runner builds it like any `AgentDef`. Vault agents carry a `source: "workspace"` badge in the catalog.
- **Agent Lab consolidation:** `agent-builder.js` (Pydantic AI subprocess run over SSE, "Agent Lab") overlaps Agent Builder. Fold its one distinct feature, running the agent under the Vault-brokered subprocess runner, into Agent Builder as a "Run" action for Pydantic AI framework agents; LangGraph agents run through the fleet after registration. Archive `agent-builder.js` and its `agents` nav entry once that lands.
- **Chat surface:** `POST /api/assistant/chat` with `surface: "codelab"` and per-surface instructions. v2's assistant router lacks the surface parameter; add it and the per-surface instruction block in the Models settings (CE's `assistant/config` shape).
- **Tool approvals:** CE's `components/tool-approval.js` and `/tools/confirm|reject` routes. Port if v2's assistant has no approval path for mutating tools; the security posture is the same one the fleet's HITL agents already follow.

### 4.7 Frontend host

- `community-modules.js`: sandboxed iframe per module view, postMessage whitelist (`fetch`, `notify`, `navigate`, `openInHarness`), theme variables pushed on `ready`, height sync. Bundled modules render the same way as community ones; only the install source differs.
- Nav: one "Modules" sidebar group populated from `GET /api/modules/nav`, built-ins stay hardcoded in `index.html`.
- Contributions: `contributes.fleet_health` rows go to a new Dashboard tile group when at least one loaded module declares it. Optional in v1 of this port.

## 5. Data, schema, config

| Item | Change |
|---|---|
| `data/modules/<id>/` | installed module copies (bundled and community) with `_data/` private storage |
| `data/module-endpoints.json` | effective endpoint revisions and pins (CE `endpoints.py`) |
| `data/run/workers.json`, per-worker sockets | supervisor state |
| `data/workspace/` | the Harness vault (renamed from `data/notes/`) |
| `config.json` | `module_isolation`, install consent records, endpoint grants |
| `research_jobs` table | dropped by migration 006 after the private-db importer runs; rollback recreates it |
| `docker-compose.yml` | remove the research output bind mount; add `agd-mod-internal` and `agd-mod-egress` networks and the `AGD_MODULE_IMAGE` self-reference for the container tier |
| Env | `AGD_MODULE_ISOLATION`, `AGD_MODULE_IMAGE`, `AGD_SEED_SKILLS`, `AGD_EDGE_ADMINS`, `AGD_BUNDLED_AUTO_INSTALL`, `AGD_AGENTS_ENABLED` |
| Repo | `modules/`, `agd_module_worker/`, `backend/skills_seed/`, `NOTICES-ageniusdesk-ce.txt`, `PORT-MANIFEST.md` (Section 8) |

## 6. Phases and estimates

| Phase | Content | Size |
|---|---|---|
| 0 | Rename `harness` package to `execution_contracts`; add `backend/roles.py` and `require_role`; move the vault to `data/workspace/`; NOTICES file | half a day |
| 1 | Registry, scanner, installer, router, settings-modules UI, community-modules iframe bridge; vendored CE tests (`test_module_security`, `test_docker_capability_scanner`, `test_cross_module_review`) | 2 days |
| 2 | `_runtime` and `agd_module_worker`: supervisor, proxy, host bridge (`notes.*`, `assistant.complete`), `http.request`, endpoints, identity middleware, container tier, contrib; vendored tests (`test_module_runtime`, `test_module_worker`, `test_host_bridge`, `test_http_bridge`, `test_worker_identity`, `test_fleet_contrib`) | 3 days |
| 3 | `modules/` bundled tier: local install source, `_template/`, README and AI setup prompt; Proxmox module adopted and the built-in archived | 1 day |
| 4 | YouTube research module: merge whisper endpoints, deep-dive, folder picker into the community base; jobs importer; migration 006; built-in archived | 2 days |
| 5 | Harness: skills seed, workspace tools for the assistant and the fleet, `openInHarness`, Instructions panel check, UI naming | 1.5 days |
| 6 | Code Lab parity: three modes, Prompt Builder, surface-aware chat, tool approvals, vault agents in the fleet catalog, Agent Lab folded in and archived | 2 days |

Phases 3 through 6 are independent of each other once 0 through 2 land. Total about twelve working days; the CE code is proven on 3066, so the risk is in the adaptations (roles, Postgres audit row, vault path, fleet vault agents), not the vendored parts.

## 7. Acceptance

- Proxmox and YouTube research each pass their module test suites and one end-to-end check (cluster read plus one gated power action; one video to a filed breakdown) in `in_process`, `subprocess`, and `container` modes on the 3100 playground.
- A fresh clone with `AGD_BUNDLED_AUTO_INSTALL` unset shows both bundled modules as installable in Settings; installing one shows the scan report and consent modal; uninstalling stops its worker.
- The scanner flags a bundled module that imports `backend.*` as HIGH and a literal secret in a manifest as CRITICAL (fixture tests).
- A second developer scaffolds a module from `modules/_template/` following `modules/README.md` and it loads with a nav entry, without touching `backend/`.
- Code Lab registers a LangGraph agent from Agent Builder and the fleet catalog lists it with a workspace badge; a syntax error is refused.
- Error-triage saves a note into `agent/triage/` only when its `workspace_write` flag is on.
- Full suite green, Ruff clean, both test trees.

## 8. Lineage and future syncs

Every vendored file gets a line in `PORT-MANIFEST.md`: source repo, path, commit SHA, and whether it was copied verbatim or adapted (with the reason). When CE releases, `git diff <recorded sha>..<new> -- <path>` per line shows what to pull. This is the cheap alternative to making CE an upstream remote of a repo that was re-forked from somewhere else.

## 9. Known limits and open questions

- **Roles are a shim.** Without accounts, "operator" is everyone behind the edge and "admin" is the bearer token or a listed email. Porting CE's `auth` module is the real fix and a separate spec.
- **The subprocess tier is a guardrail, not containment**, exactly as CE says (Section 3 of the isolation spec). The honest-claim wording ships in Settings verbatim.
- **Per-host egress enforcement** for `network.hosts` is declared and scanned, not enforced, in both tiers. CE defers it too.
- **Broadcast** stays deferred; module views poll.
- **Open, the maintainer's call:** rename `harness` to `execution_contracts` (recommended) or keep the collision and label the workspace "Workspace" everywhere; whether the Proxmox fleet-health contribution gets a Dashboard tile group in this port or later; whether `second_brain` (Agenius-specific) and `infra_bus_adapter` become bundled modules in a follow-on, which is the natural next use of the tier; whether the research output keeps a host bind mount option for the research-vault workflow or moves fully into the workspace.
