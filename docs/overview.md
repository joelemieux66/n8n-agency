Last updated: 2026-11-24

# Overview

n8n Agency is the control plane for licensed n8n fleets and the agents around them. It is the private Enterprise line of AgeniusDesk: Postgres-only, it drives n8n's own licensed features when an instance has them and supplies the equivalent when it does not, and it ships the packages that build the entire platform, not just the dashboard.

Once a team runs n8n across environments, tenants or clusters, the questions move up a level: which instance is broken, is the queue keeping up, what do the models cost and who pays, who owns which project, where do the secrets come from, how does a workflow get from dev to prod, and how does the whole stack get stood up again next quarter. n8n Agency answers those from one console.

## Fleet operations

- **Fleet** ([fleet.md](fleet.md)): every instance on one page. Health tiles (active workflows, error rate, recent runs, model spend), Errors, Load (queue and worker totals across instances), Spend and Models.
- **Workers** ([workers-and-queues.md](workers-and-queues.md)): queue depth, worker pool size over time, readiness, restarts and age per worker, Redis health, for queue-mode instances on Docker or Kubernetes. Sampled every 5 s by default.
- **Observe, Reliability, Alerts** ([observe-and-reliability.md](observe-and-reliability.md)): an OTLP receiver for n8n traces, silent-failure detection, workflows judged against their own history, and failure incidents routed to Slack, Discord or a signed webhook.
- **LLM Cost** ([llm-cost.md](llm-cost.md)): billed spend from provider keys linked to the instance they pay for, next to spend read from executions; quotas, burn, a price book, local models, model life cycle.
- **Workflows**: list, activate, trigger, import, export, execution history, promotion from dev to staging to prod gated on a credential-mapping preflight, scheduled workflow backups.
- **Templates**: publish a workflow once as a versioned template, roll it out to many instances and groups with per-customer values and credentials, and see every copy's drift from the template (diffs, Workflows pills, Overview tile, alerts). See `templates.md`.
- **Insights and consumption**: success rates, busiest workflows, error trends, successful executions against an allowance.
- **Containers and clusters**: deploy or adopt n8n on Docker hosts and on registered Kubernetes clusters through the official n8n Helm chart.

Which of these an installation shows is set by a feature profile ([features-and-profiles.md](features-and-profiles.md)).

## Enterprise n8n, driven natively

Each connected instance carries a capability record: edition, plan, SSO state, which licensed REST endpoints answer, and the scopes of the key n8n Agency holds (`backend/n8n_capabilities.py`). Modules read that record and take the licensed path or the Community path per instance.

On a licensed instance, n8n Agency logs in with the stored owner credentials over a session transport (`backend/n8n_session.py`) and mints its own scoped API key, because n8n freezes a key's scopes at mint time (`backend/n8n_keys.py`). From there it configures External Secrets provider connections, links or creates the n8n team project behind a workspace, and turns on OIDC, SAML, MFA and log streaming from the dashboard.

On a Community instance, n8n Agency supplies the equivalent from its own side: execution polling instead of push events, its own insights, its own workflow promotion, and a credential mirror that writes secrets from the local store or from Infisical into the instance as n8n credentials.

An n8n Cloud instance connects with an API key. Cloud exports no traces, so model usage is read from execution history on a schedule when the instance is named in `AGD_LLM_PULL_INSTANCES`.

## Sign-in and tenancy

`AGD_AUTH_MODE` selects `edge` (a trusted proxy or the admin bearer, no accounts; the default), or `local` (accounts, password login, invites). A third mode, `cloud` (signup, social sign-in, several organizations per user), is not supported in this release and refuses to start. Organizations own workspaces; a workspace is a named set of instances and the unit a member's role is scoped to. OIDC and SAML single sign-on, TOTP MFA, API keys with scopes and per-organization ingest tokens are per organization. Details: [sign-in.md](sign-in.md).

## The whole platform, packaged

Two packages stand up licensed n8n in queue mode with Postgres, Redis, Infisical, an OpenTelemetry collector and n8n Agency, then bootstrap the owner account, register the instance with a scoped key, and turn on push events, the vault connection and a workspace project:

- `deploy/enterprise-stack/`: Docker Compose, one host
- `deploy/enterprise-stack-k8s/`: Helm, the platform chart in this repo plus the official n8n chart

`deploy/local-podman/` is the development shape: n8n Agency, a collector and Jaeger on a workstation beside an existing n8n.

## Agents

A managed LangGraph agent fleet runs over the connected instances (error triage, health reporting, remediation, incident response) with human-in-the-loop approval gates. An AI assistant chats with context pulled from workflows, executions and errors, against Anthropic, OpenAI, OpenRouter or Ollama. Code Lab edits n8n Code node JavaScript and Python with autocompletions and send-to-n8n. Agents get credentials from a broker sidecar, never from config files.

## Storage

PostgreSQL is the only datastore; there is no SQLite path (`backend/db.py`, an asyncpg pool). Numbered SQL migrations under `backend/migrations/` (000 to 032) apply in order and are tracked in `schema_migrations`. Accounts, organizations, workspaces, errors, events, traces, queue samples and spend live there. Since 2026-11-24 so do the instance list, the operator secrets store and the remaining settings (one row per record, migration 026); their secret values are Fernet-encrypted with `SECRET_KEY`, or with the key in `data/.secret_key` when that is unset. Table by table: [database-schema.md](database-schema.md).
