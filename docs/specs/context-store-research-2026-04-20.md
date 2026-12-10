---
title: Context Store research — Airbyte Agent Engine + AgeniusDesk application
status: research
date: 2026-04-20
owner: maintainer
related:
  - second-brain-integration-2026-04-18.md
  - backend/modules/notes/
  - backend/modules/second_brain/
---

# Context Store research

Source: Michel Tricot / Airbyte LinkedIn post, 2026-04-20 — "Airbyte Agent Engine
public beta, 2 months ahead of schedule." Reviewing because AgeniusDesk already
has the bones of a local-first context store (the `notes` + `second_brain`
modules) and the Airbyte framing clarifies what to build next.

## 1. What Airbyte shipped

### Agent Engine (public beta, 2026-04-20)
Two layers:

1. **Agent connectors** — open-source Python packages. Typed API access to SaaS
   platforms. Usable standalone (no Airbyte account). ~10 LOC to wire one into
   an agent. Launch set: HubSpot, Salesforce, GitHub, Linear, Gong, Zendesk,
   Asana, Stripe, Jira, 20+ total; hundreds more on roadmap from Airbyte's
   existing 600+ replication connector catalog.
2. **Hosted platform** — subscription. Manages multi-tenant OAuth,
   per-customer token isolation, data replication, audit trail. White-label
   auth widget that drops into a host app; users connect their own accounts.

### Context Store (the headline feature)
- Replication-powered **object store** managed by Airbyte (not a vector DB).
- When enabled on a source, Airbyte **auto-copies a curated subset** of
  records into the store. Hourly refresh, not configurable. Airbyte picks the
  fields it thinks matter for search — user does not define the schema.
- Queries: natural-language prompts → object-based queries across records.
  Claim: sub-500 ms latency.
- Per-source isolation, org-level access controls, PII masking hooks.
- Explicitly positioned *against* vector RAG: no embeddings, no chunk re-rank,
  just replicated records queried structurally.
- SDK pattern:
  ```python
  gong = GongConnector(auth_config=AirbyteAuthConfig(...))

  @agent.tool_plain
  @gong.tool_utils
  async def gong_execute(entity, action, params):
      return await gong.execute(entity, action, params or {})
  ```

### Auth architecture (notable)
Three-tier token model: operator (15 min) → customer-scoped (20 min) →
widget (CORS-protected). Every API call proxies through Airbyte for audit.
Frameworks they call out explicitly: Pydantic AI, LangChain, MCP.

### What they did NOT publish
Pricing, concrete backend tech (object storage implementation), schema
selection criteria for Context Store, refresh knobs, SLA.

## 2. Why this matters for AgeniusDesk

Primary existing pieces:

- `backend/modules/notes/` — Obsidian-compatible local markdown vault. FTS5
  over title/body/tags, backlinks, wikilinks, tag index. Source of truth on
  disk. Spec: `docs/specs/second-brain-integration-2026-04-18.md`.
- `backend/modules/second_brain/router.py` — fan-out search merging notes FTS
  with Qdrant `legacy_memory`.

Gap vs. Airbyte framing: AgeniusDesk's store today indexes **operator-authored
text** (notes, session logs). Airbyte's Context Store indexes **replicated
records from third-party SaaS**. Those are complementary, not competing. The
pitch "Datto RMM for n8n" implies we already sit in front of operational data
(n8n workflow history, executions, errors, messages, secrets). We can build a
Context Store over *that* surface without needing Airbyte's connector fleet.

## 3. What we could build on the existing bones

All optional, ordered by leverage-per-effort:

1. **Unify the existing indices under a `context_store` surface.**
   Single search endpoint that fans out across: notes FTS, n8n executions
   (SQLite mirror), errors table, messages table, Qdrant memory. Today
   `second_brain/search` only covers notes + Qdrant. Cheap, high value for
   the assistant module's MCP tool catalog.
2. **Add a `records/` store next to `notes/`**. Airbyte-style: structured
   records keyed by source + entity type, queryable by field. Backends we
   already have (SQLite + JSONB-style JSON columns) make this trivial. Lets
   us ingest small external datasets (HubSpot contacts, Linear issues, n8n
   metadata) without standing up Qdrant or an external context service.
3. **Wire the assistant MCP tool surface to expose context store queries**.
   Tools: `search_context(q)`, `get_record(source, id)`,
   `list_recent(source)`. The assistant module already has MCP client + RAG
   plumbing; adding tools that target our own store is a few hundred LOC.
4. **Agent scratchpad → Context Store promotion**. `agent/` notes are
   unstructured; periodically extract structured facts (tagged, dated) into
   a promoted table for fast lookup. Uses existing parser.
5. **(Later) Consume Airbyte agent connectors directly**. They're open
   source Python, MIT-ish. If a customer has HubSpot, we pull their records
   via Airbyte's connector into our local store. Avoids Airbyte's hosted
   tier and keeps the local-first posture that AgeniusDesk sells on. Risk:
   license terms on individual connectors — verify per-connector.

Non-goals / things we should NOT copy:

- Airbyte's hourly non-configurable refresh — we already have per-workflow
  live ingestion via webhooks. Keep event-driven.
- The three-tier token model — overkill for single-tenant local deploys.
  Defer until we genuinely have multi-tenant hosted customers.
- Replacing notes FTS with embeddings-only search. The notes module is
  intentionally local-first, zero-dep, offline-capable. Keep FTS as the
  primary index; Qdrant stays optional.

## 4. References

- Blog: https://airbyte.com/blog/agent-engine-public-beta
- Docs root: https://docs.airbyte.com/ai-agents
- Context Store: https://docs.airbyte.com/ai-agents/platform/context-store
- Product: https://app.airbyte.ai
- Comparison piece (competitive landscape):
  https://airbyte.com/agentic-data/context-stores-compared
- Connector catalog framing: https://airbyte.com/ai

## 5. Open questions

- Do we want to add a structured-records layer (#2 above) inside this repo,
  or push that into LEGACY-DEV and expose it via MCP? Former keeps the
  "works with any n8n" pitch intact. Latter reuses existing MCP infra.
- Is the assistant tool catalog the right integration point, or do we want
  a first-class "Context" view in the UI (sibling to Notes)?
- What's the minimum useful ingestion surface for v0.2? n8n execution
  history is the obvious first candidate — it's already in SQLite.
