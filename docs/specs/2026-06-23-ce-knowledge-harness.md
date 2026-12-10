# CE Spec: Knowledge → Workspace Harness

Status: draft for approval
Date: 2026-06-23
Repo: ageniusdesk-ce (M:\Code\ageniusdesk-ce)
Author: working session with the maintainer

## 1. Intent

Turn the Knowledge section from a personal notes app into the **harness**: a single
containerized local filesystem that is the working surface for every agent in
AgeniusDesk. Agents read and write it, add-ins (e.g. a future YouTube research
module) save into it, and humans browse and edit it. One root, one volume, one
mental model.

## 2. Current state (grounded)

- The vault is `data/notes/` inside the `dashboard-data` Docker volume, so the
  "containerized filesystem" already physically exists.
- Backend is solid: `notes/storage.py` (path-sandboxed read/write/append/archive,
  refuses `..`, absolute, and backslash escapes), `notes/index.py` (SQLite FTS5
  search, tags, backlinks), `notes/parser.py` (frontmatter + wikilinks).
- The vault renders as a **separate `notes` view**, reachable only by the
  "Open Vault →" button in Knowledge. No nav entry, so it feels buried.
- Knowledge has four sections: Sources (Qdrant RAG), Connectors (MCP toggles),
  Instructions (the "constitution"), Notes/Vault (a button only).
- **The gap:** agents have zero file access. `assistant/tools.py` exposes only
  n8n tools. Nothing reads or writes the vault. Today it is a notepad next to the
  agents, not a harness.
- The constitution lives at `data/baseline/baseline.md`
  (`assistant/baseline/loader.py`, `BASELINE_DIR = data/baseline`), edited via
  `GET/PUT /api/assistant/baseline`, prepended into agent system prompts.

## 3. Target architecture

### 3.1 Workspace root + layout

- Physical root stays the existing vault dir to avoid migration risk. Present it
  in the UI as the **Workspace**. (Optional clean rename `data/notes` →
  `data/workspace` with idempotent one-time migration; CE is pre-release so the
  rename is low risk. Default recommendation: rename, since there are no shipped
  installs to migrate.)
- Seed layout (extend `storage.ensure_vault()`):
  - `AGENTS.md`        — steers all agents (see 3.3)
  - `notes/`           — human notes
  - `docs/`            — documentation agents/humans write
  - `workflows/`       — saved n8n workflow JSON
  - `research/`        — add-in output (YouTube research, etc.)
  - `agent/`           — agent scratchpads
  - `sessions/`        — per-day session logs
  - `shared/`          — canonical facts
  - `.archive/`        — soft-deleted files (existing)

### 3.2 Agent file toolset (the actual harness)

Add a sandboxed file toolset, thin wrappers over `notes/storage.py`, wired into
`assistant/tools.py` `TOOL_DEFINITIONS` + `execute_tool`, so it flows through
**both** the OpenAI-compatible and Anthropic provider paths (they share the tool
list; Anthropic path converts schemas). Tools:

- `workspace_list(path="")`         — folder tree / listing
- `workspace_read(path)`            — read a file
- `workspace_write(path, content)`  — create or overwrite
- `workspace_append(path, content)` — append (agent scratch accumulation)
- `workspace_search(query, tag?)`   — FTS over title/body/tags
- `workspace_move(src, dst)`        — rename/move (optional, phase 1.5)
- `workspace_archive(path)`         — soft-delete to `.archive/`

Constraints:
- Every op resolves through `storage.resolve()`; tools never accept host paths.
  No `..`, no absolute, no backslash, must stay under root.
- **Access model (approved): full read/write across the whole workspace**,
  sandboxed to root. No per-folder write restrictions in v1.
- Tool descriptions name the layout and conventions (where to save workflows vs
  docs vs scratch) so agents file things coherently.

### 3.3 Instructions → AGENTS.md (approved)

- Migrate the constitution from `data/baseline/baseline.md` to `AGENTS.md` at the
  workspace root. On boot: if `AGENTS.md` is absent and `baseline.md` exists, move
  it; else seed a default `AGENTS.md`.
- `baseline/loader.py` reads `AGENTS.md` (keep the version/merge/override machinery;
  only the path changes). The prepend-into-system-prompt behavior is unchanged.
- The Instructions UI becomes "edit the AGENTS.md file" — it is now a real,
  visible file in the workspace, which resolves the "what is this for" confusion.
- `GET/PUT /api/assistant/baseline` can stay as the edit endpoint (back it by
  AGENTS.md) or be reframed as a normal workspace file edit. Keep the endpoint in
  v1 to limit churn.

### 3.4 Knowledge page → workspace explorer

- Knowledge becomes the **workspace file explorer**: the vault browser + editor
  (reuse `notes.js` components) renders **inline** as the primary content. Remove
  the "Open Vault →" bounce.
- Add a real nav entry so the workspace is apparent (label TBD: "Workspace" or keep
  "Knowledge"; recommend "Workspace").
- Sources (Qdrant RAG) and Connectors (MCP) are about *external* knowledge, not
  the workspace; demote them to a "Config"/secondary area within the page
  (collapsed sections or a subtab).
- The standalone `notes` view either merges into Knowledge or stays as a
  deep-link target the inline explorer reuses.

### 3.5 Add-in contract (future, not in this build)

- The harness is designed so a future add-in (separate, standalone module) can be
  handed the workspace root and write outputs under its folder (e.g.
  `research/<topic>/...`) using the same `storage` API / file tools. No special
  plumbing: a path + a write tool. The `research/` folder is seeded for exactly
  this, so the convention exists without any add-in present.
- **No add-in ships now.** A YouTube research module is a *possible future
  standalone release*, mentioned only as the motivating example. It is explicitly
  out of scope for the CE build; do not implement it as part of this work.

## 4. Security

- All file I/O sandboxed to the workspace root via `storage.resolve()`.
- No secrets written to the workspace; `.env`/`data/.secret_key` stay out and
  remain gitignored. Tools reject paths outside root.
- MIT, source-only; no internal infra references in the public CE tree.

## 5. Phasing

- **Phase 1 (core harness):** workspace file toolset wired into agents +
  AGENTS.md migration + seed layout. Backend-first; verifiable via the assistant.
- **Phase 2 (UX/IA):** Knowledge → inline workspace explorer + nav entry; Sources/
  Connectors demoted to config. (Done; section renamed to "Harness".)
- **Future (not scheduled):** the add-in contract above enables standalone add-in
  modules to write into the harness. A YouTube research module is a candidate
  future standalone release, not part of the CE build.

## 6. Open questions

- Nav label: "Workspace" vs keep "Knowledge".
- Rename physical dir `data/notes` → `data/workspace` now, or keep `data/notes`.
- Keep `/api/assistant/baseline` as the AGENTS.md edit path, or route AGENTS.md
  edits through the generic workspace file API.
