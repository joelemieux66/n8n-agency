Last updated: 2026-11-22

# Fleet

Fleet (sidebar, named Fleet Health before 2026-11-22) shows workflow health, errors, queue load, model spend and model life cycle across every n8n instance in the current workspace. It has five tabs: Health, Errors, Load, Spend, Models. Each tab loads when opened. **Refresh** reloads the open tab. Nothing refreshes on a timer.

The view is read-only, with one exception: **mark local** on the Spend tab writes a price override.

## What each tab needs

| Tab | Needs | Without it |
|---|---|---|
| Health | At least one instance with a working URL and API key | "No instances configured" |
| Errors | The global error handler installed on the instance (Settings > Error Handler) | An empty list |
| Load | The Workers feature, and an instance in queue mode | "Load is not available", or totals of zero |
| Spend | The LLM Cost and Observe features, and model calls read from the instance | "Model spend is not available" |
| Models | The LLM Cost feature | "Model life cycle is not available" |

Features are switched under Settings > Features (`features-and-profiles.md`).

## Health

`GET /api/n8n/fleet/health` calls every instance in parallel through its n8n public API. One unreachable instance does not fail the tab: its tile shows `unreachable`, `timeout`, `auth` (HTTP 401 or 403) or the HTTP status.

An instance's result is cached for 15 seconds and served for up to 60 seconds while it refreshes. Only a complete result is cached: the workflows call, the executions call and the coverage check all answered. The label next to Refresh shows the age; Refresh asks n8n again.

Top row:

| Tile | Meaning |
|---|---|
| Instances | Reachable over configured |
| Workflows | Active over total, summed across instances |
| Error rate | Failed runs over sampled runs, as a whole percent. Green under 5, amber from 5, red from 20 |
| Runs | Executions sampled |
| Model spend | Shown only when spend data is available. See below |

Each instance tile shows active over total workflows, error rate, recent runs, model spend, a link to open the instance, and up to ten workflows with the most failed runs in the sample.

The sample is small on purpose: the 50 most recent executions per instance (the endpoint accepts `exec_limit` up to 250) and the first 250 workflows. Error rate is a recent-runs figure, not a rate over a time window.

Model spend on a tile, in order of preference:

| Tile reads | Meaning |
|---|---|
| A dollar figure labelled "billed · this month" | A spend source is linked to this instance. The figure is the provider's month-to-date number |
| A dollar figure labelled "spend · 30 d" | No linked source. Tokens times the price book over 30 days. `est` marks a figure priced by n8n Agency |
| `local` | Every call in the window was on a model marked local. No charge |
| `unpriced` | Every call was on a model with no price in the price book (or local). Never shown as $0 |
| `no data` | No model call was read from this instance in the window |

The fleet Model spend tile adds billed month-to-date for linked instances to the 30-day read figure for the rest. The two parts cover different periods; the tile's caption says so.

Below the instances, a **Modules** section lists rows contributed by community modules that declare a fleet-health contribution. Each contributor has a 6 s timeout and shows as unreachable when it fails.

## Errors

The 100 most recent collected errors across all instances in one list, with the count for the last 24 hours. Each row shows the instance, workflow, node, message and time, with a link to the execution in n8n when the ids are known. Rows from silent-failure detection are badged `Silent` (see `observe-and-reliability.md`).

## Load

Queues and worker pools of every queue-mode instance, from the same data as the Workers view (`workers-and-queues.md`). The window dropdown is the shared chart window.

| Tile | Meaning |
|---|---|
| Queue-mode instances | Queue-mode over all instances, and how many run as a single process |
| Workers | Ready over listed worker processes, fleet-wide. Amber when any is not ready |
| Jobs running | Sum of active jobs. When every instance has a configured worker concurrency, also total slots and percent used |
| Jobs waiting | Sum of waiting jobs. Amber above zero |
| Failed | Sum of failed counters, each counted since that instance's main started |

- **Fleet load**: one queue chart and one pool chart with every queue-mode instance added together. Each instance contributes the last value it reported in each time bucket.
- **By instance**: pool readiness, open alerts, waiting, running, slots and percent used, failed, completed. Slots are ready workers times the configured worker concurrency. `--` when no concurrency is configured.
- **Workers**: every worker and webhook process with state, latency, restarts, age and note. Kubernetes rows read "not measured" for latency. Docker rows show `--` for restarts and age.

Single-process instances are named in a line under the tables.

## Spend

Window: last 24 hours, 7, 30 or 90 days. Data is `GET /api/llm-cost/attributed`. The tab shows two kinds of figure side by side:

- **Billed**: what the provider reports for a key linked to an instance (LLM Cost > Sources, `instance_id`). Always month to date here, whatever the window.
- **Read spend**: tokens times the price book, per model call read from each instance. It is not an invoice. Where n8n reports only a token estimate, output on tool-calling turns is undercounted.

Tiles: Billed (and how many instances are linked), Read from executions, Model calls (with unpriced and local counts), Tokens in, Tokens out, Instances with model calls read.

| Table | Rows |
|---|---|
| By instance | Calls, tokens, read spend, billed this month. Instances with no call read are listed as "no data". "no source" means no spend source is linked |
| Billed by source | One row per linked source: today, this week, this month, all time. A total row when an instance has several. A warning when the instance called a provider that no linked source covers, so the billed total is partial |
| By workflow | The models each workflow called with call counts, then calls, tokens and read spend. Capped at 200 workflows |
| By model | Calls, tokens, read spend, and the local toggle |

**mark local** appears on a model with unpriced calls. It stores a price override of zero with the local flag, for the whole install, not per workspace. **not local** removes the override. Both need the operator role. n8n Agency cannot tell a local model from its name, so nothing is marked automatically.

Spend sources, the price book and how tokens are read are covered in `llm-cost.md`.

## Models

Every model the workflows configure or call, checked against provider retirement dates. Data is `GET /api/llm-cost/lifecycle`. The header shows the last scan time and how many instances it covered.

| Tile | Meaning |
|---|---|
| Workflows at risk | Workflows on a model that is retired or retires within the warning window (90 days by default) |
| Retired, still in use | Models past retirement that a workflow still references |
| Deprecated | Models with an announced date |
| Models in use | Total, with active and unknown counts |
| Untracked | Model references with no life cycle data |

- **Workflows at risk**: soonest retirement first. Workflow, instance and nodes, model and platform, status, retirement date, the replacement to move to, calls in 30 days, and a link to open the workflow in n8n.
- **Models needing action**: the same models, one row each, with the workflow count and the provider's notice.

Overrides and the untracked list are edited in LLM Cost > Models, linked from the tab.

## Limits

- Scoped to the workspace switcher. There is no cross-workspace view.
- Health reads a sample, not history: no trend, no time window.
- No per-client access or audit layer on this view beyond workspace scope and roles.
- CPU and memory per worker are not read.
- Billed spend needs a source linked to the instance. Without one, the instance shows read spend only.
- The Agent Fleet models card (`frontend/js/components/fleet-models.js`) is a different feature: it sets the provider and model for managed agents on the AI settings page and is not part of this view.
