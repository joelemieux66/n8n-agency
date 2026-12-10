---
id: c3-baseline-instructions
status: ready
created: 2026-04-25
updated: 2026-04-25
sprint: C-series
---

# C3 — Baseline Instruction Set ("Constitution")

## Problem

Every agent run today builds its system prompt from the per-config `system_prompt` string in `data/config.json` (see `backend/modules/assistant/providers.py:263`). There is no shared, versioned, operator-controlled "house rules" document that every agent inherits. Per-agent prompts drift, guardrails get restated (or worse, forgotten), and tenant-overridable policy has no place to live. The Notes/Knowledge IA already promises a `Knowledge → Instructions → Baseline` surface; nothing is wired up to it yet.

C3 ships the constitution: a single markdown document, versioned, with structured frontmatter, prefixed into every agent's system prompt before per-agent text. C2 (knowledge IA cleanup) builds the UI tab; C3 owns the storage, schema, injection, and API contract.

## Options considered

### Option A — Single markdown doc with YAML frontmatter, file-system-backed (chosen)
- One file: `data/baseline/baseline.md`.
- YAML frontmatter for metadata (`version`, `updated`, `overrideable_sections`).
- Body is operator-authored markdown with H2 sections that act as override anchors.
- Mirrors the Notes module pattern (`backend/modules/notes/storage.py`) almost exactly.

### Option B — SQLite row in a `baseline_instructions` table
- Schema: `(id, tenant_id, version, content, updated_at)`.
- Rejected: the data is naturally a document, not a row. Markdown-on-disk lets operators edit via Obsidian sync (Notes already supports this), and survives backups by sitting in the same volume. SQLite would force us to invent diff/version UI; the file approach lets us defer that.

### Option C — Multiple files, one per section
- E.g. `data/baseline/operating-principles.md`, `data/baseline/tone.md`, etc.
- Rejected for v1: too much UI complexity for a feature that hasn't proven its shape yet. C2 wants a single edit pane; many-files would force a tree view in a tab that already lives inside Knowledge → Instructions. We can split later if section-level versioning becomes a real requirement.

### Option D — Inline in `data/config.json` next to the existing `system_prompt`
- Rejected: config.json is a small, transactional store. Embedding a multi-KB markdown body bloats every config write. It also misses the "git-able / sync-able / Obsidian-editable" property that's a virtue of the Notes pattern.

**Decision: Option A.** The constraint that decided it: operators already trust the markdown-on-disk Notes pattern and the dashboard's "edit in tab OR edit in Obsidian, both work" property. Reusing that pattern is free; deviating from it costs documentation and surprise.

---

## Storage path + format

### Path

- **Single-tenant default (v1):** `data/baseline/baseline.md`.
- **Multi-tenant future (deferred to C1):** `data/baseline/{tenant_id}.md`. The single-tenant default at `baseline.md` becomes the special-case for `tenant_id="default"`. See [Tenant override hook](#tenant-override-hook).

### Format

Markdown with required YAML frontmatter at the top:

```markdown
---
version: 1
updated: 2026-04-25T00:00:00Z
overrideable_sections:
  - tone
  - tools
---

# AgeniusDesk Agent Constitution

## Operating principles
- Don't fabricate. Cite sources from the Knowledge module when making factual claims.
- Refuse out-of-scope requests politely.
- ...

## Tone
...

## Hard guardrails
- Never write to a production n8n instance without explicit human confirmation.
- ...

## Tools
- Prefer the `n8n_proxy` tools over scraping HTML.
- ...
```

### Why YAML frontmatter

The Notes module already parses YAML frontmatter (`backend/modules/notes/parser.py`). Reusing the parser keeps a single mental model for "operator-authored markdown with metadata" across the product.

### Sectioning convention

H2 headings (`## Section Name`) act as **override anchors** — when the spec says "agent X overrides the `tone` section," the loader rewrites the H2 named "Tone" (case-insensitive) in the assembled prompt. Sections not in `overrideable_sections` cannot be replaced; per-agent text only appends.

Slug rule: section name `Hard Guardrails` slugifies to `hard-guardrails` (lowercase, spaces to dashes, alphanumerics + dash only). The `overrideable_sections` list is the slug form.

---

## Frontmatter schema

```yaml
version: <int, required>           # increments by 1 on every PUT
updated: <ISO-8601 UTC, required>  # set by server on PUT, ignored on incoming
overrideable_sections: [str]       # optional list of section slugs
```

### Default section policy

The seed ships with this default:

```yaml
overrideable_sections:
  - tone-and-voice       # style varies legitimately per agent
  - tool-use-defaults    # read-only agents skip destructive-action gates
  - when-to-escalate     # autonomous agents may not escalate
```

Locked by default (not listed, cannot be overridden):

```yaml
locked_sections:
  - operating-principles  # truthfulness and citation are universal
  - hard-guardrails       # PII, secrets, prod-n8n writes — safety floor
```

Reasoning: agents legitimately differ on style and autonomy; they don't legitimately differ on truthfulness or safety.

### Validation rules

Enforced by `pydantic` model in `backend/modules/assistant/baseline/schema.py`:
- `version` must be a positive integer. Server rejects PUT with HTTP 409 if the inbound `version` doesn't match the on-disk version (optimistic concurrency — see [Versioning](#versioning)).
- `updated` is server-authoritative; any value the client sends is overwritten.
- `overrideable_sections` defaults to `[]`. Unknown slugs are stored verbatim (not validated against actual H2s in the body) — operators should not be hard-blocked by a typo, and the merge step at injection time logs a warning when a section is referenced but missing.

The body below `---` is opaque markdown. Maximum size: 64 KiB (sanity cap; reject larger with HTTP 413). The editor shows a soft warning banner at 8 KiB: "Constitution is getting long — consider whether all of this is universally applicable." Hard cap stays at 64 KiB as a fail-safe against accidental paste-of-novel.

---

## Injection point

### Exact location

`backend/modules/assistant/providers.py`, function `chat()` at lines 262–276 (current code). The relevant block today reads:

```python
# Build system prompt (shared across primary + fallback).
system = primary_cfg["system_prompt"] or _default_system_prompt()

# Baseline environment context runs on EVERY chat ...
try:
    baseline = await _build_baseline_context()
except Exception as e:
    logger.debug("baseline build raised (swallowed): %s", e)
    baseline = ""
if baseline:
    system += f"\n\n## Environment\n{baseline}"

if context:
    system += f"\n\n## Requested Context\n{context}"
```

**Naming hazard** (call out for agd-builder): the existing `_build_baseline_context()` function returns the *environment baseline* (active n8n instance, recent error counts, license tier — see `providers.py:1183`). It is **not** the C3 constitution. Do not rename it. Add the C3 reader as a separate function (`_load_constitution()` in the new `baseline/` module) and inject it earlier in the prompt assembly than the environment block.

### Composition order (final, prepended-to-postpended)

```
1. Constitution body                  # NEW (C3) — operator-authored house rules
2. Per-agent system_prompt            # existing — the chat config or the agent's own
   (fall back to _default_system_prompt() if empty)
3. ## Environment                     # existing — _build_baseline_context()
4. ## Requested Context               # existing — req.context if provided
5. ## Knowledge Files                 # existing — files from data/assistant_files/
6. ## Knowledge Sources / RAG         # existing — rag.build_rag_context()
```

### Why constitution first

- Position-priority: many models give early system prompt content more weight on alignment-relevant rules (anti-fabrication, refusals). House rules belong above per-agent task prose.
- Override semantics: per-agent prompts can append to or replace `overrideable_sections`. To do that cleanly, we need the constitution rendered first, then the merge step inspects/replaces, then per-agent body is appended.

### Final assembled string (illustrative)

```text
<constitution body, with overrides applied>

<per-agent system prompt OR _default_system_prompt()>

## Environment
- Active instance: ...
- Recent errors: ...

## Requested Context
<context>

## Knowledge Files
### foo.md
```
...
```

<RAG block>
```

### Concretely, what `chat()` becomes

```python
# Pseudocode for agd-builder
from backend.modules.assistant.baseline import loader as constitution

system_parts: list[str] = []

# 1. Constitution (with per-agent override merge)
try:
    const_text = await constitution.render(
        per_agent_overrides=primary_cfg.get("agent_overrides"),  # None today; D1 will populate
        tenant_id=primary_cfg.get("tenant_id", "default"),       # None today; C1 will populate
    )
    if const_text:
        system_parts.append(const_text)
except Exception as e:
    logger.debug("constitution render skipped: %s", e)

# 2. Per-agent / saved system prompt
system_parts.append(primary_cfg["system_prompt"] or _default_system_prompt())

# 3-6: existing environment, context, files, RAG (unchanged)
system = "\n\n".join(part for part in system_parts if part)
# ... existing append logic for environment / context / files / rag
```

`constitution.render()` is the single read path. It must be fail-soft: any error returns `""` and logs at DEBUG. Chat must never break because the constitution can't be loaded.

---

## Tenant override hook

C1 (multi-tenancy) has not shipped. To avoid a future schema migration, the C3 storage path and API are tenant-aware *in shape* but single-tenant *in behavior*:

| Hook point | v1 default | C1 future |
|---|---|---|
| File path | `data/baseline/baseline.md` | `data/baseline/{tenant_id}.md`, falling back to `default.md` if missing |
| `loader.render(tenant_id=...)` arg | always `"default"` | resolved from request auth context |
| API path | `GET/PUT /api/assistant/baseline` (no tenant in URL) | `GET/PUT /api/assistant/baseline?tenant=<id>` (admin-only when not equal to caller's tenant) |
| Frontmatter | no tenant field | optional `tenant_id` in frontmatter for sanity-check only |

**No code changes today** for tenant resolution. The `tenant_id` parameter on `render()` exists from day one with a `"default"` literal, so when C1 lands, the wiring point is already there.

When C1 lands, the loader logic becomes:
```python
def _path_for(tenant_id: str) -> Path:
    candidate = BASELINE_DIR / f"{tenant_id}.md"
    if candidate.exists():
        return candidate
    return BASELINE_DIR / "default.md"
```

The v1 file rename (`baseline.md` → `default.md`) is a one-line idempotent step in `ensure_baseline()`; document it in the C1 spec rather than doing it now.

---

## Versioning

- `version` (int) starts at 1 on first save.
- Every successful PUT increments it by 1.
- The PUT request must include the current version it expects to overwrite. Mismatch returns HTTP 409 (`{"error": "version_conflict", "server_version": <int>}`). This is optimistic concurrency, prevents two browser tabs from clobbering each other.
- **No history table in v1.** The current version is the only version stored. If we need rollback later, we can add an `_archive/` directory under `data/baseline/` with timestamped copies — the Notes module already uses this pattern (`storage.archive()`).
- `updated` timestamp is set server-side on every PUT (UTC, ISO-8601).

### Why no rollback UI in v1
The constitution is short (a few KB) and version-controlled implicitly via the operator's own backup of `data/`. Building a diff/restore UI is out-of-scope; if we discover real rollback demand, a future spec adds an `_archive/` mirror of the Notes archive pattern. Cost of inaction is small (operators can copy-paste from a backup); cost of premature complexity is real.

---

## Migration / cold start

### First boot, no baseline.md

1. `ensure_baseline()` runs on FastAPI lifespan startup.
2. If `data/baseline/baseline.md` does not exist, it is written from a seed string.
3. The seed lives **embedded in code** at `backend/modules/assistant/baseline/seed.py` as a Python string constant `DEFAULT_BASELINE`. (Rationale: bundling a `.md` file inside the package complicates Docker COPY paths and makes the deployed container vulnerable to a missing-file failure mode. A Python string is unconditionally there.)
4. Initial frontmatter: `version: 1`, `updated: <now>`, `overrideable_sections: ["tone", "tools"]`.

### Seed content (thin starter)

The seed is intentionally minimal — operators need to author the real text. Per `agd-author` ownership of "baseline-instruction constitution" content (CLAUDE.md, agent routing table), agd-author writes the production seed copy in a follow-up. The C2/C3 implementation pass ships a placeholder so the system works end-to-end before final copy lands.

```markdown
---
version: 1
updated: <RFC3339 timestamp>
overrideable_sections:
  - tone
  - tools
---

# AgeniusDesk Agent Constitution

This document is your installation's baseline rules for every agent.
Edit it from Knowledge → Instructions → Baseline, or directly on disk
at `data/baseline/baseline.md` (Obsidian-compatible).

## Operating principles
- Don't fabricate. When you don't know, say so.
- Cite knowledge sources by name when making factual claims.
- Refuse out-of-scope requests politely and offer a redirect.

## Tone
- Concise, direct, professional. Match the user's register.

## Hard guardrails
- Do not write to a production n8n instance without explicit user confirmation in the same turn.
- Do not exfiltrate secret values; reference secrets by `$NAME` only.

## Tools
- Prefer first-party tools over web search. Web search is a last resort.
```

### Existing installations

There is no existing constitution today, so there's nothing to migrate. The "no baseline.md" branch above is the only cold-start path. Operators upgrading to this version simply get the seed on first lifespan startup.

### Rollback story

If C3 ships and we need to back it out:
1. Delete the constitution-loader call in `chat()` (one block, marked with `# C3:` comments for greppability).
2. Leave `data/baseline/` on disk. The next startup without the loader is harmless.
3. The router stubs return 501 if disabled via feature flag (see Feature flag below).

### Feature flag

`AGD_CONSTITUTION_ENABLED` env var, **default `true`** — on out of the box. When set to `false`:
- `loader.render()` returns `""` immediately (no constitution injected)
- `GET /api/assistant/baseline` returns HTTP 503
- `PUT /api/assistant/baseline` returns HTTP 503

Cost: one `os.environ.get()` call in the injection path. Benefit: operators can disable the feature without a code revert if the constitution causes unexpected agent behavior in the field. This is the right time to add it — cheap now, expensive after GA.

---

## API shape

Mounted on the existing assistant router (`backend/modules/assistant/router.py`, prefix `/api/assistant`). New endpoints — Notes-style is heavier than we need (no tree, no search, no tags); these are scoped to a single document.

### `GET /api/assistant/baseline`

```http
GET /api/assistant/baseline
```

**Response 200:**
```json
{
  "version": 3,
  "updated": "2026-04-25T14:32:11Z",
  "overrideable_sections": ["tone", "tools"],
  "content": "# AgeniusDesk Agent Constitution\n\n## Operating principles\n- ...\n",
  "size": 1843
}
```

`content` is the markdown body **without** the frontmatter (frontmatter fields are pulled out into the top-level keys).

**Response 503:** `{"detail": "C3 disabled by AGD_CONSTITUTION_ENABLED=false"}`

### `PUT /api/assistant/baseline`

```http
PUT /api/assistant/baseline
Content-Type: application/json
```

**Request body:**
```json
{
  "expected_version": 3,
  "overrideable_sections": ["tone", "tools"],
  "content": "# AgeniusDesk Agent Constitution\n\n## Operating principles\n- ...\n"
}
```

**Response 200:** same shape as GET, with incremented version + new `updated`.

**Response 409:** `{"detail": "version_conflict", "server_version": 4}`

**Response 413:** `{"detail": "constitution body too large (max 64 KiB)"}`

### Why no DELETE / no archive
Deleting a constitution would leave agents with no house rules — undesirable as an explicit operation. To clear it, operators write an empty body via PUT. We can revisit if there's real demand.

### Auth
Both endpoints require admin role (existing `require_admin` dependency from `backend/modules/admin/`). The constitution is a global policy artifact; tenants without admin can read it via the per-agent merged prompt but cannot edit it.

### Mirroring Notes?
Notes' API is generic CRUD over many files. C3 is a single document with optimistic concurrency. The shape is closer to `/api/themes/active` or `/api/license` than to Notes. Don't shoehorn into the Notes contract.

---

## Files agd-builder will edit in the C2 implementation pass

| File | Change |
|---|---|
| `backend/modules/assistant/baseline/__init__.py` (new) | Package init. Re-exports `render`, `read`, `write` from `loader`. |
| `backend/modules/assistant/baseline/loader.py` (new) | `render(tenant_id, per_agent_overrides) -> str`, `read() -> dict`, `write(expected_version, content, overrideable_sections) -> dict`, `ensure_baseline()`. Mirrors `notes/storage.py` shape. |
| `backend/modules/assistant/baseline/schema.py` (new) | Pydantic models: `BaselineFrontmatter`, `PutBaselineRequest`, `BaselineResponse`. |
| `backend/modules/assistant/baseline/seed.py` (new) | `DEFAULT_BASELINE: str` constant. agd-author replaces the placeholder copy. |
| `backend/modules/assistant/baseline/merge.py` (new) | `apply_overrides(constitution_md, overrideable_sections, per_agent_text) -> str`. Section-level append/replace logic. |
| `backend/modules/assistant/router.py` | Wire stubs (added today) to call `baseline.loader`; remove 501. |
| `backend/modules/assistant/providers.py` | In `chat()` before the `system =` line at L263, call `baseline.loader.render()` and prepend. Wrap in try/except logging at DEBUG; never raise. |
| `backend/main.py` | In the FastAPI lifespan, call `baseline.loader.ensure_baseline()` next to (or just after) Notes' `ensure_vault()`. |
| `frontend/js/views/knowledge-instructions.js` (new) | The Knowledge → Instructions → Baseline editor. Plain `<textarea>` with version-tracking save; reuse the modal styling from `knowledge.js`. |
| `frontend/index.html` | Add the `Instructions` sub-tab under Knowledge per Section C2 of the notes doc. |
| `docs/notes-2026-04-25.md` | Mark C3 done in the triage section once shipped. |

No SQLite migrations needed — file-on-disk only. No `_migrate()` change in `backend/database.py`.

---

## Verification

### Unit tests (under `tests/unit/`)
- `test_baseline_loader.py`: read/write round-trip, version conflict, 64 KiB cap, missing-file cold-start seeds default.
- `test_baseline_merge.py`: override appends to a non-overrideable section, replaces an overrideable one, leaves untouched sections alone, handles missing section name with a warning.
- `test_baseline_injection.py`: assert `chat()` system prompt starts with the constitution body when present, gracefully omits it when loader returns `""`, and that environment block still follows. Use a captured-system-prompt fixture (mock `_dispatch_chat`).

### Integration smoke test
- Spin a fresh dashboard, hit `GET /api/assistant/baseline` → returns the seed at version 1.
- PUT a new body with `expected_version: 1` → returns version 2.
- PUT again with `expected_version: 1` → returns 409.
- Send a chat → captured system prompt contains the constitution body.

### Manual UAT (post-C2-frontend)
- Edit baseline in the UI, save, send a chat, observe the assistant respecting a new rule (e.g. add "Always reply in haiku" to the constitution and verify the next response is a haiku).

---

## Open questions

### 1. Per-tenant override hook (deferred to C1)
Resolved in shape, deferred in implementation. The `tenant_id` parameter exists from day one and defaults to `"default"`. C1's ticket owns the path-resolution logic. Logged here so it doesn't get re-litigated.

### 2. Per-agent prompts: ADD TO or OVERRIDE baseline sections?

**Decision: ADD TO is the default; OVERRIDE is opt-in via `overrideable_sections`.**

| Option | Pros | Cons |
|---|---|---|
| **Always add** | Simplest. House rules can never be silently bypassed by an agent definition. | Per-agent prompts that want to fully replace tone/persona must repeat the negation ("ignore the above tone, use this instead"), which models handle imperfectly. |
| **Always override** | Maximum flexibility per agent. | Easy to forget guardrails in a per-agent prompt and unintentionally drop them. Defeats the purpose of a constitution. |
| **Add by default, override per declared section** (chosen) | Operators get to mark e.g. `tone`, `tools` as override-friendly because they vary legitimately across agents, while `hard-guardrails` and `operating-principles` always stick. | Slight authoring complexity — operators have to think about which sections are policy vs. style. That's a feature, not a bug; it forces explicit intent. |

The constraint that decided it: hard guardrails and operating principles are the entire point of a constitution. A model where they can be silently overridden by per-agent prose makes the feature worse than nothing (false sense of safety). Tone and tools genuinely vary per agent and should be replaceable. The frontmatter `overrideable_sections` list makes the policy/style boundary explicit and operator-controlled.

### 3. UI: structured fields vs. raw markdown?

**Decision: raw markdown editor with frontmatter visible.**

| Option | Pros | Cons |
|---|---|---|
| **Structured form** (one field per section) | Easier for non-technical users; harder to malform. | Bakes in the section taxonomy — every change becomes a UI change. Users with strong opinions ("I want a 'Personas' section") are blocked. |
| **Raw markdown** (chosen) | Operators write whatever sections they want. The H2-based override mechanism is enforced by `merge.py`, not the UI. Mirrors how Notes works (raw markdown is the universal contract). | First-time users have no scaffold beyond the seed. |
| Hybrid (raw + a "guided" toggle) | Best of both | Twice the UI surface; deferred to a follow-up if seed-only proves insufficient. |

The constraint that decided it: the constitution has to be expressive enough for operators we haven't met yet. Structured forms encode our current opinion; markdown encodes their freedom. K1/K4 (the new-agent wizard) is where structured forms belong (per-agent task definition); the constitution is house-level policy and should be open-form.

### 4. (New, surfaced during spec) — Override merge for missing sections

When `overrideable_sections: ["tone"]` is declared but no `## Tone` H2 exists in the body, what happens to a per-agent override that targets `tone`?

**Decision:** Append the per-agent text under a new `## Tone` H2 at the end of the rendered prompt. Log a WARNING. This is forgiving and observable. Strict mode (reject the override) can come later if it causes silent surprises.

### 5. (New, surfaced during spec) — Constitution leak in error messages

The chat error path (`providers.py:_chat_*` functions) currently includes truncated provider response bodies in error toasts. If the constitution contains text that the model echoes in an error response, it could leak into the WebSocket events. F3's "no secret in messages or websocket" test should be widened to ensure constitution content is also redacted from any error string surfaced to the user (it's not secret per se, but echoing it is noisy and looks broken).

**Action:** Add an assertion in the C3 unit-test suite that asserts the constitution body is *not* substring-included in any error path. Defer the actual redaction to F3's test infrastructure since both share the same surface.

### 6. (Future) — Versioned snapshots
If the v1 "no rollback" decision turns out to be wrong, an `_archive/{ts}.md` mirror of `notes/storage.archive()` is the path forward. Cost is one new endpoint and a list view; not worth it speculatively.

---

## Cross-references

- `docs/notes-2026-04-25.md` Sections C2, C3, K (K relies on C3 for guardrail references).
- `backend/modules/notes/storage.py` — pattern this spec mirrors.
- `backend/modules/assistant/providers.py` `chat()` — injection point.
- F3 secrets boundary spec (when written) — shares the "what reaches a websocket event" assertion.
- C1 tenancy spec (deferred) — owns the path-resolution change at GA.
