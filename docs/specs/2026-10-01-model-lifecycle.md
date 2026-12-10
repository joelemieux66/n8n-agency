# Model Lifecycle

Status: BUILT (2026-10-01). Extends `docs/specs/2026-09-25-llm-cost.md`.

## What it is

A submodule of LLM Cost (`backend/modules/llm_cost/lifecycle/`). Inventories every model ID that n8n workflows and AGD agents reference or call, joins the inventory against public deprecation data per platform, and raises alerts before a retirement breaks a workflow. Each model carries the affected workflows, the first live replacement, and the cost change from the shared price book.

Out of scope: rewriting workflows, pausing workflows, per-tenant provider lifecycle APIs (see Open).

## Honesty contract

- A model with no catalog match is `unknown`, never `active`. Unknown and unresolved refs are listed under Untracked.
- A failed feed fetch keeps the last good payload (flagged `stale`). A failed instance scan keeps that instance's previous refs. Neither clears data.
- Cost deltas come only from `backend/pricing.py` and are flagged `estimated`. Either side unpriced gives `null`.

## Modules

| File | |
|---|---|
| `keys.py` | `lifecycle_key`, `split_date`, platform inference (`node_platform`, `host_platform`, `runtime_platform`, `match_platforms`) |
| `catalog.py` | feed fetch + parse, layered merge, `resolve`, `level_for`, `replacement_for`, `apply_override` |
| `scan.py` | static scan of raw workflow JSON per instance |
| `runtime.py` | runtime refs from `otel_spans`, `langgraph_runs`, `agent_runs` |
| `store.py` | refs, catalog, overrides, feed snapshots, status doc |
| `service.py` | the cycle (`run`), `rebuild_refs`, `build_view`, `cost_delta`, `sync_alerts` |

## Platforms

Lifecycle is per platform. Azure AI Foundry and Bedrock retire models on their own dates (Azure `gpt-4o` 2026-12-09, OpenAI `gpt-4o` 2026-10-23), so a catalog row is keyed `platform:model_key` and a ref only matches rows on its own platform.

- Static refs: platform from the node type (`lmChatAzureOpenAi` -> `azure`, `lmChatAnthropic` -> `anthropic`, `lmChatOpenRouter` -> `openrouter`, ...) or the HTTP Request host.
- Runtime refs: `gen_ai.provider.name` (or `gen_ai.system`) on a service span, else `n8n.node.type` from the span attributes, else `vendor/model` means OpenRouter, else the vendor guessed from the name (`claude` -> anthropic, `gpt`/`o3` -> openai, `gemini` -> google).
- OpenRouter refs match `openrouter` rows first, then the upstream vendor's rows. OpenRouter cannot serve a model the vendor retired.
- Unknown platform: vendor guessed from the name, else no match.

## Inventory

Two sources, unioned per `(instance_id, workflow_id, platform, model_key)`.

### Static scan

- IN: every non-archived workflow per instance, `GET /api/v1/workflows?limit=100&excludePinnedData=true` paged, with that instance's credentials.
- READS: langchain nodes whose short type is a vendor node (`openAi`, `anthropic`, `googleGemini`, `mistralAi`, `xAiGrok`, `deepSeek`, `perplexity`) or starts with `lmChat`, `lm`, `embeddings`, `reranker`. First present of `model`, `modelId`, `modelName` (`scan.NODE_MODEL_FIELDS`, from the n8n node catalog). A resource locator reads `value`.
- Expressions: `={{ ... }}` is recorded `dynamic` with no key. `=literal` without braces is the literal.
- Missing model parameter (node left on its default): recorded with an empty key, listed as untracked.
- Azure OpenAI: `model` is a deployment name, recorded `unresolved`. Map it with an `alias_of` override.
- Skipped: disabled nodes, Ollama and LM Studio nodes.
- HTTP Request nodes: `"model"` in `jsonBody` or a `model` body parameter when the host is a known provider API. Recorded `http_body`.
- SCHEDULE: every `lifecycle_scan_interval_sec` (default 21600), plus refresh.
- ON FAILURE: per instance; error recorded in `status.scan.errors`, previous static refs for that instance carried forward.

### Runtime

- READS: `otel_spans.model` (run-data `options.model`, the configured ID, not the provider-resolved snapshot), `langgraph_runs.model` as `agd / agent:<id>`, `agent_runs.token_usage.model` as `agd / session:<subagent>`.
- READS: service GenAI spans (`backend/modules/observability/genai.py`): any OTLP span with `gen_ai.request.model` gets model, tokens and cost from its own attributes at ingest (`cost_source = otel_genai`; `gen_ai.usage.cost` wins, else the price book estimate; `ollama`/`lmstudio` free). Workflow from the span's `n8n.workflow.id` / `n8n.workflow.name` when the trace has no n8n root, else `service:<service.name>`. Instance from `agd.instance.name` on the resource. Local-provider refs are skipped.
- WINDOW: `lifecycle_runtime_days` (default 30).
- OUT: `last_called_at`, `calls_window`, `tokens_in_window`, `tokens_out_window`, `cost_window`. Recomputed every cycle.

## Catalog

| Layer (low to high) | Source | Use |
|---|---|---|
| `genai_prices` | `genai_prices.data` model `deprecated` flag (installed via pydantic-ai) | status only |
| `endoflife` | `https://endoflife.date/api/v1/products/claude/`, `.../openai-api-models/` | dates only when `isEoas` or `isEol`; `eolFrom` on a maintained model is projected and ignored; `custom.aliases` expand to extra keys |
| `deprecations_info` | `https://deprecations.info/v1/deprecations.json` | primary. Daily scrape of official pages for OpenAI, Anthropic, Google, Vertex, Azure, Cohere, Groq, xAI |
| override | `llm_lifecycle_overrides` | status, dates, replacements, `alias_of`, `ignore`; keyed by model only, applies on every platform |

Mapping, deprecations.info: `deprecation_date` (else `announcement_date`) -> `deprecated_on`, `shutdown_date` -> `retires_on`, `replacement_models` -> `replacements`, `url` -> `source_url`. Endoflife: `eoasFrom` -> `deprecated_on`, `eolFrom` -> `retires_on`, `custom.recommendedReplacement` -> `replacements`.

Merge: highest layer wins per field; `deprecated_on` and `retires_on` take the earliest across the two feed layers; every layer's raw values kept in `sources`.

Status: `retired` when `retires_on <= today`, else `deprecated` when any layer flags it, else `active` when listed, else `unknown`. `ignored` comes only from an override.

- SCHEDULE: every 24h after a fully successful refresh, every 1h after a failed one.
- NETWORK: `httpx`, 20s timeout, `AGD_TLS_VERIFY`. No credentials sent. `AGD_LIFECYCLE_DISABLE_FETCH=1` uses stored payloads only.
- ON FAILURE: per source, last good payload from settings doc `lifecycle:feed:<source>`.

## Matching

`lifecycle_key`: lowercase; drop `vendor/` and `models/`; drop Bedrock region (`us.`, `eu.`, `apac.`, `global.`, ...) and vendor dot prefixes; drop `:tag` and `-vN` after a date; dots to dashes. Keeps `-YYYYMMDD` and `-YYYY-MM-DD` suffixes.

`resolve(platform, raw, key)`, in order, never across platforms:

1. `alias_of` override: the target key on the ref's platforms.
2. Strong exact: a row on the platform with feed evidence (a feed lists it, or genai-prices flags it deprecated).
3. Strong alias: the ref has no date, and dated rows with feed evidence share its base; take the latest date. `claude-sonnet-4-5` resolves to `claude-sonnet-4-5-20250929`.
4. Weak exact, then weak alias: rows only a price list mentions. A bare price-list entry for an undated alias cannot mask a retired dated snapshot.

Equality only. The price book's longest-substring match is not reused.

## Levels and alerts

| Condition | Level | Alert severity |
|---|---|---|
| deprecated, no `retires_on` or more than `lifecycle_warn_days` (90) out | `info` | none |
| `retires_on` within 90 days | `warn` | `low` |
| within `lifecycle_error_days` (30) | `error` | `medium` |
| within `lifecycle_critical_days` (7), or retired and still referenced | `critical` | `high` |
| no successful feed fetch for 72h | | `low` (`lifecycle\|feed_stale`) |

Alerts go through the alerts module (`backend/modules/alerts/findings.raise_system`, kind `cost`), so routing, destinations, the catch-all, and the outbox apply. One alert per model and platform, dedup key `lifecycle|<platform>:<model_key>`. A higher level closes the open alert (`superseded`) and opens a new one, which announces. A model that drops out (ref removed, override `ignore`, date moved) resolves. Static-only refs alert too. Skipped when `lifecycle_alerts` is off or the `alerts` feature is off. Body: days left, up to 10 workflows with state and window calls, replacement with cost change, notice URL. The title carries the date, not the day count, because a touch does not rewrite the title.

## Cycle

`hub.Hub._maybe_lifecycle`, leader only, checked every 30s, one cycle at a time as a hub task. `service.due` returns catalog, scan, and light (runtime join plus alert sync, every 10 minutes). `POST /lifecycle/refresh` and override writes set `flag:lifecycle_refresh` so the leader runs within one check. A cycle writes `lifecycle:status` (catalog per source, scan per instance, runtime, alerts) and broadcasts `llm_cost:lifecycle`.

## Cost delta

- With runtime tokens: `((rep.in - cur.in) x tokens_in + (rep.out - cur.out) x tokens_out) / 1e6`, plus percent of the current cost. Cache tokens not repriced.
- Static only or no token split (LangGraph runs): per-1M in/out difference only.

## Data model (migration 014)

- `llm_model_refs`: PK `(instance_id, workflow_id, platform, model_key)`; `workflow_name`, `model_raw`, `node_names_json`, `node_types_json`, `static_seen`, `runtime_seen`, `http_body`, `dynamic`, `unresolved`, `workflow_active`, `last_seen_at`, `last_called_at`, `calls_window`, `tokens_in_window`, `tokens_out_window`, `cost_window`. Rewritten whole each cycle in one transaction.
- `llm_model_lifecycle`: PK `catalog_id` (`platform:model_key`); `platform`, `model_key`, `model_id`, `status`, `deprecated_on`, `retires_on`, `replacements_json`, `source_url`, `sources_json`, `updated_at`.
- `llm_lifecycle_overrides`: PK `model_key`; nullable `status`, `deprecated_on`, `retires_on`, `replacements_json`, `alias_of`; `ignore`, `note`, `updated_by`, `updated_at`.

Dates are ISO `YYYY-MM-DD` TEXT. Epoch columns are UTC seconds.

## API

Under `/api/llm-cost`. Reads are viewer, mutations operator. Views honor the workspace scope; `agd` rows show only fleet-wide.

| Route | |
|---|---|
| `GET /lifecycle` | status, summary, per-model rows (platform, status, match, dates, days left, level, replacement, delta, workflows), untracked |
| `GET /lifecycle/refs?model=&instance=` | workflow refs |
| `GET /lifecycle/untracked` | refs with no lifecycle data |
| `POST /lifecycle/refresh {catalog, scan}` | request a cycle |
| `GET/PUT /lifecycle/overrides`, `DELETE /lifecycle/overrides/{model}` | operator layer |

`PUT /settings` now merges onto saved settings.

## UI

LLM Cost > Models: summary tiles (workflows at risk, retired in use, deprecated, models in use), feed and scan status, filters (needs action, deprecated or retired, unknown, all), model table with ALIAS / FLOATING / OVERRIDE tags, row drill-down to workflows (n8n editor links) and the override form, Untracked table. Settings tab: lifecycle on/off, alerts on/off, thresholds, rescan hours, runtime window.

## Settings

`lifecycle_enabled` (true), `lifecycle_alerts` (true), `lifecycle_sources` (all three), `lifecycle_warn_days` (90), `lifecycle_error_days` (30), `lifecycle_critical_days` (7), `lifecycle_scan_interval_sec` (21600), `lifecycle_runtime_days` (30). Validated `critical <= error <= warn`.

## Tests

`tests/test_llm_cost_lifecycle.py`, fixtures trimmed from real payloads in `tests/fixtures/lifecycle/`. No live network.

## Open

- Bedrock and Vertex: neither feed covers Bedrock; Bedrock refs mostly land as unknown. Candidate source: `ListFoundationModels` `modelLifecycle.status` with tenant credentials.
- Azure OpenAI models list `deprecation` dates need tenant credentials. Candidate source type alongside the LLM Cost sources.
- deprecations.info has one maintainer. Fallback is endoflife.date plus overrides; a direct scrape of provider pages is deferred until that feed goes stale in practice.
- `lmChatOpenAi` with a custom base URL (an OpenAI-compatible gateway) is read as `openai`; the credential's base URL is not inspected.
- Swap assist: write the replacement into a draft workflow version on the dev instance through `n8n_promote`.
