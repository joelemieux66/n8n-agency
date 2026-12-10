Last updated: 2026-11-22

# LLM Cost

LLM Cost (sidebar, Daily Ops) shows what your LLM usage costs: billed spend and quotas from each provider, token burn from the workstations running Claude Code, and how much of it n8n workflows and n8n Agency agents consumed.

Two rules hold everywhere: `--` means the value is unknown (never a hidden zero), and `EST` marks a figure estimated from tokens and the price book, not billed by the provider. A source that stops answering keeps showing its last good numbers marked `STALE` until they expire.

## Billed spend and read spend

Two different figures appear across LLM Cost and the Fleet view. They are never added into each other.

| Figure | Where it comes from | Accuracy |
|---|---|---|
| Billed | A spend source: the provider's own usage or billing API | The provider's figure |
| Read | Tokens on each model call n8n Agency read (traces or execution run-data), times the price book | An estimate. Depends on n8n still holding the execution, on the model having a price, and on n8n reporting real token counts |

Billed spend says how much. Read spend is the only one that splits by workflow and by model.

## Tabs

- **Pulse**: the fullest quota as a gauge, spend today and month to date (UTC), tokens per hour, source health, and active alerts.
- **Quota**: every budget, key limit, credit balance, and Claude plan limit, fullest first, with time to reset.
- **Spend**: one tile per source and a 30-day bar chart. Click a tile for per-model cost and, where the provider offers it, per-workspace, per-project, or per-key cost.
- **Heat**: daily peak quota over 20 weeks.
- **Attributed**: read spend per n8n instance, workflow, and model, agent runs (LangGraph fleet and captured Claude Code sessions), and billed vs attributed per provider per day. Window 7 to 90 days. Follows the workspace switcher; the reconciliation shows fleet-wide only.
- **Models**: every model your workflows use and whether its provider is retiring it. Below.
- **Sources**, **Devices**, **Pricing**, **Settings**: configuration, below.

Billed spend per instance and the mark-local control are on the Fleet view's Spend tab (`fleet.md`), not on these tabs.

## Adding sources

Store the key under Secrets first (or in env / Infisical), then add a source that references it by name, for example `$ANTHROPIC_ADMIN_KEY`. Raw keys are refused.

| Source | Key | Billed windows |
|---|---|---|
| Anthropic | Admin API key (`sk-ant-admin...`) | today, month to date |
| OpenAI | Admin key (`sk-admin-...`) | today, month to date |
| OpenRouter | An inference key for key spend and limits, a management key for credits, 30-day per-model spend, and per-key usage. Either alone works. | today, week, month, all time (inference key) |
| HTTP JSON | Any JSON endpoint, mapped with dotted paths | as mapped |

You can add several of each (two Anthropic orgs, several OpenRouter keys). Set a monthly budget to get a budget gauge. If `ANTHROPIC_ADMIN_KEY`, `OPENAI_ADMIN_KEY`, `OPENROUTER_KEY`, or `OPENROUTER_MANAGEMENT_KEY` resolves when no sources exist, one source per provider is created on first start.

Not built: a source type for Azure OpenAI, Bedrock, or Vertex cost APIs.

## Linking a source to an instance

Every source type takes **Pays for instance** (`instance_id`): the name or id of the n8n instance that key or org pays for. Set it only when that instance alone uses the key or org. An admin or management key reports a whole organisation, so a per-instance figure needs a key, project, or workspace per instance on the provider side.

`GET /api/llm-cost/attributed` then returns `billedByInstance`, one row per linked instance in the workspace scope:

| Field | Meaning |
|---|---|
| `sources` | Each linked source with its own `today`, `d7`, `mtd`, `total` |
| `today`, `d7`, `mtd`, `total` | Sum across the linked sources. `null` when no linked source reports that window |
| `estimated` | True when any contributing figure is an estimate |
| `unlinkedProviders` | Providers the instance's read model calls used that no linked source covers. When this is not empty, the billed total is partial |

Billed windows are the provider's own and ignore the `days` parameter. A disabled source, or one with no snapshot yet, is left out. The provider of a read call is inferred from the model id (`vendor/model` reads as OpenRouter), so `unlinkedProviders` is a heuristic.

Limits: a source links to one instance (no split rule for a key shared by two). The several-sources-per-instance sum is written and has been exercised with one real key only.

## How read spend is collected

Read spend lives on spans in `otel_spans`. `cost_source` on each priced span says how it was obtained:

| `cost_source` | Meaning |
|---|---|
| `otel_genai` | Model, tokens, and optionally cost read from GenAI attributes on an exported span |
| `n8n-rundata` | Provider-reported `tokenUsage` read from n8n execution run-data |
| `n8n-rundata-estimate` | n8n's own `tokenUsageEstimate`, used when the provider returned no usage. It reads 0 output tokens on a turn that returned a tool call and no text, so it undercounts agent workflows |

- An n8n `invoke_agent` span is not priced. It repeats the total of the agent's model calls, which are priced on their own `chat` spans. Migration 021 clears the cost fields on agent spans written before the fix.
- The run-data reader takes the model name from the request options, else from the name the provider answered with (`generationInfo.model_name`).
- A cost the span reports wins over an estimate from tokens.
- An instance with no model call read shows `no data`, never 0.

Three ways spans arrive: OTLP export from the instance, the on-request execution-history backfill, and the scheduled pull. Detail in `observe-and-reliability.md`.

### Scheduled pull

For instances that export no traces (n8n Cloud cannot export OTLP). A leader loop runs the execution-history backfill for the named instances, reading only executions it has not read before. Read-only on n8n: `GET` on workflows and executions, through each instance's own API key. Off unless `AGD_LLM_PULL_INSTANCES` is set.

| Setting | Default | Meaning |
|---|---|---|
| `AGD_LLM_PULL_INSTANCES` | empty (off) | Comma-separated instance names or ids |
| `AGD_LLM_PULL_INTERVAL_SEC` | 300 | Seconds between passes. Floor 60 |
| `AGD_LLM_PULL_LOOKBACK_DAYS` | 7 | How far back a pass looks |
| `AGD_LLM_PULL_MAX_EXECUTIONS` | 200 | Execution fetches per instance per pass |

- Only executions of workflows that hold a language-model node (`@n8n/n8n-nodes-langchain.lm*`) are fetched. The workflow set is cached for 15 minutes. If the workflow list cannot be read, the pass fetches nothing and records the reason.
- A root node that calls a provider without a model sub-node records no usage in run-data and is not seen.
- Pulled history does not open silent-failure findings.
- The pull and the manual backfill share one lock.
- `GET /api/otel/pull/status` returns the settings in effect and the last pass per instance (counts, errors, seconds).

Not built: a response size cap, a per-instance switch in the UI, the last-pass status across restarts (it is held in memory).

## Workstations (Claude Code)

Claude Code usage only exists on the machine that ran it, so a small forwarder pushes it. Open **Devices**, name the machine, and create a token. The token is shown once, with the install command for your platform:

- **macOS**: installs a LaunchAgent that starts at login. Log at `~/Library/Application Support/agd-llm-cost/forwarder.log`. Remove with `bash llm-cost-install-launchd.sh --uninstall`.
- **Windows**: registers a scheduled task at logon, headless; the token is cached with DPAPI. Remove with `llm-cost-install-task.ps1 -Remove`.
- **Anything else**: run `python3 llm-cost-forward.py --url <dashboard>` with `AGD_LLM_COST_TOKEN` set.

Each machine gets its own token and they add up. Only token counts per model, session counts, and Claude plan limit percentages leave the machine; prompts, responses, and paths never do. Try `python3 llm-cost-forward.py --dry-run --once` to see exactly what would be sent. Revoke a token in Devices and its pushes stop being accepted immediately.

## Alerts

Defaults: warn at 75% of any quota, critical at 90%, stale data, unreachable sources, and optionally a daily spend line. Alerts show on Pulse and raise a toast in Messages when they start, escalate, or clear (not on every poll). To also send them to Slack or Discord, set channels on the `llm_cost.alert` notification route.

Not built: budgets per workspace, budget alerts, a cross-workspace view, chargeback export.

## Model lifecycle (Models tab)

n8n Agency reads the model set on every LLM node in every workflow (and in HTTP Request nodes that call a provider API directly), adds the models Observe traces and agent runs show being called, and checks each one against public deprecation notices: deprecations.info and endoflife.date, refreshed daily. Each row shows the status, the retirement date and days left, which workflows use it, the provider's replacement, and what the swap would cost on your recent usage (EST).

Model calls made outside n8n by a service a workflow triggers show up too, if that service exports OpenTelemetry GenAI spans to `/api/otel/v1/traces` with `agd.instance.name` on the resource and `n8n.workflow.id` on each span (send the workflow id from the HTTP Request node as a header). n8n Agency prices each span from its token counts, or takes the cost the span reports.

- n8n Agency's own models are checked too, listed under the instance `AGD`: the default model per assistant provider, every id in the model picker fallback lists, the model and fallback model of each assistant job, and the default and reviewer model of each agent (with its environment override). They are read again on every cycle, about every 10 minutes, and raise the same alerts.
- `GET /api/assistant/models` adds a `lifecycle` block (`status`, `retiresOn`, `replacements`) to each deprecated or retired entry. The model pickers do not show it yet.
- The app's own defaults and suggestion lists hold current ids only (since 2026-11-24). They live in `backend/model_defaults.py` and `backend/modules/assistant/providers.py`; the UI reads them from `GET /api/assistant/model-defaults` and the `default` field of `GET /api/assistant/models`. A test fails when one of them is deprecated or retired in the recorded feeds.
- The price book keeps the older models, so past usage stays priced. A model with no known price shows no cost; it is never priced at zero.
- Dates are per platform. A model on Azure or Bedrock retires on that platform's date, not the vendor's.
- An undated model name like `claude-sonnet-4-5` follows its latest dated snapshot (tagged ALIAS).
- A `-latest` id like `claude-3-7-sonnet-latest` follows the newest dated snapshot of that model (tagged ALIAS).
- A Claude model is retired only when deprecations.info lists its shutdown. The endoflife.date date for Claude is the earliest day Anthropic may retire the model; the Retires column shows it as "not before" and it raises no alert.
- Workflows with no run in the usage window still count: the scan reads their configuration every 6 hours.
- **Untracked** lists what could not be checked: a model chosen by an expression, a node left on its default model, an Azure deployment name, or a model no feed lists. Open the model row and set an override: dates, a replacement, `Alias of` (map an Azure deployment to the real model), or ignore.
- Alerts go through Settings > Alerts as cost alerts: 90 days out is low, 30 days medium, 7 days or already retired high. Change the windows in LLM Cost > Settings.
- Set `AGD_LIFECYCLE_DISABLE_FETCH=1` (or `AGD_OFFLINE=true`) on an install with no internet; the tab then uses the last downloaded feeds and your overrides.

## Pricing

Estimates use one shared price book, in USD per 1M tokens. Resolution order: your override, then local (no charge), then the bundled current-generation table (cache reads and writes priced separately), then OpenRouter's public model list. Add an override on the Pricing tab when a contract price differs. A model with no price is left out of estimates and flagged `unpriced`, never guessed.

### Local models

n8n Agency cannot tell from a model name that it runs on your own hardware. Mark it once, for the whole install:

- Fleet > Spend > By model: **mark local** on a model with unpriced calls, **not local** to undo.
- Or `PUT /api/llm-cost/pricing/overrides` with `{"model": "<id>", "in": 0, "out": 0, "local": true}`. `DELETE /api/llm-cost/pricing/overrides/<id>` removes it.

A local model's calls count as `localCalls` in the attributed rollups, cost nothing, are not unpriced, and are not marked estimated. Ollama nodes, and GenAI spans whose provider is `ollama`, `lmstudio`, or `local`, are priced at zero without a mark.

The Pricing tab's override form has no local checkbox.

## Home Assistant

Settings > MQTT publishes each source as sensors with Home Assistant discovery. Broker credentials are secret references.

## Environment

| Variable | Default | Meaning |
|---|---|---|
| `AGD_LLM_COST_ENABLED` | `true` | Turns the module on |
| `AGD_LLM_COST_RETENTION_DAYS` | 400 | History kept |
| `AGD_LLM_COST_BUCKET_SEC` | 900 | Sample bucket size |
| `AGD_LLM_COST_DEMO` | unset | `1` exposes the demo source type |
| `AGD_PRICEBOOK_REFRESH_HOURS` | 24 | Age at which the OpenRouter price list is fetched again |
| `AGD_PRICEBOOK_DISABLE_REFRESH` | unset | `1` stops the price list fetch |
| `AGD_LIFECYCLE_DISABLE_FETCH` | unset | `1` stops the deprecation feed fetch |
| `AGD_OFFLINE` | `false` | `true` stops both fetches above and the Have I Been Pwned check (see [security.md](security.md)) |

The four `AGD_LLM_PULL_*` settings are under Scheduled pull above.
