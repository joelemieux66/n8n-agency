# Fleet simulator

Hundreds of n8n instances, faked, for demos and for testing the dashboard at fleet scale. One small container answers as up to 2000 separate n8n instances. The dashboard registers them as ordinary instances and treats them like any other: templates roll out to them, drift is checked, fleet health probes them, and rollback works. Nothing in the dashboard knows they are simulated beyond a label.

Real instances are left alone. In the [templates demo](demo-templates.md), tenant-1 to tenant-5 stay real; the simulator adds the next thousand customers around them.

## Start

From the project folder, with the dashboard running:

```bash
scripts/fleet-sim.sh up 1000
```

```bash
scripts/fleet-sim.sh seed
```

`up` starts the `fleet-sim` container the first time and registers `sim-0001` to `sim-1000`. Each one gets a made-up customer name ("SIM 0042 · Harborbay Foods") and its own placeholder credential, "<Customer> CRM key". Registration writes every instance in one transaction, without the connection test, error-handler install and capability probe that adding an instance by hand runs. A thousand take under ten seconds.

`seed` rolls the demo template **Customer onboarding** out to every simulated instance that does not have it yet. Each copy gets its own customer values (`crm_url`, `region`) and its own credential, and is activated. A thousand take about a minute. The template must exist first: run `scripts/demo-templates.sh reset --staged` once if it does not.

## Commands

| Command | What it does |
|---|---|
| `up N` | Register `sim-0001` to `sim-N` (1 to 2000). Existing ones are kept, so `up 100` then `up 1000` adds 900. |
| `seed` | Roll the demo template out to every unlinked simulated instance, with values and credentials, active. |
| `drift P` | Hand-edit P percent (0 to 100, default 3; at least one copy when P is above 0) of the simulated copies, the way a customer admin would in n8n. The edits rotate between the welcome message, the CRM request timeout and the webhook path. The copies are re-checked at once, so the dashboard shows them as changed. |
| `chaos D S` | Make D simulated instances unreachable (they answer 503) and S slow (each request takes 1.5 to 3.5 seconds more). These are counts, not percentages, and together at most the number of simulated instances. `chaos 0 0` heals them all. Any instance the simulator could not update is listed. |
| `status` | Counts: instances registered, simulator modes, and template copies by sync status. |
| `down` | Remove every simulated instance with its template links, alerts, group and workspace, and clear the simulator. Real instances are untouched. |

Run each as `scripts/fleet-sim.sh <command>`. The driver runs inside the dashboard container through `docker compose exec`, so it needs no rebuild and uses the dashboard's own code.

## What you see in the dashboard

- **Workspace "Simulated fleet".** Every simulated instance is in it. Switch the sidebar scope to it to see only the simulated fleet, or to Default for only the real instances.
- **Template group "Simulated fleet".** Pick it in the rollout wizard to target every simulated instance at once. The simulator only updates or deletes the group it created (marked by its description); if you already have a group of that name, `up` stops and asks you to rename it.
- **SIM label.** Names start with "SIM", the record carries `simulated: true` (also returned by `GET /api/n8n/instances`), and Settings › Instances shows a SIM pill and a "Simulated" filter.
- **Activity.** Each active copy has synthetic executions, 8 to 60 a day with up to 5% failing. They are stable within an hour, so Fleet health and the error rate look like a live fleet and don't jump between refreshes.

Long lists switch to a search box, a status filter and pages of about 50 once they pass a dozen rows. This applies to the Templates copies table, the rollout wizard (instances, customer values, credentials, preflight, progress), the sidebar instance switcher, the Overview instance cards, Settings › Instances and Fleet health. With five instances these lists look the same as before.

### Customer values by CSV

In the rollout wizard, **Export CSV** downloads one row per selected instance: `instance_id`, `instance`, then one column per parameter key, with the saved values filled in. **Import CSV** reads the same shape back. Rows are matched by `instance_id`, or by instance name when there is no id. A row for an instance that is not selected yet selects it. Unknown rows and columns are reported, not guessed. A cell that could start a spreadsheet formula is written with a leading `'`, which import removes.

## A demo at scale

1. `up 1000` and `seed`. Open Templates › Customer onboarding: "1004 copies: 1004 in sync".
2. `drift 3`. Refresh: 30 copies have local changes. Filter the copies table to **With local changes**, open one diff.
3. Open the rollout wizard, filter instances to **With local changes**, **select matching**, choose **Overwrite**, run preflight, then roll out. The 30 are back in sync in a couple of seconds.
4. `chaos 3 5`. Fleet health lists the unreachable instances first. The Reliability scan skips them and lists them under `unreachable`, and scans the rest.
5. `chaos 0 0`, then `down` when you are done.

## How it works

- `services/fleet-sim/fleet_sim.py` is a FastAPI app. Instance `sim-0001` lives under `http://fleet-sim:5678/i/sim-0001` with its own `X-N8N-API-KEY`. It serves the parts of the n8n Public API the dashboard uses: workflows (create, read, update, delete, activate, tags, cursor paging), credentials, tags, executions, users, projects (a personal project plus two to four team projects per instance, fixed per instance; `projectId` on workflow create, `?projectId=` on list, `PUT /workflows/{id}/transfer`), Data Tables (list, create in a project, get; no rows), variables, audit, `/healthz`, `/healthz/readiness` and Prometheus `/metrics`. It behaves like n8n where the dashboard depends on it:
  - Fields outside `name`, `nodes`, `connections`, `settings`, `staticData` and `pinData` are refused as read-only.
  - An active workflow cannot be deleted (409).
  - Activation fails when a node uses a credential that instance does not have.
  - The credential schema endpoint is missing, as on n8n versions that lack it.

  Each request has 15 to 60 ms of latency (`SIM_LATENCY_MS`). State is SQLite in the `fleet-sim-data` volume.
- `docker-compose.fleet-sim.yml` adds the service to the `agdenterprise` project, using the dashboard image. The port is not published: only containers on the project network reach it. Its `/_sim/*` admin routes have no authentication, so don't publish the port.
- `scripts/fleet_sim.py` is the driver. It writes instances through the dashboard's state store and rolls templates out through `n8n_templates.service`. It creates and archives the workspace through the dashboard's own API on `127.0.0.1:3000`, so the running process sees the change at once.

## Running at a thousand

These came out of running the simulator at 1000 instances. They apply to real fleets too:

- **Fleet health** probes at most 25 instances at a time (`AGD_FLEET_HEALTH_CONCURRENCY`). The n8n read cache holds 4096 entries (`AGD_N8N_CACHE_ENTRIES`, was 512), so a fleet's health roll-up stays cached. Measured at 1000: about 10 s cold, 0.1 s from cache.
- **Template detail** no longer sends each copy's stored baseline and parameter list: 864 KB instead of 2.8 MB at 1000 copies.
- **Instance lookup by id** reads one row instead of parsing the whole instance list.
- **The Reliability scan** skips an instance it cannot read instead of failing the whole scan. It lists that instance under `unreachable` and keeps its findings as they are.
- Health chips in Settings and on the Overview are fetched for the rows on screen only, six at a time.

Other loops also walk every instance: consumption every 15 minutes and the hourly Reliability scan, one instance after another. At 1000 instances a template drift pass finished and the dashboard settled back to idle. The consumption and Reliability loops have not been timed at that size yet.
