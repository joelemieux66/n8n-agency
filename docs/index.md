Last updated: 2026-11-22

# Documentation index

Entry point for every n8n Agency doc. The pages below were checked against the code on branch `cluster/2026-11-21` on 2026-11-22; anything older lives under `archive/`.

## Start here

| Doc | Audience | Purpose |
|---|---|---|
| [`../README.md`](../README.md) | Anyone | What the product is, feature groups, quick start, configuration |
| [`quickstart.md`](quickstart.md) | New operator | From `docker compose up` to the first connected instance |
| [`overview.md`](overview.md) | Evaluator | One page: positioning, feature groups, storage model |

## Operating a fleet

| Doc | Audience | Purpose |
|---|---|---|
| [`fleet.md`](fleet.md) | Operator | The Fleet view: Health, Errors, Load, Spend and Models across every instance |
| [`templates.md`](templates.md) | Operator | Versioned workflow templates rolled out to instances and groups: customer parameters, credentials per copy, templates that call other workflows and use Data Tables, sync status and drift, rollback |
| [`demo-templates.md`](demo-templates.md) | Presenter | A 10-minute templates demo on five tenants, with a reset script |
| [`fleet-simulator.md`](fleet-simulator.md) | Presenter, developer | Up to 2000 simulated n8n instances in one container, for demos and scale testing: register, seed, drift, chaos, teardown |
| [`workers-and-queues.md`](workers-and-queues.md) | Operator | Workers view and Overview widget: sources, samples, thresholds, `backlog` and `starved` alerts |
| [`observe-and-reliability.md`](observe-and-reliability.md) | Operator | OTLP receiver and traces, silent-failure detection, the scheduled pull for instances without traces, Reliability, Alerts |
| [`llm-cost.md`](llm-cost.md) | Operator, finance | Spend sources linked to instances, billed and read spend, price book and overrides, local models |
| [`features-and-profiles.md`](features-and-profiles.md) | Admin | Feature switches and the five profiles |
| [`sign-in.md`](sign-in.md) | Admin | Auth modes, organizations, roles, OIDC and SAML, MFA, API keys, ingest tokens, plans |

## Reference

| Doc | Audience | Purpose |
|---|---|---|
| [`architecture.md`](architecture.md) | Contributor, evaluator | Request lifecycle, module discovery, sign-in and roles, storage, capability record, runtimes, background loops |
| [`modules.md`](modules.md) | Contributor | Every backend module: prefix, auth, storage, key files |
| [`api-reference.md`](api-reference.md) | Integrator | Curated HTTP API by module, auth tier per route, the `X-API-Key` public API |
| [`database-schema.md`](database-schema.md) | Self-hoster, contributor | PostgreSQL tables by migration (000 to 028), the `data/*.json` files |
| [`security.md`](security.md) | Self-hoster, security reviewer | Encryption and keys, sign-in posture per mode, CORS, the Content-Security-Policy and the vendored browser libraries, TLS verify, Infisical hydrate, audit sink, session transport |
| [`integrations-knowledge.md`](integrations-knowledge.md) | Operator, integrator | Knowledge sources, Second Brain search, assistant MCP servers, the dashboard as an MCP server |

## Enterprise n8n

| Doc | Audience | Purpose |
|---|---|---|
| [`n8n-capabilities.md`](n8n-capabilities.md) | Operator, dev | Per-instance capability record (version, plan, licensed features, key scopes), mint-on-behalf keys |
| [`n8n-session-transport.md`](n8n-session-transport.md) | Dev, ops | Owner-session transport to `/rest`, External Secrets providers from the dashboard |
| [`workspace-projects.md`](workspace-projects.md) | Operator | Workspace to n8n team project mapping, members, moves |
| [`n8n-identity.md`](n8n-identity.md) | Admin | OIDC, SAML and MFA enforcement on licensed n8n |
| [`n8n-ai-assistant.md`](n8n-ai-assistant.md) | Operator | n8n's AI Assistant on a deployed instance: the sandbox service and web search |

## Platform packages

| Doc | Audience | Purpose |
|---|---|---|
| [`../deploy/enterprise-stack/README.md`](../deploy/enterprise-stack/README.md) | Ops | Full platform on Docker Compose: n8n queue mode and runners, Postgres, Redis, Infisical, OTel collector, n8n Agency, bootstrap |
| [`../deploy/enterprise-stack-k8s/README.md`](../deploy/enterprise-stack-k8s/README.md) | Ops | Same platform on Kubernetes: platform chart plus the official n8n chart, `install.sh`, bootstrap Job with cluster register and adopt |
| [`../deploy/local-podman/README.md`](../deploy/local-podman/README.md) | Dev | n8n Agency, an OTel collector and Jaeger on a workstation beside an existing n8n |
| [`specs/2026-09-20-enterprise-stack-compose.md`](specs/2026-09-20-enterprise-stack-compose.md) | Ops, dev | Service map, env contract, bootstrap sequence, decisions |
| [`specs/2026-09-20-enterprise-stack-k8s.md`](specs/2026-09-20-enterprise-stack-k8s.md) | Ops, dev | Two-release shape, adoption, production overrides |

## Operations

| Doc | Audience | Purpose |
|---|---|---|
| [`backup-restore.md`](backup-restore.md) | Self-hoster, ops | Data volume plus PostgreSQL, per deployment shape, DR drill |
| [`backups.md`](backups.md) | Operator | Scheduled workflow backups from the dashboard |
| [`upgrading.md`](upgrading.md) | Self-hoster, ops | Version policy, migrations, dashboard and package upgrades, n8n bumps, rollback |
| [`troubleshooting.md`](troubleshooting.md) | Anyone | Postgres, sign-in, TLS, WebSocket, workers, model spend, common failures |
| [`runbooks/`](runbooks/) | Ops | Point tasks: EKS validation, read-only cluster access for Agency |

## Contributor

| Doc | Audience | Purpose |
|---|---|---|
| [`contributing.md`](contributing.md) | Contributor | Layout, dev setup, tests against `agd-test-pg`, lint, conventions, adding a module |
| [`../modules/README.md`](../modules/README.md) | Module author | Bundled and community module contract, the contract version |
| [`../ROADMAP.md`](../ROADMAP.md) | Contributor, evaluator | What shipped, what is next |
| [`../CHANGELOG.md`](../CHANGELOG.md) | Anyone | Change history, Keep a Changelog |
| [`specs/`](specs/) | Contributor | Design specs by date; status in each file's header |
| [`plans/`](plans/) | Contributor | Execution plans and prompts from earlier sprints |
| [`community-templates/`](community-templates/) | Module author | Bundle schema and an example community module |

## Archive

[`archive/`](archive/README.md) holds the LXC 213 deploy runbook, beta tester docs, the retired integration notes, April 2026 audits and sprint notes, and launch content drafts. History only; nothing there describes the current product.
