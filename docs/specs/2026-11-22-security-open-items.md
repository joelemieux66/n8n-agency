# Security open items after the review of 2026-11-22

Status: spec, nothing built. Source: the security review of branch `fix/auth-gaps` on 2026-11-22, the two
upgrade runs on the k3s lab the same day, and the "Known gaps" list in `docs/security.md`.

What the review already fixed is not repeated here (role tiers on `/api/admin`, roles on
`/api/n8n-credentials`, the dashboard MCP gate, the events ingest path, attribute escaping in the sidebar,
install-only mirror and MCP, health checks on `/api/auth/state`).

## Order of work

| # | Item | Severity | Size | Changes behaviour for |
|---|---|---|---|---|
| 1 | Edge mode trusts a client-set identity header | High where the host is reachable | S | edge-mode installs |
| 2 | Credential mirror: instance is not checked against the workspace | High in accounts mode | S | local and cloud |
| 3 | Credential mirror: `env` and `path` are caller-chosen | Medium | S | installs with Infisical |
| 4 | Routers with no role dependency | Medium, not audited route by route | M | local and cloud |
| 5 | Webhook ingest is open when `AGD_WEBHOOK_TOKEN` is unset | Medium | S | stack packages |
| 6 | `AGD_TLS_VERIFY=false` in both stack packages | Medium | M | stack packages |
| 7 | Kubernetes install copies the whole kubeconfig | Medium | S | Kubernetes package |
| 8 | No Content-Security-Policy | Low to medium | M | all |
| 9 | Hygiene: defaults and names that belong to one lab | Low | S | repo |

Items 1 to 3 are one pull request each and come first. Item 4 starts with an audit, then one pull request.

## 1. Edge mode trusts a client-set identity header

**Today.** In edge mode `backend/roles.py` (`resolve_role`) takes the identity from `X-Forwarded-User` or the
Cloudflare Access header and grants operator, or admin when the address is in `AGD_EDGE_ADMINS`. Nothing proves
the header came from the proxy. Both stack packages forward client headers unchanged. Measured on the k3s lab
on 2026-11-22: a request through the ingress with a client-set `X-Forwarded-User` got 200 on `/api/admin/env`.
That install is on local accounts since the same day, where the header is ignored (401).

**Change.**
- New setting `AGD_EDGE_SHARED_SECRET`. When set, an edge identity counts only if the request also carries
  `X-AGD-Edge-Auth` equal to it (constant-time compare). The proxy adds it; a client cannot know it.
- The Compose Caddyfile and the chart's Ingress strip inbound `X-Forwarded-User`, `Cf-Access-*` and
  `X-AGD-Edge-Auth` before setting their own. The chart gets a Traefik middleware for it.
- When the setting is empty and `AGD_REQUIRE_AUTH` is on, startup logs one warning that edge headers are
  unverified. No refusal: existing installs keep working.
- `docs/security.md` and both package READMEs say local accounts is the default recommendation for a host that
  more than one network can reach.

**Accept when.** With the secret set: header alone is 401; header plus the right secret is 200; a wrong secret is
401. With it unset: behaviour as today plus the warning. A test per case in `tests/test_auth_gaps.py`.

## 2. Credential mirror: instance is not checked against the workspace

**Today.** `backend/modules/n8n_credentials/router.py` resolves the caller's role for the requested workspace
(`require_role`) and then loads the instance by id (`_instance_by_id`) from the whole install. An operator of one
workspace can read mappings of, mirror to, and unlink from an instance that belongs to another workspace of the
same organization.

**Change.** One helper, used by all five routes: load the instance, then require that it is in the caller's
scope (`backend.workspaces.scope_filter(current_workspace)`, the same filter `n8n_promote` uses). Out of scope
answers 404, the same as an unknown id, so the route does not confirm that the instance exists.

**Accept when.** Two workspaces, one instance each, one operator per workspace: each gets 200 on their own
instance and 404 on the other for `mappings`, `mapped`, `refresh-schemas`, `mirror` and delete. Edge mode is
unchanged (one workspace scope).

## 3. Credential mirror: `env` and `path` are caller-chosen

**Today.** A mirror item with `source: "infisical"` carries `env` and `path` (`MirrorItem`, used by
`_resolve_infisical`). The server reads whatever the machine identity can read, so an operator can pull a secret
from an environment or folder the install was not configured for (`INFISICAL_ENV`, `INFISICAL_PATH`).

**Change.** The request may name `env` only if it equals `INFISICAL_ENV`, and `path` only if it is
`INFISICAL_PATH` or below it. Path is normalised first (no `..`, single slashes). Anything else is 400 with the
allowed root in the message. The Infisical tab of the Secrets view already browses from the configured path;
its folder list gets the same limit so the two agree.

**Accept when.** Configured path `/agd`: `/agd` and `/agd/team` pass, `/`, `/other` and `/agd/../other` are 400;
a different env is 400. The identity's own Infisical permissions stay the outer limit and are not replaced by this.

## 4. Routers with no role dependency

**Today.** Twelve module routers declare no `require_role` or `require_install_role`: `agents` (22 routes),
`public_api` (14), `knowledge` (11), `notes` (9), `vault` (8), `analytics` (7), `n8n_promote` (7), `messages` (4),
`notifications` (4), `second_brain` (4), `themes` (4), `telemetry` (2). In local and cloud mode the session gate
is their only check, so a viewer can call their write routes. Two of them are not gaps as counted:
`public_api` has its own key and scope check, and `n8n_promote` has the trusted-request check and filters by
workspace. The rest has not been read route by route.

**Change.**
1. Audit: one table in this file, one row per route: method, path, what it reads or writes, whether the data is
   workspace-scoped, install-wide or per user, and the role it should need.
2. Default rule from the existing model: GET needs viewer, a write needs operator, anything that touches
   install-wide state (`vault`, MCP server settings, `themes`) needs `require_install_role`. Per-user data
   (`notes`, `notifications`) needs a session and is filtered by user, not by role.
3. A test that walks every mounted route and fails when a route has neither a role dependency nor an entry in
   an explicit allow list (the open prefixes, the ingest paths, `public_api`). This keeps the next new router
   from shipping without one.

**Accept when.** The audit table is complete, the walk test passes, and in local mode a viewer gets 403 on one
write route per module while GETs still work.

## 5. Webhook ingest is open when `AGD_WEBHOOK_TOKEN` is unset

**Today.** `/api/errors/webhook` and `/api/messages/webhook` are on the login gate's open list. `webhook_guard`
accepts any caller when no token is configured (rate-limited per address); startup logs a warning. Neither stack
package sets the token. Seen on the k3s lab and the local stack on 2026-11-22.

**Change.** Both packages generate `AGD_WEBHOOK_TOKEN` at install (the chart's platform Secret, the Compose
`.env`) and the bootstrap writes it into the error-handler workflow it creates on n8n. The application default
stays as it is, so a single-container install on a trusted LAN is not broken; in local and cloud mode an unset
token becomes a refusal (401) instead of a warning.

**Accept when.** Fresh install of each package: a post without the token is 401, the error handler on n8n still
delivers. An install upgraded without the token keeps today's behaviour in edge mode and logs the warning.

## 6. `AGD_TLS_VERIFY=false` in both stack packages

**Today.** `deploy/enterprise-stack/compose.yaml` and the chart's `templates/agd.yaml` set
`AGD_TLS_VERIFY=false` because n8n sits behind a private CA (Caddy's internal CA, Traefik's default
certificate). The setting is global: it also turns certificate checks off for calls to public providers.

**Change.** New setting `AGD_CA_BUNDLE` (a path). When set, outbound clients trust the system store plus that
file, and `AGD_TLS_VERIFY` stays true. Compose mounts Caddy's root certificate; the chart takes
`agd.caBundleSecret`. `AGD_TLS_VERIFY=false` remains as an escape hatch and logs a warning at startup.

**Accept when.** In each package the Agency reaches its n8n over HTTPS with verification on, and a call to a
host with an untrusted certificate fails.

## 7. Kubernetes install copies the whole kubeconfig

**Today.** `deploy/enterprise-stack-k8s/install.sh` stores the file at `STACK_KUBECONFIG` (default
`~/.kube/config`) as Secret `entstack-kubeconfig`. Every context and credential in that file lands in the
cluster and in the Agency's reach.

**Change.** `install.sh` creates a ServiceAccount, a Role limited to the stack's namespace and a token, and
builds a one-context kubeconfig from them. `STACK_KUBECONFIG` becomes an explicit opt-in for adopting releases
outside the namespace, and the script refuses a file with more than one context unless `STACK_KUBECONFIG_ANY=1`.

**Accept when.** After a default install the Secret holds one context whose account cannot list another
namespace, and the bootstrap still registers the cluster and adopts the n8n release.

## 8. No Content-Security-Policy

**Today.** No CSP or frame header is sent. The sidebar XSS found on 2026-11-22 would have been limited by one.

**Change.** A response-header middleware: `default-src 'self'`, `frame-ancestors 'self'`, script and style
sources listed from what the frontend loads today, report-only for one release (`AGD_CSP_REPORT_ONLY`,
default on), then enforced. Inline handlers found during report-only move into modules.

**Accept when.** Every view loads with no violation in report-only on the local stack, then with enforcement on.

**Status, 2026-11-24 (issue #45).** Sent by `backend/csp.py`, report-only by default for this release
(`AGD_CSP_REPORT_ONLY`, default `true`) with `frame-ancestors 'none'` enforced; `false` enforces the whole policy
and becomes the default in the next release. The browser libraries are vendored under
`/vendor/`, so no script host is listed. Inline handlers have not moved, so `'unsafe-inline'` stays. The views
have not been walked in a browser under the policy.

## 9. Hygiene

Small, one pull request:

- `backend/auth/mfa.py`: TOTP issuer is `AGD`; use the product name from settings so authenticator apps show it.
- `backend/modules/infra_bus_adapter/`: default addresses of one lab. Done 2026-11-24: the adapter is removed (#42).
- `deploy/local-podman/compose.yaml`: the default edge user is one person's address; default becomes
  `admin@localhost`.
- README screenshots show real instance and workflow names of one lab; retake on the demo dataset.
- `docs/security.md` "Known gaps": remove each line as its item ships; add items 5 to 7, which it does not list.

## Not in this spec

Listed in `docs/security.md` and left as they are: key rotation, shared rate limits across processes, a durable
audit trail, per-organization scope for secrets, modules, the vault, Docker hosts and clusters. Each is a project
of its own.
