> **Superseded by `docs/specs/2026-09-25-llm-cost.md`** (2026-09-25). Kept for history; this design was never built.

# API Cost Tracking

Status: Superseded (was: Design locked, ready for `agd-builder`).
Owner: agd-architect.
Last updated: 2026-04-28.

## Problem

AgeniusDesk operators run two distinct LLM workloads through the platform:

1. The built-in assistant (every `/api/assistant/chat` call across Anthropic, OpenAI, OpenRouter, Ollama).
2. n8n workflows that hit external LLM APIs (HTTP Request nodes, OpenAI nodes, custom Function nodes).

Today the platform has zero spend visibility. An operator cannot answer "what did I burn this month" or "which workflow is the biggest LLM cost", and there is no defensive trip wire when a runaway agent loop blows past a sane budget.

The assistant module already returns `usage.input_tokens` / `usage.output_tokens` from every provider call (see `backend/modules/assistant/providers.py`, the `total_usage` accumulator pattern at lines 489, 593, 729, 835). The instrumentation half is free. We need persistence, pricing, an n8n ingest path, a dashboard widget, a dedicated view, and a budget tripwire.

## Options considered

**Storage location.**
- (A) New SQLite table in the existing `data/dashboard.db`. Cheap, zero ops, fits the additive `_migrate()` pattern. Aggregation queries on a single-tenant install will be fast enough for years (one row per LLM call, sub-million rows).
- (B) Time-series store (DuckDB / ClickHouse / Prometheus). Rejected. Heavy operational cost for a feature where the working set is "spend so far this month" and "last 30 days at daily granularity".
- (C) Reuse `metric_snapshots`. Rejected. That table is for cached aggregates, not raw event ingest, and lacks the fields we need.

**Decision: A.** New `api_costs` table. Aggregations served by SQL `GROUP BY` over the indexed `occurred_at` column. Budget alerts run a single `SUM(cost_usd)` over the current month.

**n8n ingest.**
- (A) Webhook (`POST /api/costs/ingest`). User pastes a Function node snippet after each LLM call. Explicit, transparent, no scraping fragility, and works for any node type that returns token counts. Requires user action per workflow.
- (B) Execution scraping. Crawl `/executions/{id}` JSON, walk the run data, extract token counts from known node types. Brittle, model-name detection is fragile, never sees usage from custom HTTP Request nodes.
- (C) MITM proxy. Capture LLM API calls in transit. Massive scope, breaks TLS pinning, never landing.

**Decision: A as primary, B as future fallback.** Ship the webhook + a copy-paste Function node snippet. Mark execution scraping as a deferred enhancement (`docs/specs/cost-tracking-future-scrape.md`, not written now). No flag; just absent.

**Pricing source.**
- (A) Hardcoded JSON in a Python module, manually curated per release. Deterministic, no runtime network call, easy diff in PRs.
- (B) Live fetch from OpenRouter's `/api/v1/models` endpoint (it returns prices). Useful for OpenRouter passthrough, but doesn't help Anthropic / OpenAI / Ollama and adds a network dep to a hot path.
- (C) Per-tenant override JSON.

**Decision: A primary, B deferred.** A static pricing table in `backend/modules/costs/pricing.py` with a clear "last updated" date string and a TODO to add an OpenRouter live-pricing refresh as a separate spec when prices drift more than a few times per quarter.

**Auth on the ingest webhook.**
- (A) Shared bearer token (`COSTS_INGEST_TOKEN` resolved through `_resolve_secret_ref`). One value, easy paste into n8n Header Auth credential.
- (B) Per-instance token. More isolation but no real adversary model on a single-tenant LXC.
- (C) None (mirror `errors/webhook` which currently has no auth). Rejected. The errors webhook ingest of unauth'd JSON is a known issue we are not propagating.

**Decision: A.** A single bearer token, looked up at request time so rotation is instant. If unset, the endpoint refuses with 503 and a clear error, mirroring the assistant `not configured` pattern.

## Decision summary

- One additive table: `api_costs`.
- One static pricing module: `backend/modules/costs/pricing.py`.
- One new module: `backend/modules/costs/` exposing `router`, `recorder`, `pricing`, `budget`.
- One auto-capture hook in the assistant chat path. No instrumentation outside the assistant + the explicit n8n webhook.
- Budget threshold lives in `config.json` under `costs.budget_usd`. Crossing it broadcasts a `cost_alert` WebSocket event and drops a row in `messages` for persistence.
- New "Costs" sidebar entry, modeled after `errors.js`.
- A new dashboard widget `costs` registered in the existing widget registry.

## Data model

### Table: `api_costs`

```sql
CREATE TABLE IF NOT EXISTS api_costs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,                       -- 'assistant' | 'n8n'
    instance_id TEXT NOT NULL DEFAULT '',       -- for 'n8n' source; empty for 'assistant'
    workflow_id TEXT NOT NULL DEFAULT '',
    workflow_name TEXT NOT NULL DEFAULT '',
    execution_id TEXT NOT NULL DEFAULT '',      -- when n8n provides it
    provider TEXT NOT NULL,                     -- 'anthropic'|'openai'|'openrouter'|'ollama'|'unknown'
    model TEXT NOT NULL,                        -- raw model id from the provider
    tokens_in INTEGER NOT NULL DEFAULT 0,
    tokens_out INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL DEFAULT 0,           -- computed at ingest from pricing table
    pricing_version TEXT NOT NULL DEFAULT '',   -- e.g. '2026-04-28' (lets us recompute later)
    occurred_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_costs_occurred ON api_costs(occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_costs_source ON api_costs(source, occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_costs_workflow ON api_costs(workflow_id, occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_costs_provider_model ON api_costs(provider, model);
```

### Migration snippet

Append to `backend/database.py:_migrate()`. Idempotent: `CREATE TABLE IF NOT EXISTS` covers fresh installs, and an `ALTER TABLE` block guarded by a `PRAGMA table_info(api_costs)` check covers any future column additions (none yet).

```python
# api_costs — feature added 2026-04-28. Created here (not in _init_tables) so
# upgraded installs pick it up at next boot without an explicit step.
await db.execute("""
    CREATE TABLE IF NOT EXISTS api_costs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        source TEXT NOT NULL,
        instance_id TEXT NOT NULL DEFAULT '',
        workflow_id TEXT NOT NULL DEFAULT '',
        workflow_name TEXT NOT NULL DEFAULT '',
        execution_id TEXT NOT NULL DEFAULT '',
        provider TEXT NOT NULL,
        model TEXT NOT NULL,
        tokens_in INTEGER NOT NULL DEFAULT 0,
        tokens_out INTEGER NOT NULL DEFAULT 0,
        cost_usd REAL NOT NULL DEFAULT 0,
        pricing_version TEXT NOT NULL DEFAULT '',
        occurred_at TEXT NOT NULL DEFAULT (datetime('now'))
    )
""")
await db.execute("CREATE INDEX IF NOT EXISTS idx_costs_occurred ON api_costs(occurred_at DESC)")
await db.execute("CREATE INDEX IF NOT EXISTS idx_costs_source ON api_costs(source, occurred_at DESC)")
await db.execute("CREATE INDEX IF NOT EXISTS idx_costs_workflow ON api_costs(workflow_id, occurred_at DESC)")
await db.execute("CREATE INDEX IF NOT EXISTS idx_costs_provider_model ON api_costs(provider, model)")
await db.commit()
```

Rollback story: `DROP TABLE api_costs;` at the SQLite shell. Schema is purely additive, no other table references it, no FK fanout. Frontend gracefully renders zero state when the table is empty.

Default for existing rows: not applicable, table starts empty.

## Pricing table

File: `backend/modules/costs/pricing.py`.

```python
"""Static LLM pricing table. Prices are USD per 1M tokens.

Update procedure:
  1. Bump PRICING_VERSION to today's date (YYYY-MM-DD).
  2. Add or change rows in PRICING.
  3. Add a CHANGELOG entry with the source URL for the price change.
  4. Old `api_costs` rows keep their original `pricing_version` so historical
     reports stay reproducible.
"""

PRICING_VERSION = "2026-04-28"

# (provider, model_id) -> (input_per_1m, output_per_1m)
PRICING: dict[tuple[str, str], tuple[float, float]] = {
    # Anthropic
    ("anthropic", "claude-sonnet-4-6"):       (3.00, 15.00),
    ("anthropic", "claude-sonnet-4-5"):       (3.00, 15.00),
    ("anthropic", "claude-haiku-4-5"):        (1.00,  5.00),
    ("anthropic", "claude-opus-4-7"):         (15.00, 75.00),

    # OpenAI
    ("openai", "gpt-4o"):                     (2.50, 10.00),
    ("openai", "gpt-4o-mini"):                (0.15,  0.60),
    ("openai", "gpt-4.1"):                    (2.00,  8.00),
    ("openai", "gpt-4.1-mini"):               (0.40,  1.60),
    ("openai", "o1"):                         (15.00, 60.00),
    ("openai", "o1-mini"):                    (3.00, 12.00),

    # OpenRouter — passthrough; we strip the provider prefix and look up the
    # underlying model. e.g. "anthropic/claude-sonnet-4" -> ("anthropic","claude-sonnet-4").
    # See pricing.lookup() for the resolution rule.

    # Ollama (always free)
    ("ollama", "*"):                          (0.0, 0.0),
}


def lookup(provider: str, model: str) -> tuple[float, float, str]:
    """Return (input_per_1m, output_per_1m, pricing_version).

    Resolution order:
      1. Exact (provider, model) match.
      2. Ollama wildcard.
      3. OpenRouter: split on first '/' and recurse with the underlying provider.
      4. Fallback (0, 0) — captured tokens, untracked spend. Logged once per
         (provider, model) pair so the operator knows the table needs an update.
    """
    p, m = (provider or "").lower(), (model or "").strip()
    if (p, m) in PRICING:
        i, o = PRICING[(p, m)]
        return i, o, PRICING_VERSION
    if p == "ollama":
        return 0.0, 0.0, PRICING_VERSION
    if p == "openrouter" and "/" in m:
        sub_provider, sub_model = m.split("/", 1)
        return lookup(sub_provider, sub_model)
    return 0.0, 0.0, PRICING_VERSION


def compute_cost(provider: str, model: str, tokens_in: int, tokens_out: int) -> tuple[float, str]:
    """Return (cost_usd, pricing_version)."""
    i, o, ver = lookup(provider, model)
    cost = (tokens_in / 1_000_000.0) * i + (tokens_out / 1_000_000.0) * o
    return round(cost, 6), ver
```

Unknown-model logging: emit `logger.warning("costs: no pricing for %s/%s", provider, model)` exactly once per process via a module-level `_warned: set[tuple[str, str]]`. Avoids log spam for high-volume mystery models.

## API surface

### `POST /api/costs/ingest`

Auth: `Authorization: Bearer <COSTS_INGEST_TOKEN>` (resolved via `_resolve_secret_ref("$COSTS_INGEST_TOKEN")` at request time, supports both `.env` and the encrypted secrets store).

Request body:

```json
{
  "source": "n8n",
  "instance_id": "prod",
  "workflow_id": "abc123",
  "workflow_name": "Sales Outreach",
  "execution_id": "98765",
  "provider": "openai",
  "model": "gpt-4o-mini",
  "tokens_in": 1240,
  "tokens_out": 380,
  "occurred_at": "2026-04-28T14:30:00Z"
}
```

Required fields: `provider`, `model`, `tokens_in`, `tokens_out`. All others optional. `source` defaults to `"n8n"`. `occurred_at` defaults to server time.

Response: `{"success": true, "id": 1234, "cost_usd": 0.000358, "pricing_version": "2026-04-28"}`.

Errors: 401 (missing/wrong token), 422 (invalid body), 503 (no `COSTS_INGEST_TOKEN` configured).

### `GET /api/costs/summary`

Query params: `instance_id` (default `"all"`).

Response:

```json
{
  "today_usd": 1.234,
  "mtd_usd": 23.45,
  "budget_usd": 50.0,
  "budget_pct": 47.0,
  "budget_status": "ok",
  "top_workflows": [{"workflow_id":"abc","workflow_name":"Sales","cost_usd":12.10}],
  "top_models":    [{"provider":"openai","model":"gpt-4o","cost_usd":15.20}],
  "top_sources":   [{"source":"n8n","cost_usd":18.10},{"source":"assistant","cost_usd":5.35}]
}
```

`budget_status` is one of `ok` (`<70%`), `warn` (`70-99%`), `over` (`>=100%`). When `budget_usd` is unset, status is `ok` and `budget_pct` is `null`.

### `GET /api/costs/records`

Query params: `limit=50`, `offset=0`, `source=""`, `instance_id=""`, `provider=""`, `range=""` (`24h`|`7d`|`30d`|`mtd`|`""`).

Response:

```json
{
  "records": [{
    "id": 1234, "source": "assistant", "provider": "anthropic",
    "model": "claude-sonnet-4-6", "tokens_in": 1500, "tokens_out": 600,
    "cost_usd": 0.0135, "workflow_id": "", "workflow_name": "",
    "instance_id": "", "execution_id": "",
    "occurred_at": "2026-04-28T14:30:00Z"
  }],
  "total": 482
}
```

### `GET /api/costs/series`

Query params: `days=30`, `bucket="day"` (only `day` for v1), `instance_id=""`.

Response:

```json
{"series": [{"date": "2026-04-01", "cost_usd": 0.85, "tokens_in": 12000, "tokens_out": 3000}, ...]}
```

Used by the time-series chart in the Costs view.

### `GET /api/costs/budget` and `PUT /api/costs/budget`

```json
{"budget_usd": 50.0, "alert_threshold_pct": 80}
```

Persists to `config.json` under `costs.budget_usd` and `costs.alert_threshold_pct`. Default threshold 80%.

## Auto-capture hook (assistant)

Insertion point: `backend/modules/assistant/router.py`, the `chat()` function, immediately after the `result = await providers.chat(...)` call (current line 154–161) and before the existing `if "error" in result:` check at line 162.

Reasoning for placement: the providers layer always normalizes `result` to include `usage.input_tokens`, `usage.output_tokens`, `provider`, and `model` (verified at providers.py lines 546–548, 606–608, 689–692, 792, 851). On error paths `usage` is absent or zero so the recorder will no-op. We capture *both* primary and fallback served calls because `served_by` is irrelevant for cost. Cost belongs to the call that actually ran.

```python
# After: result = await providers.chat(...)
# Before: if "error" in result:
try:
    from backend.modules.costs import recorder as _cost_recorder
    await _cost_recorder.record_assistant_call(result)
except Exception as _e:
    logger.warning("cost recording failed: %s", _e)
```

The recorder itself:

```python
# backend/modules/costs/recorder.py
async def record_assistant_call(result: dict) -> int | None:
    usage = result.get("usage") or {}
    tokens_in = int(usage.get("input_tokens") or usage.get("prompt_tokens") or 0)
    tokens_out = int(usage.get("output_tokens") or usage.get("completion_tokens") or 0)
    if tokens_in == 0 and tokens_out == 0:
        return None  # error or empty response
    provider = result.get("provider") or "unknown"
    model = result.get("model") or "unknown"
    return await _insert(
        source="assistant", provider=provider, model=model,
        tokens_in=tokens_in, tokens_out=tokens_out,
    )
```

Fail-soft is critical. A cost-recording failure must never break a chat response. The bare `except Exception` at the call site is intentional and matches the constitution's fail-soft pattern.

After the insert, the recorder calls `budget.check_and_alert()` (cheap aggregate query, runs inline). If we measure latency impact later, move it to a `BackgroundTasks` queue.

## n8n webhook flow

### Auth setup

1. Operator sets `$COSTS_INGEST_TOKEN` via Settings > Secrets (or `.env`).
2. Operator creates an n8n "Header Auth" credential named `AGD Costs Ingest` with header `Authorization` and value `Bearer <token>`.
3. Operator pastes the Function node snippet (below) after each LLM-calling node, configured with that credential.

### Function node snippet (TypeScript-flavored JS that n8n accepts)

```javascript
// AgeniusDesk: report LLM cost. Drop after any LLM node whose output exposes
// token usage. Adjust `usageOf` for your specific node shape.
const item = $input.first().json;

// Map your node's usage shape to a normalized one.
function usageOf(d) {
  // OpenAI node: d.usage.prompt_tokens / d.usage.completion_tokens
  // Anthropic node: d.usage.input_tokens / d.usage.output_tokens
  // HTTP Request raw: walk d as needed.
  const u = d.usage || {};
  return {
    tokens_in:  u.input_tokens  ?? u.prompt_tokens     ?? 0,
    tokens_out: u.output_tokens ?? u.completion_tokens ?? 0,
    model:      d.model || u.model || 'unknown',
  };
}

const u = usageOf(item);

await $http.request({
  method: 'POST',
  url: 'https://app.ageniusdesk.com/api/costs/ingest',
  headers: { 'Authorization': 'Bearer ' + $env.COSTS_INGEST_TOKEN },
  body: {
    source: 'n8n',
    instance_id: $env.AGD_INSTANCE_ID || 'prod',
    workflow_id:   $workflow.id,
    workflow_name: $workflow.name,
    execution_id:  $execution.id,
    provider: 'openai',           // change per node
    model: u.model,
    tokens_in:  u.tokens_in,
    tokens_out: u.tokens_out,
  },
  json: true,
});

return [{ json: item }];   // pass through, do not mutate workflow data
```

This snippet ships at `backend/modules/costs/n8n_snippet.js` and is served verbatim by `GET /api/costs/n8n-snippet` so the Costs view can render it in a copy-to-clipboard block.

A pre-built n8n workflow (`Cost Reporter (template)`) is added to the bundled samples shipped on every beta LXC. Authoring tracked separately via `agd-author`.

## Frontend layout

### Dashboard widget (`costs`)

Register in `frontend/js/views/dashboard.js` `WIDGETS` map:

```js
costs: { id: 'costs', title: 'API Spend', size: 'half', render: mountCosts },
```

Add to `DEFAULT_LAYOUT` after `errors`. The widget body, mounted via `mountCosts(container)`:

```
+-----------------------------------------+
| API Spend                  [open Costs] |
+-----------------------------------------+
|  Today: $1.23     MTD: $23.45 / $50.00  |
|  [============>             ] 47%       |  <- progress bar, color by status
|                                         |
|  Top model: gpt-4o ($15.20 MTD)         |
|  Top workflow: Sales Outreach ($12.10)  |
+-----------------------------------------+
```

Refresh: subscribes to the `cost_recorded` WebSocket event for live updates and a 60s setInterval as fallback. Calls `GET /api/costs/summary`.

Color rule: progress bar background var `--ok`, `--warn`, `--err` based on `budget_status`. Reuses base.css palette.

### Costs view (`frontend/js/views/costs.js`)

Sidebar entry: "Costs" with a coin or chart icon, placed between "Errors" and "Insights".

Layout:

```
+------------------------------------------------------------+
| API Costs                          [Range: 30d v]  [Export]|
+------------------------------------------------------------+
| [card] Today $1.23  | [card] MTD $23.45 | [card] $50 budget |
|                                          47% used (warn)   |
+------------------------------------------------------------+
| [Banner: Budget exceeded — $52.10 of $50.00 MTD]           |  <- only when budget_status='over'
+------------------------------------------------------------+
| Daily spend (last 30 days)                                 |
| +--------------------------------------------------------+ |
| | bar chart: x=date, y=cost_usd                          | |
| +--------------------------------------------------------+ |
+------------------------------------------------------------+
| Breakdown by Model    | Breakdown by Workflow              |
| model | calls | $     | workflow | calls | $               |
| ...   |  ...  | ...   |  ...     |  ...  | ...             |
+------------------------------------------------------------+
| Recent records                                              |
| time | source | provider/model | tokens i/o | cost | wf   |
+------------------------------------------------------------+
| Settings: Budget [____] USD/month  Alert at [80] %  [save]  |
| Show n8n snippet [v]                                        |
+------------------------------------------------------------+
```

Chart implementation: inline SVG bar chart, no chart library. Same approach as the existing timeline widget (no new dependencies, zero build step). Bars are `<rect>` elements scaled to a fixed 240px height. Tooltip on hover shows date + cost + token counts.

Export: `GET /api/costs/records?limit=10000` with `Accept: text/csv` returns a CSV. v1 implements the JSON path; CSV is a thin formatter on the same query.

### WebSocket events consumed

- `cost_recorded` — payload `{id, source, cost_usd, occurred_at}`. Bumps the dashboard widget and prepends the records table on the Costs view.
- `cost_alert` — payload `{level: "warn"|"over", mtd_usd, budget_usd, threshold_pct}`. Drops a toast and sets the persistent banner.

## Budget alert flow

Threshold config persisted in `config.json`:

```json
{
  "costs": {
    "budget_usd": 50.0,
    "alert_threshold_pct": 80,
    "_alert_state": "ok"
  }
}
```

`_alert_state` is the last-broadcast level for hysteresis. It exists in config solely to suppress duplicate alerts. Without it, every recorded call past the threshold would re-fire.

Check logic (`backend/modules/costs/budget.py`):

```python
async def check_and_alert() -> None:
    cfg = load_config().get("costs", {})
    budget = float(cfg.get("budget_usd") or 0)
    if budget <= 0:
        return  # disabled
    threshold_pct = float(cfg.get("alert_threshold_pct") or 80)
    last_state = cfg.get("_alert_state", "ok")

    mtd = await _mtd_total()  # SUM(cost_usd) WHERE occurred_at >= start of month
    pct = (mtd / budget) * 100.0
    state = "over" if pct >= 100 else ("warn" if pct >= threshold_pct else "ok")

    # Only escalate. Don't re-fire on every record. Reset to "ok" only at month boundary
    # (handled implicitly because the MTD query restarts at month start).
    rank = {"ok": 0, "warn": 1, "over": 2}
    if rank[state] > rank[last_state]:
        await manager.broadcast("cost_alert", {
            "level": state, "mtd_usd": mtd, "budget_usd": budget,
            "threshold_pct": threshold_pct,
        })
        await _persist_message(state, mtd, budget)  # writes a 'messages' row
        _save_alert_state(state)
    elif state == "ok" and last_state != "ok":
        # Month rollover — reset state silently.
        _save_alert_state("ok")
```

The `messages` table insert means the alert also appears in the existing notification feed and survives restarts. Source field set to `costs`.

## Module skeleton

```
backend/modules/costs/
    __init__.py        # exports router
    router.py          # FastAPI APIRouter, prefix='/api/costs'
    recorder.py        # record_assistant_call, record_n8n_call, _insert
    pricing.py         # PRICING table, lookup, compute_cost
    budget.py          # check_and_alert, _mtd_total
    n8n_snippet.js     # served verbatim, single-source-of-truth for the docs

frontend/js/views/
    costs.js           # the dedicated Costs view
```

Register in `backend/main.py` alongside the other module routers (auto-discovery already handles this if `__init__.py` exposes `router`).

Register in `frontend/js/app.js` route table and the sidebar config.

## Verification

Unit tests (placed in `backend/tests/test_costs.py`):

1. `test_pricing_anthropic_exact` — `compute_cost("anthropic", "claude-sonnet-4-6", 1_000_000, 1_000_000) == (18.00, "2026-04-28")`.
2. `test_pricing_openrouter_passthrough` — `compute_cost("openrouter", "anthropic/claude-sonnet-4-6", ...)` resolves through to anthropic pricing.
3. `test_pricing_ollama_zero` — `compute_cost("ollama", "llama3:8b", 1_000_000, 1_000_000) == (0.0, "2026-04-28")`.
4. `test_pricing_unknown` — unknown pair returns `(0.0, version)` and logs once.
5. `test_record_assistant_skips_zero_usage` — recorder returns `None` for `result={"error": "..."}`.
6. `test_ingest_requires_token` — `POST /api/costs/ingest` without `Authorization` returns 401.
7. `test_ingest_inserts_row` — valid POST inserts a row and returns id+cost.
8. `test_summary_aggregates` — seed three rows, assert `mtd_usd` and `top_workflows` ordering.
9. `test_budget_alert_fires_once` — seed rows past threshold, call `check_and_alert` twice, assert broadcast called exactly once.
10. `test_budget_alert_disabled_when_zero` — `budget_usd=0`, no broadcast ever.

Integration smoke (manual after deploy):
- Send a real `/api/assistant/chat` to anthropic, verify a row lands in `api_costs` with non-zero cost.
- Curl `/api/costs/ingest` with the token, verify row + WebSocket event in browser devtools.
- Set `budget_usd: 0.0001`, send another chat, verify the toast and banner.

## Migration path

This is a green-field feature. No existing data to migrate. Rollout steps:

1. Land schema migration (additive, idempotent).
2. Land backend module + auto-capture hook. No frontend yet, so the data accumulates silently.
3. Land Costs view + dashboard widget.
4. Document n8n snippet in `README.md` and the Costs view itself.
5. Beta testers get the feature on next deploy. No action required for assistant cost capture; n8n cost capture is opt-in per workflow.

Rollback: revert the assistant router edit (one try/except block); leave the table in place, harmless.

## Files agd-builder will touch

- `backend/database.py` — append migration block to `_migrate()`.
- `backend/modules/costs/__init__.py` — new.
- `backend/modules/costs/router.py` — new.
- `backend/modules/costs/recorder.py` — new.
- `backend/modules/costs/pricing.py` — new.
- `backend/modules/costs/budget.py` — new.
- `backend/modules/costs/n8n_snippet.js` — new.
- `backend/modules/assistant/router.py` — insert auto-capture block after `providers.chat()` call (around line 161).
- `frontend/js/views/dashboard.js` — register `costs` widget in `WIDGETS` and `DEFAULT_LAYOUT`.
- `frontend/js/views/costs.js` — new.
- `frontend/js/app.js` — add Costs route + sidebar entry.
- `backend/tests/test_costs.py` — new.
- `CHANGELOG.md` — entry.
- `README.md` — short user-facing section linking to the n8n snippet.

## Out of scope (explicit, do not build)

- Live OpenRouter pricing fetch.
- Execution scraping fallback.
- Per-tenant pricing overrides.
- Multi-currency.
- Forecasting / linear extrapolation.
- Cost attribution to specific Pydantic agents (handled by D1 + D6 spec, not here).
- Email/Slack alerting (the WebSocket toast + persisted `messages` row is the v1 surface).

## Open follow-ups (deferred, not v1)

- D6 unified runs view will join on `api_costs` to show per-run cost. The `execution_id` column is already in place for that.
- C4 guardrail "cost guard" will read this same table to enforce per-run budgets at agent kill-switch granularity.
- Pricing refresh process: write a doc-only spec when prices first drift between releases.
