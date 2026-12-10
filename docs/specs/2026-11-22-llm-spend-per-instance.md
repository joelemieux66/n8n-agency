# LLM tokens and spend per instance

Status: IN PROGRESS (2026-11-22). Steps 1, 2 and 4, billed spend per instance and the Fleet view are built on `cluster/2026-11-21`; see "Progress" and "Built later on 2026-11-22". Budgets per workspace are not built.
Date: 2026-11-22
Owner: The maintainer
Scope: `~/Developer/agdenterprise`, modules `observability` and `llm_cost`, the Overview.

## What it is

One number per n8n instance: model calls, tokens in, tokens out and estimated spend, for any window, with the
workflows and models behind it. It covers self-hosted and n8n Cloud instances, and every figure says how it was
obtained.

## What exists today

Most of the plumbing is already in the product. This spec closes gaps; it does not add a second pipeline.

| Part | Where | State |
|---|---|---|
| Spend by instance, workflow and model | `llm_cost/attributed.py`, `GET /api/llm-cost/attributed`, LLM Cost > Attributed | built; reads `otel_spans` |
| Cost from execution run-data | `observability/cost.py` (`enrich_trace`) | built; fetches through each instance's own key. Read `tokenUsage` only until step 2 |
| Cost from GenAI span attributes | `observability/genai.py` | built; prices n8n's own model spans at ingest too |
| Traces rebuilt from execution history | `observability/backfill.py` (`backfill_instance`) | built; runs on request only, capped at 500 executions |
| Trace to instance mapping | `observability/instance_map.py` | built |
| Price book and overrides | `backend/pricing`, `/api/llm-cost/pricing` | built |

## What was measured on 2026-11-22

**Local build, `GET /api/llm-cost/attributed?days=30`:**

| Instance | Calls | Tokens in | Tokens out | Cost | Note |
|---|---|---|---|---|---|
| pg-order (k3s) | 79 | 134,147 | 8,055 | 0.02 USD | priced as `openai/gpt-4o-mini` |
| n8n-lab | 801 | 2,768,594 | 112,146 | 0 | all 801 unpriced (`qwen/qwen3-coder-30b`, a local model) |
| the four n8n Cloud instances, demo-queue | none | | | | no row at all |

The pg-order row is wrong by three orders of magnitude. The same cluster's own database holds 31,236 model calls of
`google/gemini-3.8-flash` for the same day, 69.07 USD at the billed rate, within 0.03 % of the provider's usage
figure. So coverage and the model name are both off for an instance that does export traces.

**fde-dev (n8n Cloud), public API, read-only, 33 executions:**

- `GET /api/v1/executions/{id}?includeData=true` returns run-data. 18 model outputs across 7 workflows, all
  `lmChatOpenAi` typeVersion 1.3.
- Every model output carries `tokenUsageEstimate` (`promptTokens`, `completionTokens`, `totalTokens`). None carries
  `tokenUsage`. `cost.py` reads only `tokenUsage`, so it prices nothing on this instance.
- 11 of the 18 estimates have `completionTokens: 0`. Those are the turns where the model returned a tool call and
  no text. The estimate undercounts output tokens on agent workflows.
- The model name is at `response.generations[0][0].generationInfo.model_name`, and in the node parameter `model`
  as a resource locator. It is not at `json.options.model`, where `cost.py` looks.
- Response size: median 22 KB, largest 3.6 MB.

## Gaps

| # | Gap | Evidence |
|---|---|---|
| G1 | Agent workflows were counted twice | n8n writes usage on each `chat` span and the total again on the agent's `invoke_agent` span; both were priced. n8n-lab: 2,768,594 tokens in before the fix, 1,562,897 after. FIXED in step 1 |
| G2 | Run-data reader misses the estimate and the model name | fde-dev: 18 outputs, 0 priced |
| G3 | ~~Run-data enrichment only works for the active instance~~ | not a gap: the docstring was stale, the code already fetches per instance. Docstring corrected |
| G4 | No scheduled pull for instances that export no traces | Cloud instances have no row; backfill is manual and capped at 500 executions. This is also the whole pg-order gap: the cluster does not export traces to this build, and its 79 calls are one capped backfill from 2026-11-21 |
| G5 | Estimates and provider figures look the same | the row has one `estimated` flag for everything |
| G6 | Local models count as unpriced | n8n-lab: 801 unpriced calls that cost nothing |
| G7 | No per-instance figure on the Overview | spend is only on LLM Cost > Attributed |

## Design

### Three sources, one table

| Source | For | How | Quality label |
|---|---|---|---|
| `span` | self-hosted instances that export traces | read `gen_ai.request.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens` from the model span at ingest (G1) | `reported` |
| `pull` | n8n Cloud, and any instance with no trace export | a collector reads new executions with run-data through the instance's API key (G2 to G4) | `reported` when `tokenUsage` is present, `estimated` when only `tokenUsageEstimate` is |
| `push` | instances where Agency may hold no execution-read key, or sits outside the network | a workflow on the instance posts the same rows to an ingest route | as `pull` |

All three write `llm_call`: `instance_id, execution_id, workflow_id, node_name, run_index, model, tokens_in,
tokens_out, started_at, source, quality`. Primary key `(instance_id, execution_id, node_name, run_index)`, so a call
seen by two sources is stored once. `span` wins over `pull` and `push`; `reported` wins over `estimated`.

Cost is not stored. It is tokens times the price book at read time, so a corrected price changes history, as the
price book already works.

### Pull collector

- A `LeaderLoop` per the existing pattern, every 5 minutes, one instance at a time.
- Cursor per instance: the highest execution id already read. First run reads back to the instance's pruning
  window or `AGD_LLM_PULL_BACKFILL_DAYS` (default 7), whichever is shorter.
- List without data first, then fetch run-data only for workflows that contain a model node (from the workflow
  list Agency already caches). Cap per pass (default 200 executions) and per response (skip and record anything
  over 5 MB).
- Uses the instance's own API key, never the active instance's client.
- Read-only: `GET` on executions and workflows.

### Run-data reader

Per model output, in this order:

1. tokens: `json.tokenUsage`, else `json.tokenUsageEstimate` (quality `estimated`).
2. model: `json.response.generations[0][0].generationInfo.model_name`, else `json.options.model`, else the node
   parameter `model` (literal or resource-locator `value`). An expression that cannot be resolved is recorded as
   `unknown` and shown as such.

### Push workflow (fallback)

Native nodes: Schedule Trigger, the n8n node (get many executions, include data), one Code node for the reader
above, HTTP Request on a Header Auth credential to `POST /api/llm-cost/calls/ingest`. Tagged, in a project, in a
folder, shipped as JSON under `deploy/workflows/`. Same reader, same rows. Built only when a customer needs it.

### What the user sees

- **Overview:** two tiles for the selected instance, Tokens and Model spend, for the window the page already
  uses. A marker when any part is estimated, and "no data" (not zero) when no source covers the instance.
- **LLM Cost > Attributed:** the instance table gains tokens in and out, the source, and the share that is
  estimated. A local model shows as "local, no charge", not as unpriced.
- **Fleet Health card:** spend for the last 24 hours per instance.

## Honesty contract

- A figure carries its source and its quality. Estimated tokens are never added into a figure shown as reported.
- An instance with no source shows "no data", never 0.
- An n8n estimate undercounts output on tool-calling turns. The UI says so next to any estimated figure.
- Spend is tokens times a price, not an invoice. Where a provider source is connected, the existing reconciliation
  table shows billed against attributed.
- Retention bounds history: executions pruned before the first pull are gone, and the page shows the earliest
  date each instance is covered from.

## Progress (2026-11-22)

| Step | Result |
|---|---|
| 1 | Cause of the pg-order figure found: no trace export to this build, one capped backfill (G4), not a pricing fault. The double count (G1) found on n8n-lab and fixed: `genai.cost_row` skips an n8n `invoke_agent` span; migration 021 clears the rows already written. n8n-lab went from 801 calls and 2,768,594 tokens in to 642 calls and 1,562,897 |
| 2 | Reader takes `tokenUsage`, else `tokenUsageEstimate`, and the model name from `generationInfo.model_name`. Source label `n8n-rundata` or `n8n-rundata-estimate` in `cost_source`. Tests on the recorded fde-dev shapes |
| proof | `POST /api/otel/backfill/run` for fde-dev: 32 executions, 228 spans, 0 errors. Attributed now shows fde-dev: 17 calls, 14,029 tokens in, 45 out, 0.07 USD, all estimated. 10 of the 17 read 0 output tokens, the undercount named above |

| 4 | Scheduled pull built as `observability/pull.py`: a leader loop around `backfill_instance` with `skip_backfilled`, off unless `AGD_LLM_PULL_INSTANCES` names instances (by name or id). Settings: `AGD_LLM_PULL_INTERVAL_SEC` (300, floor 60), `AGD_LLM_PULL_LOOKBACK_DAYS` (7), `AGD_LLM_PULL_MAX_EXECUTIONS` (200 per instance per pass). Status at `GET /api/otel/pull/status`. Health detection is off for pulled history |
| proof | Local build, fde-dev and fde-demo. First pass: fde-demo 136 executions, 772 spans, 10.2 s, 0 errors; fde-dev 0 new, 21 already read, 0.5 s. Second pass five minutes later: 0 fetched on both (21 and 136 skipped), under 1 s each. fde-demo has no model node in those 136 executions, so it has no spend row; that is correct, and the UI must show it as covered with no model calls, not as no data |

Filter, added the same day: the pull reads the instance's workflow list, keeps the workflows that hold a language-model node (`@n8n/n8n-nodes-langchain.lm*`), and fetches run-data only for their executions. The set is cached for 15 minutes. When the list cannot be read the pass fetches nothing and records the reason. Measured: fde-dev 12 model workflows, 11 executions skipped without a fetch; fde-demo 4 model workflows, all 136 executions skipped. A root node that calls a provider without a model sub-node records no usage in run-data and is not seen by this path.

Not built in step 4: the 5 MB response cap, a per-instance switch in the UI, and persistence of the last-pass status across restarts.

One design change follows from this: the existing backfill already turns execution history into spans in `otel_spans`, with real traces taking precedence. So the pull collector (step 4) is a schedule and a cursor around `backfill_instance`, and the separate `llm_call` table (step 3) is not needed. The quality label lives in `cost_source`.

## Built later on 2026-11-22

| What | Where | Proof |
|---|---|---|
| A spend source names the instance it pays for (`instance_id`, every source type) | `providers/base.py` `COMMON_FIELDS`, `attributed.billed_by_instance` | pg-order linked to its OpenRouter key: 153.57 USD this month, equal to the provider's own figure |
| Billed spend per instance, per source and summed, with `unlinkedProviders` | `GET /api/llm-cost/attributed` `billedByInstance` | one source tested; the several-sources path is written and not yet exercised with two real keys |
| Fleet view: spend on every tile, fleet total, Spend tab (by instance, billed by source, by workflow with models, by model) | `views/fleet-health.js` | screenshots on the local build |
| A model marked local shows as "local", never unpriced | `pricing.set_override(local=True)`, `localCalls` in the rollups | `qwen/qwen3-coder-30b` on n8n-lab: 600 calls, "local" |
| pg-order in the scheduled pull | `AGD_LLM_PULL_INSTANCES` on the running container | first pass 200 executions, 7 s, 0 errors |

## Accuracy today, and the keys it depends on

The figures are as good as the keys Agency is given. On the local build of 2026-11-22 it holds one inference key
with usage visibility, and no admin or management key for any provider. That is the limit on accuracy, not the
design.

| Provider | Key Agency needs | What it returns | State on 2026-11-22 |
|---|---|---|---|
| OpenRouter | inference key | spend for that key: today, week, month, total, limit | have it for pg-order; exact |
| OpenRouter | management key | per-model spend for the account, 30 completed days, per-key usage | not held |
| OpenAI | admin key, or a key with `api.usage.read` | organisation cost and tokens, by project and by key | not held; a project key answers 403 |
| Anthropic | admin key | organisation spend and tokens, by model and workspace | not held |
| Azure OpenAI, Bedrock, Vertex | cloud cost API with a reader role | cost by resource or deployment | no source type built |

Without those keys an instance falls back to read spend: tokens from each model call times the price book. That
figure depends on n8n still holding the execution, on the model being in the price book, and on n8n reporting real
token counts. n8n Cloud returned only token estimates on fde-dev, which undercount output on tool-calling turns.

With read-only usage keys for each provider an instance uses, every instance has a billed figure that equals the
provider's, a per-source breakdown and a total, and read spend is left to do what only it can: split the bill by
workflow and by model. `unlinkedProviders` already tells the operator which provider is called and not yet covered.

An admin or management key reports a whole organisation. Per-instance accuracy then needs one of: a key per
instance (OpenRouter), a project per instance (OpenAI, filtered by `project_ids`), or a workspace per instance
(Anthropic). The rollout guide has to state this, because it is a provider-side setup step for the customer.

## Direction: workspaces as cost centres

The buyer is an enterprise platform team that runs several n8n instances for several departments and has to
deploy, update and monitor all of them. For that buyer a workspace is the cost centre.

What already follows the workspace selection: Fleet Health, Errors, Load, Spend and Models, and the attributed
API (`scope_filter`). So spend per department is the Spend tab with a workspace selected, today.

Not built:

| Piece | What it is |
|---|---|
| Budget per workspace | a monthly amount and currency on the workspace record; spent, remaining and forecast on the Fleet view |
| Budget alerts | threshold findings through `alerts.findings.raise_system`, kind `cost`, routed to the workspace owner |
| Cross-workspace view | one table, a row per workspace: instances, billed, read spend, budget, percent used, at-risk models |
| Chargeback export | CSV or API per workspace and month, with the source of every figure |
| Shared sources | a source that pays for instances in two workspaces needs a split rule; today a source links to one instance |
| Boundary | a workspace is a view scope, not a security boundary (`docs/specs/2026-09-07-workspaces-and-tenancy.md`); a cost centre a department must not see into needs the hard-tenancy line |

## Order of work

| Step | What | Proof |
|---|---|---|
| 1 | G1: price n8n model spans at ingest | pg-order: calls within 1 % of the cluster's own count for the same day, model `google/gemini-3.8-flash` |
| 2 | G2, G5: the reader and the quality label | unit tests on the fde-dev shapes recorded above |
| 3 | `llm_call` table and the attributed query on top of it | the Attributed tab unchanged for existing rows |
| 4 | G3, G4: the pull collector | fde-dev shows a row; a second pass adds nothing |
| 5 | G6, G7: local models, the Overview tiles | screenshot per instance |
| 6 | push workflow | only on request |

## Open questions

1. Whether n8n Cloud returns `tokenUsage` for any provider or node version. fde-dev showed only estimates, on one
   node type, with one credential type. Check Anthropic and Azure OpenAI nodes before promising reported figures
   on Cloud.
2. Why pg-order shows 79 calls: traces not reaching Agency, or reaching it and not being matched. Step 1 starts
   by finding out.
3. Whether to persist a correction factor for estimated output tokens, or leave the undercount visible. This
   spec leaves it visible.
4. Load on a busy Cloud instance: fetching run-data for every AI execution. The cap and the workflow filter bound
   it; measure on fde-prod before turning it on by default.
