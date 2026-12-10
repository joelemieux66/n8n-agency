# AgeniusDesk × Second Brain — integration plan

**Status:** anchored 2026-04-18. Beta freeze in ~18 days (soft launch 2026-05-06, GA 2026-05-27).
**Owner:** the maintainer.
**Supersedes:** ad-hoc decisions across `terminal`, `backend/modules/notes`, `backend/modules/dashboard_mcp`.

## TL;DR

Ship what's already built (notes vault, terminal, dashboard MCP) **as-is** for beta. After beta, extract two things the product actually sells on: a **memory protocol** (ADMP) so alternate backends plug in, and an **agents runtime** extracted from `legacy-agents` that runs as an optional sidecar container. The maintainer's personal install stays the reference deployment (Qdrant + git-sync + LEGACY-entity memory); customers get the generic defaults.

**Product pitch:** *n8n automation with memory. Your workflows, runbooks, and client context live in a vault. An embedded terminal + Claude Code reads and writes that vault, triggers your workflows, and manages your n8n stack. A scheduled agent runtime runs headless jobs against the same memory. Your knowledge compounds. Your competitors' AI starts cold every session.*

---

## Anchor decisions (from 2026-04-18 planning session)

| # | Question | Decision |
|---|---|---|
| 1 | Product or tool-for-the maintainer? | **Product.** the maintainer's personal version is a customized deployment of the same codebase. |
| 2 | Customers get terminal + notes + MCP? | **Yes.** Gated by tier — see §6. |
| 3 | Where does agent memory live? | **Per-install vault at `data/notes/`.** the maintainer's install happens to bind-mount `LEGACY-Docs/LEGACY-AI/memory/`. No product feature depends on that. |
| 4 | legacy-agents: package or personal? | **Runtime packages; agents don't.** Ship `agents-runtime` as an optional sidecar container with zero pre-loaded agents. Customers add their own via YAML. |
| 5 | Beta tester mental model? | **"n8n automation that stays smart about your business, powered by a second brain you own."** Lead onboarding with the combination, not either half alone. |

Framing C (protocol-first), phased:
- **Phase 1 (now → beta, 2026-05-27)**: Framing B mechanics — one implementation, clean module boundaries, no adapter layer yet.
- **Phase 2 (v1, ~2026-07)**: Extract ADMP. Document the protocol. SQLite + FS remain the default impl.
- **Phase 3 (v2+, ~2026-09+)**: Pluggable adapters — Qdrant, git-sync, cloud-hosted. The maintainer's install swaps to Qdrant + git-sync.

---

## 1. Scope freeze for beta (2026-05-06 soft launch → 2026-05-27 GA)

### In scope
- Everything already shipped on `main` as of commit `a58fab2` (terminal + tmux + notes + dashboard MCP + beta login surface).
- One pre-beta polish pass on the Notes view (keyboard shortcuts, Obsidian-style `[[` autocomplete, mobile sync docs).
- A **one-pager onboarding doc** at `docs/BETA_PREREQS.md` that frames the product as "n8n automation with memory". Required — the pitch is the product story, customers won't discover it from the UI alone.
- License gates (see §6) — Pro and Business wiring even if payment isn't live yet.

### Explicitly out of scope (defer to v1 or later)
- ADMP (protocol extraction). Mechanics are already in place; no need to formalize now.
- agents-runtime as a sellable sidecar. The maintainer's legacy-agents on the dev machine stays personal until Phase 3.
- Qdrant adapter, git-sync, cloud adapter.
- Multi-entity UI. Single `shared/` folder is the default; advanced users can create sibling folders manually.
- Mutation tools on the dashboard MCP (no `trigger_workflow`, `restart_instance`, etc. Read-only for beta).
- Graph view, PARA method scaffolding, custom frontmatter editors.

### Hard NO for beta
- Any protocol refactor of `backend/modules/notes/`. Lock the module surface and revisit post-GA.
- Any change to how terminal sessions are persisted (tmux + iframe is the shipping design).
- Any dependency on the dev machine-only infra (Qdrant at LXC 201, NetBird-mesh-only MCPs, etc.) in the customer-facing code path.

---

## 2. Memory module API surface (Phase 1, now)

The current `backend/modules/notes/` is the reference implementation. Lock it behind a clean Python interface so Phase 2 extraction is a rename + interface pull, not a rewrite.

### Current shape (ship as-is)
```
backend/modules/notes/
├── parser.py       # pure markdown → Note(title, body, tags, links, frontmatter)
├── storage.py      # vault I/O: resolve, list_tree, read, write, append, archive
├── index.py        # SQLite FTS5: upsert, remove, search, backlinks, list_tags
├── router.py       # FastAPI HTTP routes (/api/notes/*)
└── __init__.py     # exports router
```

### The API surface Phase 2 must honor
Documented but not yet formalized as a Protocol type:
```python
# search(query: str, tag: str | None, limit: int) -> list[{path, title, snippet, tags}]
# read(path: str) -> str                      (raw markdown)
# write(path: str, content: str) -> {path, title, tags, links, mtime, size}
# append(path: str, content: str) -> same
# archive(path: str) -> {path, archived_to}
# list_tree() -> {name, type, children: [...]}
# list_tags() -> [{tag, count}]
# backlinks(path: str) -> [{path, title}]
# reindex() -> {indexed: int}
```

### Rules for Phase 1
1. No code outside `backend/modules/notes/` directly reads or writes files under `data/notes/`. All access through the module.
2. `parser.py` stays pure. No I/O, no SQLite, no FastAPI imports. Unit tests only.
3. `index.py` depends on `parser.py` and `aiosqlite` only. No HTTP, no filesystem assumptions beyond the injected `INDEX_DB` path.
4. `storage.py` owns the filesystem layout. `VAULT_DIR` is a module-level variable — do NOT hardcode in other modules. Tests patch it.
5. Dashboard MCP tools call `storage.*` and `index.*` — never the HTTP router. Keeps the tools sync-with-process instead of issuing HTTP calls to self.

### What lands in Phase 2 ADMP extraction
- Pull the 9 operations above into a `MemoryBackend` Protocol class.
- SQLite+FS impl becomes `backends/sqlite_fs.py`.
- Qdrant+git impl becomes `backends/qdrant_git.py`.
- `storage.ensure_vault()` becomes `backend.ensure_ready()`.
- Config: `data/config.json["memory_backend"]` picks the impl.

---

## 3. ADMP draft (Phase 2, post-beta)

**AgeniusDesk Memory Protocol v0 draft** — specification to formalize after beta and before v1.

### 3.1 Vault conventions (already live, freeze as spec)
- Plain `.md` files with optional YAML frontmatter between `---` fences.
- `[[wikilinks]]` with `|alias`, `#heading`, and `folder/` prefix — Obsidian-compatible.
- Inline `#tags` and frontmatter `tags: [...]` merge into a single tag set.
- Hidden files (leading `.`) ignored. `.archive/` reserved for soft-delete.
- Seeded folders (customer-visible): `user/`, `agent/`, `shared/`, `sessions/`.
- Entity sharding (advanced, opt-in): `{entity}/` sibling folders alongside `shared/`. Defaults to "one entity" with everything under `shared/`. MSPs / agencies enable multi-entity via `config.json["entities"] = [...]`.

### 3.2 Backend contract (Python Protocol type)
Spec'd as abstract methods on a `MemoryBackend` class. See §2 — already enumerated.

### 3.3 MCP tool contract
Six tools over a backend, signatures frozen:
- `search_notes(query, tag?, limit)`
- `read_note(path)`
- `write_note(path, content)` — nudge agents toward `agent/` and `sessions/` in the tool description.
- `append_note(path, content)`
- `list_backlinks(path)`
- `list_note_tags()`

### 3.4 Hook interface (for Phase 3 agents-runtime)
Session capture: agents-runtime posts to `POST /api/notes/sessions/{YYYY-MM-DD}/append` with the session transcript summary. Notes module defines the `/sessions/` folder conventions and append semantics; runtime owns the capture.

Promotion: nightly — agents-runtime emits `data/notes/drafts/*-promotions.md` files; human reviews weekly via `agdctl memory review --week` (new CLI in Phase 3).

### 3.5 Adapter discovery
`data/config.json`:
```json
{
  "memory_backend": "sqlite_fs",
  "memory_options": {}
}
```
Planned backends:
- `sqlite_fs` — default, ships with the product. FS + SQLite FTS5.
- `qdrant_git` — Business tier. Vault is a git repo; search is Qdrant (semantic + BM25).
- `cloud` — future. Hosted multi-device with CRDT sync.

---

## 4. agents-runtime extraction path (Phase 3, v2)

### 4.1 Source material
- `LEGACY-Docs/LEGACY-AI/Planning/plan-second-brain-architecture-2026-04-18.md` — the legacy-agents design as the maintainer runs it.
- Already scheduled to live on the dev machine Docker (`M:\legacy-agents\`).

### 4.2 What becomes the product
Split legacy-agents into:
- **agents-runtime** (product): Docker image with `scheduler` (APScheduler) + `runner` (claude-agent-sdk tier dispatch) + `cost ledger` (SQLite) + `Ollama adapter` + `permissions.yaml` schema + FastAPI control surface.
- **the maintainer's agents** (personal): the specific YAML-defined agents (morning-brief, daily-reflection, cantique-order-monitor, etc.). Not shipped. Live in LEGACY-Docs or legacy-agents-private.

### 4.3 Runtime features to package
- **Tier dispatch** (`local` / `haiku` / `sonnet` / `opus`) with per-agent Infisical key fetch.
- **Cost ledger** with daily budget enforcement and Slack/webhook alerting.
- **Permissions.yaml** schema for agent capability gating (lethal-trifecta mitigations from LEGACY plan §Security).
- **Ollama sidecar support** for zero-cost local tier (customers point at their own Ollama; the dev machine-specific GPU routing is not in the product).
- **MCP client** wired to dashboard MCP + customer's own MCP servers, with auth via the existing secrets store.
- **Memory integration**: every agent invocation can write session notes to the vault via the dashboard MCP.

### 4.4 How it ships with AgeniusDesk
Optional profile in `docker-compose.yml`:
```yaml
# docker compose --profile agents up -d
services:
  agents-runtime:
    image: ageniusdesk-agents-runtime:latest
    profiles: [agents]
    ...
```
Zero-agents install by default. Customers drop YAML into `data/agents/` to activate.

### 4.5 Billing / tier
`agents-runtime` is a **Business-tier** add-on. Free and Pro can't start the profile.

---

## 5. Tier matrix (adjusted)

| Feature | Free | Pro | Business |
|---|---|---|---|
| n8n instances | 2 | 5 | Unlimited |
| Dashboard, Workflows, Errors | ✓ | ✓ | ✓ |
| Secrets store (simple) | ✓ | ✓ | ✓ |
| Compound / typed secrets | — | ✓ | ✓ |
| AI Assistant (BYOK) | ✓ | ✓ | ✓ |
| **Notes vault (single-entity)** | ✓ | ✓ | ✓ |
| **Terminal + claude-code + agdctl** | — | ✓ | ✓ |
| **Dashboard MCP (read-only tools)** | — | ✓ | ✓ |
| Code Lab (Monaco + AI) | — | ✓ | ✓ |
| MCP Server integrations (user-registered) | — | ✓ | ✓ |
| Insights Dashboard, Version History, Promotion | — | ✓ | ✓ |
| **Entity-sharded memory (multiple entities)** | — | — | ✓ |
| **Dashboard MCP mutations** (trigger_workflow, restart_instance) | — | — | ✓ |
| **agents-runtime** (scheduled Claude/Ollama agents) | — | — | ✓ |
| **Alternate memory backends** (Qdrant, git-sync) | — | — | ✓ |
| Organizations / Client Portal | — | — | ✓ |
| SAML / LDAP SSO, Audit log | — | — | ✓ |

Bold rows are new or changed by this plan. Update `backend/license.py` and the `/api/admin/license` plan cards accordingly.

---

## 6. Pre-beta work items

1. **One-pager onboarding**: rewrite `docs/BETA_PREREQS.md`'s intro to lead with the "n8n × memory" pitch. Link to a 60-second walkthrough (terminal demo, save a note, ask claude to reference it next session).
2. **License gating**: wire Terminal + Notes + Dashboard-MCP into `has_feature()` checks. Free tier: Terminal and Notes nav items show upgrade prompt. Pro unlocks them.
3. **Memory module docstring**: add a top-of-file comment to each `backend/modules/notes/*.py` citing this doc as the API contract, so Phase 2 extraction doesn't violate invariants.
4. **Telemetry (opt-in)**: count MCP tool calls per session. Tells us what agents actually use post-launch and informs the Phase 2 ADMP surface.
5. **Vault README**: the seeded `README.md` in `data/notes/` should include the pitch. Customer's first impression of the vault should explain why it exists.

Each of these is <1 hour. Total ~4 hours of pre-beta polish.

---

## 7. Risks and open questions

### Known risks
1. **The pitch is untested.** "n8n × memory" is our bet but no customer has seen it yet. The one-pager onboarding is the mitigation — if testers don't react positively, reframe before GA.
2. **Terminal iframe auth gap.** ttyd on port 7681 has no auth; CF Access covers the dashboard, not the sidecar. Current beta nodes don't expose 7681 publicly but this is a ticking clock. **Must fix before non-the maintainer users hit the Terminal tab.** Plan: reverse-proxy 7681 through the dashboard's FastAPI with a per-session token, mint on Terminal-view-mount. File as a P0 before any Pro subscriber can enable Terminal.
3. **Memory backend drift.** If Phase 1 merges code that bypasses the module API (directly reading `data/notes/*.md` from another module), Phase 2 extraction breaks. Enforcement: PR template check + a CI grep for path violations.
4. **legacy-agents leak.** the maintainer's agents refer to LEGACY-specific entities/paths. Make sure none of that lands in the shipped `agents-runtime` image.

### Open questions (answer before Phase 2 starts)
1. Does `agents-runtime` ship as a separate Docker image published to its own registry, or always bundled? (Bundled = simpler; separate = enables non-AgeniusDesk customers.)
2. Is the Qdrant adapter worth the complexity for Business-tier, or does a local-only SQLite + embeddings (e.g., sqlite-vec) get 80% of the value?
3. Does the maintainer's LEGACY-AI memory get a public adapter variant ("legacy-personal") or stay unversioned in LEGACY-Docs?

---

## 8. What changes in the existing code

### Add, before beta
- `docs/BETA_PREREQS.md` rewrite (pitch in intro).
- `backend/license.py` feature flags for `terminal`, `notes`, `dashboard_mcp`.
- Frontend nav gating (lock icon on Terminal/Notes for Free tier).
- `backend/modules/notes/README.md` — one page summarizing the API contract referenced in this doc.
- One telemetry event: MCP tool calls counter.

### Do not change, pre-beta
- The module layout of `backend/modules/notes/`.
- ttyd configuration (tmux + iframe is the shipping design).
- The dashboard MCP tool names or signatures.

### Follow-up after beta
- P0: terminal reverse-proxy + auth (see §7).
- Start ADMP extraction in a branch.
- Spike sqlite-vec as a simpler alternative to Qdrant for Business-tier.

---

## 9. References

- `LEGACY-Docs/LEGACY-AI/Planning/plan-second-brain-architecture-2026-04-18.md` — legacy-agents source-of-truth.
- `CHANGELOG.md` — 2026-04-18 entries are the feature set this plan freezes.
- `ROADMAP.md` — update after this plan lands to reflect Phase 1/2/3 split.
- Existing specs: `docs/specs/compound-secrets.md`, `docs/specs/tech-docs-agents.md`.
