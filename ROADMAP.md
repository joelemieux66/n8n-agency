# Roadmap

The vision: the professional management platform for automation operators, the Datto RMM of n8n and LangChain agentic workflows.

If you run n8n across teams, environments or clusters, this is your control plane. If you're n8n, this is the tool your platform teams have been asking for.

---

## Released: v0.1.0

- [x] Multi-instance n8n management (encrypted API key storage, instance switching)
- [x] Real-time error tracking via WebSocket
- [x] Workflow management (list, activate/deactivate, trigger, import, export)
- [x] Execution history with error detail expansion + inline AI analysis
- [x] AI Assistant, OpenRouter (11 models) + Ollama + 8 n8n function-calling tools
- [x] MCP server integration, connect external tools, scope to instances
- [x] Code Lab, Monaco editor, n8n autocompletions, 7 templates, AI generation, send to n8n
- [x] Secrets store, encrypted `$VAR` references
- [x] Backup & restore, instance-routed import/export
- [x] Dashboard user management + n8n user management
- [x] 4 themes (Dark, Light, Cyberpunk, Minimal) + custom theme support
- [x] Music player, Spotify, YouTube, SoundCloud, Apple Music, Tidal + service launchers
- [x] AI knowledge files (upload docs, 20 MB cap) + custom instructions
- [x] Spotify API integration (OAuth, playback control, search, playlists)
- [x] Docker deployment + setup wizard

---

## Shipped since v0.1.0

State on 2026-11-22, branch `cluster/2026-11-21`. Dates are the day the work landed; the CHANGELOG has the detail.

- [x] **Workflow promotion** (2026-07-13, `n8n_promote`): dev to staging to prod with a credential-mapping preflight; unmapped credentials block activation *(replaces n8n Enterprise environments)*
- [x] **Postgres-only storage** with numbered migrations (000 to 022)
- [x] **Workspaces** (2026-09-07) as a view scope, then owned by an organization and stored in Postgres (2026-10-28)
- [x] **Docker bundles and Kubernetes releases** (2026-09-07 onward): deploy or adopt n8n through the official Helm chart, per-role health
- [x] **Enterprise n8n lane** (2026-09-20): capability record per instance, owner-session transport, mint-on-behalf keys, External Secrets, workspace to project mapping, OIDC, SAML and MFA on the instance, log streaming ingest
- [x] **Enterprise stack packages** (2026-09-20): `deploy/enterprise-stack` (Docker Compose) and `deploy/enterprise-stack-k8s` (Helm) stand up licensed n8n in queue mode with runners, Postgres, Redis, Infisical, an OTel collector and n8n Agency, then bootstrap them
- [x] **Observe** (2026-06-26 onward): OTLP receiver, per-execution traces, silent-failure detection, trace backfill from execution history
- [x] **LLM Cost** (2026-09-25): provider spend sources, quotas and burn, price book. Model life cycle (2026-10-01). Spend per instance, sources linked to instances, billed against read spend, local models, scheduled pull for instances without traces (2026-11-22)
- [x] **Scheduled workflow backups** (2026-09-27) with retention and S3-compatible storage
- [x] **Reliability, consumption meter, alert routing, feature profiles** (2026-09-28): workflows judged against their own history; executions against an allowance; incidents with owners routed to Slack, Discord or a signed webhook; five profiles that decide which surfaces an installation shows
- [x] **Insights**: success rates, busiest workflows, error trends *(replaces n8n Enterprise analytics for Community instances)*
- [x] **n8n AI Assistant sandbox** (2026-10-03): sandbox service and web search as bundle members
- [x] **n8n brand** (2026-10-09): the product is n8n Agency on the October 2026 n8n brand
- [x] **Workers and queues**, phase 1 (2026-10-15): queue depth, worker readiness and Redis health per queue-mode instance, `backlog` and `starved` alerts. Kubernetes worker pods, pool size over time, 5 s sampling, restarts and age per worker, Overview widget (2026-11-21 and 2026-11-22)
- [x] **Sign-in and tenancy** (2026-10-24 to 2026-10-28, spec `docs/specs/2026-10-24-login-and-auth.md`): `edge`, `local` and `cloud` modes; accounts, sessions, invites; OIDC and SAML per organization with verified domains; TOTP MFA; several organizations per user; plans; workspaces per organization as the tenant boundary; API keys with scopes; per-organization ingest tokens
- [x] **Fleet view** (2026-11-22): Health, Errors, Load, Spend and Models across every instance
- [x] **Infisical to n8n credential push** (2026-11-22)
- [x] **Public API v1** (`/api/v1`, `X-API-Key`): instances, workflows, executions, errors, workflow trigger, agents and runs, a summary endpoint for Home Assistant

---

## Next

Open work with a spec or a recorded gap.

- [ ] **Billing**: spec drafted 2026-10-29 (`docs/specs/2026-10-29-billing.md`), decisions open, nothing built. Plans exist as entitlements only
- [ ] **Workers and queues, phases 2 and 3**: per-worker running jobs, concurrency and version from n8n's licensed workers view (needs a push-channel reader). Measured latency per Kubernetes worker pod is specified and held (`docs/specs/2026-11-22-k8s-worker-health-ping.md`)
- [ ] **LLM spend**: budgets per workspace; a response size cap and a per-instance switch for the scheduled pull (`docs/specs/2026-11-22-llm-spend-per-instance.md`)
- [ ] **Workspace project mapping**: promotion that keeps the target project; reads filtered by the mapped project when a workspace is active
- [ ] **Identity on licensed n8n**: LDAP configuration and role-mapping rules (2.38+ API)
- [ ] **Log streaming**: outbound export to Slack or syslog
- [ ] **Notification channels**: email and PagerDuty next to Slack, Discord and webhook
- [ ] **Tenant Portal**: a scoped page for a team or tenant with their workflow status, error counts and execution history
- [ ] **Health Monitoring**: configurable endpoint polling per instance, uptime history, SLA dashboards. Per-role readiness and the Fleet view exist; scheduled probes do not
- [ ] **Workflow Version History**: snapshot on every change, diff viewer, one-click restore *(extends n8n's limited history)*
- [ ] **Security Audit**: scan instances for missing error handlers, unused credentials, unencrypted HTTP nodes, weak auth, exposed webhooks
- [ ] **Licence keys**: this build ships an open licence. Signed keys and tier enforcement are an upstream item

---

## v0.3: LangChain & Agentic Workflow Management

n8n is building agentic features. LangChain is building execution infrastructure. Neither has a professional management layer. This is the moat.

- [ ] **LangChain Run Monitoring**: connect LangSmith or direct LangChain callbacks; surface agent runs, tool calls, chain latency, token costs in the same dashboard as your n8n workflows
- [ ] **Agent Health Dashboard**: uptime, avg run time, tool call success rates, cost per run, per agent, per tenant
- [ ] **Agentic Error Feed**: real-time push for agent failures and tool timeouts alongside n8n errors
- [ ] **Cross-Platform Execution View**: unified timeline of n8n workflow runs AND LangChain agent runs, correlated by time and trigger
- [ ] **Cost Tracking (LangChain extension)**: extend LLM Cost to cover LangChain agent runs and LangSmith-sourced token data; per-tenant rollups and trend charts
- [ ] **LangChain Code Lab**: generate and edit LangChain chains and agents with Monaco + AI, deploy via n8n HTTP node or direct webhook

---

## v1.0: Enterprise Platform

- [ ] **White-label**: custom logo, colors, domain, deploy under your own brand for the teams you serve
- [ ] **Request Portal**: tenants submit workflow requests from the portal, visible in the operator queue
- [ ] **Git Integration**: export and import workflows to Git repos, branch-based environment management *(replaces n8n Enterprise source control)*
- [ ] **Audit Log**: full operator action history, exportable per tenant. Today the audit sink is a logger (`agd.audit`), not a queryable table
- [ ] **Billing Integration**: track billable workflow runs per tenant, export to invoicing

---

## Operating at scale: what self-hosted fleets run into (added 2026-10-03)

Patterns that recur once an organisation runs n8n as a platform rather than a tool: several instances, many teams, projects as the unit of ownership, and production change control. Core n8n addresses some of these slowly; a management plane answers most of them now. Ordered by how often the pattern recurs, then by how much of it n8n Agency already has.

- [ ] **Assistant model gateway**. Teams under data-sovereignty or procurement rules cannot point the n8n Assistant or the AI nodes at a public provider; they need their own gateway (Azure OpenAI and Foundry, Bedrock, Databricks, LiteLLM-class facades, open-source models) with custom headers. n8n reads `N8N_INSTANCE_AI_MODEL`, `N8N_INSTANCE_AI_MODEL_URL`, `N8N_INSTANCE_AI_MODEL_API_KEY` and `N8N_INSTANCE_AI_GATEWAY_API_KEY`, which is enough to aim it at a gateway n8n Agency runs. Build: a `gateway` bundle member next to `sandbox-api` and `searxng` (provider adapters, per-instance headers, keys from the store), `ai_model` pointing at it, the Vault egress proxy already injecting provider auth, and LLM Cost reading the gateway's usage. Standalone tile for instances n8n Agency does not run, same as the sandbox tile. Direct continuation of the 2026-10-03 sandbox work.
- [ ] **Deployment safety net**. Blue/green with a deactivated mode, start without activating workflows, rollback after a failed schema migration, graceful shutdown that waits for in-flight executions, maintenance windows. n8n Agency owns the deployer for Docker bundles and Helm releases, so this is ours: pre-upgrade database snapshot and image pin with one-click rollback when the new main never turns healthy; drain mode (stop accepting webhooks at the proxy, scale workers to zero, wait for running executions, then recreate); cutover deploy that brings the new bundle or release up with every workflow deactivated, runs the health roles and probes, then flips activation and the proxy in one step; scheduled maintenance windows on the backups scheduler. Pairs with the reliability detectors so the dip during a window is not a finding.
- [ ] **Project-scoped promotion, git and reviews**. One instance, one repo, one branch is the most common structural limit. n8n Agency already maps a workspace to a project per instance and promotes with a credential-mapping preflight. Build: promotion scoped to the mapped project and to tags; schedule triggers that stay active through promotion; per-project git export to a separate repo or branch with the Git Integration item above; promotion guardrails as pluggable checks (required guardrail node on AI workflows, deprecated nodes, revoked credentials) with the result shown before the write; cross-instance review that opens a PR. Makes the project a real boundary without a core n8n change.
- [ ] **Quotas and budget alerting per project and per workflow**. Limits exist per user in n8n, not per project, and nothing alerts. The consumption meter already pools executions per fleet, workspace or instance with burn rate and projected run-out, and alert routing already delivers. Build: project and per-workflow allowances, soft alerts through the existing destinations, hard enforcement by deactivating the workflow over the API when a daily cap is hit with a re-enable at window reset, and an agent-cost line on the same meter from LLM Cost.
- [ ] **Cross-instance insights with project-scoped views and native reports**. Multi-instance operators have no single pane and project owners cannot see their own metrics; the common workaround is scraping the Insights API into a metrics stack by hand. Fleet Health and the consumption meter are the start. Build: an executions and users rollup across instances with per-project breakdown by the workspace mapping, a scheduled report (PDF and CSV to a destination) per workspace, read access through the public API v1 for FinOps tooling, and an Assistant tool that answers analytics questions over it.
- [ ] **Credential and access governance audit**. n8n's RBAC stops at the project and n8n Agency cannot change that, but it can see everything. Extend Security Audit with: credential inventory per instance (owner, projects, workflows that use it, last used), orphaned credentials and workflows when an owner leaves (offboarding report with reassignment, the gap behind every SCIM request until SCIM lands), revoked or deprecated credentials and nodes still wired into active workflows, webhooks with auth `none`, AI workflows without a guardrail node, variables that look like secrets, external-vault coverage (credentials not on `$secrets.*` where policy says all must be). Findings route through alerts.
- [ ] **Synthetic end-to-end health probe and key expiry alerts**. Prove webhook processor, main, worker and Postgres are all alive without consuming a production execution: n8n Agency already runs one-shot probe containers on the bundle network after deploy; add a scheduled probe workflow that n8n Agency installs (like the error handler) and calls on an interval, counted and excluded by the reliability detectors. Alert ahead of API key expiry for the keys n8n Agency minted, and show the instance UUID on the instance card.
- [ ] **Observability export and retention controls**. Agent-level traces with redaction, operator-controlled retention and export over OpenTelemetry or log streaming, metrics without a per-tenant sidecar, concurrency and data-table sizing metrics, execution retention decoupled from pruning. Observe already receives OTLP and prices AI node runs. Build: OTLP re-export and a Datadog destination, retention and redaction policy per workspace on `otel_spans`, concurrency gauges from the executions poller, and an archive tier that keeps execution records after n8n prunes them.
- [ ] **Workflow catalog and reusability metrics**. Discover reusable workflows and connectors across teams, node and integration usage counts, a reusability number for an architecture board, and "value versus noise" (triggers that never produce anything). The workflow-auditor already walks raw workflow JSON across instances. Build: a cross-instance catalog with node and credential inventory, duplicate and near-duplicate detection, and a value score from execution outcomes feeding the reports above.
- [ ] **Secrets bridges for providers n8n lacks**. Bitwarden, Kubernetes Secrets, CyberArk, workload identity. Core adds providers slowly; the credential mirror already writes n8n credentials from the n8n Agency store. Build: pull-side connectors into the store, mirrored into instances that lack the provider, with rotation detection.

Reinforced, not new: multi-tenancy and per-tenant instances is covered by organizations and workspaces (shipped 2026-10-28) and the instance-per-tenant fleet n8n Agency already manages; white-label for OEM is the v1.0 item. Out of scope here: RPA, desktop and PowerShell execution, native vector store, usage-based billing.

---

## Future

- [ ] **Config Drift Detection**: watch environment-specific config embedded in workflows (infrastructure context blocks, allow-lists, host inventories, threshold/routing tables) for *staleness*, not just edits. Mark a node or a delimited block as drift-tracked, snapshot a baseline, and periodically diff it against a source of truth (declared inventory, an infra MCP, or an LLM semantic check) to catch config that should have changed and didn't. Surfaces a drift report + a proposed update behind a human gate, then writes the corrected node back to n8n. Pairs with **Security Audit** (structural issues) as its semantic/staleness counterpart. Dogfood on the personal localhost:3000 instance first (real test case: a Wazuh analyzer Config node that drifted significantly over time), then graduate to public. Spec: `docs/specs/2026-06-28-config-drift-detection.md`
- [ ] **n8n community node set**: installable n8n nodes that report errors, look up secrets, and send dashboard notifications
- [ ] **Workflow diff viewer**: visual side-by-side comparison of workflow versions
- [ ] **Make.com + Zapier connectors**: management layer for other automation platforms under the same operator view
- [ ] **Mobile alerts**: push notifications via Pushover/ntfy for critical workflow failures
- [ ] **Task-specific LLM routing**: assign different provider+model per task (chat assistant, code generation, workflow analysis, error triage) with automatic fallback chain. Lets operators use cheap models for bulk tasks and premium models for reasoning-heavy ones. Routing rules live in config and reference keys by `$VAR` ref from Secrets Store.
- [ ] **Credential abstraction (n8n-style)**: treat every sensitive external connection as a typed Credential: `{type: "llm" | "n8n" | "mcp_auth" | "webhook", provider, fields, key_refs}`. Unifies LLM keys, n8n instance auth, MCP server auth, and webhook secrets under one reusable object. Sits on top of the existing Secrets Store, a credential is "a schema + one or more `$VAR` refs." Enables the routing feature above to reference named credentials instead of raw config.
- [ ] **Home Assistant integration** (the summary endpoint exists at `/api/v1/ha/summary`; the component does not): HACS-installable custom component that exposes your n8n instances as HA entities: per-instance sensors (workflow count, active error count, last execution time, instance health), and a custom Lovelace card for a beautiful at-a-glance status board. The self-hoster overlap between n8n and HA users is massive, same person, same homelab rack. **Bidirectional automation bridge:** wire HA automations to n8n Agency events and vice versa. Examples: desk light flashes red when a workflow fails, a physical Zigbee button on your desk triggers a workflow, a wall-mounted tablet becomes your ambient automation ops center. Dashboard buttons to launch any workflow directly, status tiles per tenant, real-time error feed as HA notifications.

---

## Why This Matters

**For operators:** n8n's Enterprise tier is priced for large organisations, and External Secrets, source control, Log Streaming, Insights and environments sit behind it. This platform is the control plane over those features for teams that hold the licence, supplies the Community path (promotion, insights, credential mirror) for teams that do not, and adds the fleet operations and tenancy that n8n itself does not offer.

**For the market:** There is no professional management layer for automation infrastructure. RMM tools manage endpoints. DevOps platforms manage code. Nobody manages workflows and agents at the operator level. That's the gap.

---

## Pricing

Upstream tier table for reference. This Enterprise build ships an open licence: every feature is on and nothing below gates anything.

| | Free | Pro | Business |
|---|---|---|---|
| Monthly | $0 | $10 | $99 |
| Annual |, | $7/mo ($84/yr) | $69/mo ($828/yr) |
| Instances | 2 | Unlimited | Unlimited |
| AI Assistant | ✅ | ✅ | ✅ |
| Code Lab | ❌ | ✅ | ✅ |
| MCP Servers | ❌ | ✅ | ✅ |
| Insights + Analytics | ❌ | ✅ | ✅ |
| Workflow Promotion | ❌ | ✅ | ✅ |
| Version History | ❌ | ✅ | ✅ |
| Scheduled Backups | ❌ | ✅ | ✅ |
| Health Monitoring | ❌ | ✅ | ✅ |
| Security Audit | ❌ | ✅ | ✅ |
| Organizations | ❌ | ❌ | ✅ |
| Tenant Portal | ❌ | ❌ | ✅ |
| White-label | ❌ | ❌ | ✅ |
| External Secrets | ❌ | ❌ | ✅ |
| Git Integration | ❌ | ❌ | ✅ |
| Log Streaming | ❌ | ❌ | ✅ |
| SAML / LDAP | ❌ | ❌ | ✅ |
| Billing Integration | ❌ | ❌ | ✅ |

---

Feature request? [Open an issue](https://github.com/joelemieux66/n8n-agency/issues), we read everything.
