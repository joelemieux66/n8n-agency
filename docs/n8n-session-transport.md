Last updated: 2026-11-22

# n8n owner-session transport

Some n8n surfaces exist only on the internal `/rest` API: secret-provider connections, SSO configuration, API key minting, project relations, the authenticated settings. `backend/n8n_session.py` reaches them by signing in as the instance's stored owner. It is a settings channel, not a second workflow API.

## IN

- A stored instance with `owner_email` and `owner_password` (the same login "Sign in to n8n" uses; the password is encrypted inside the instance record). `has_login(inst)` tells a caller whether both are set.
- `rest(inst, method, path, json=None, params=None)` returns `(status, body)`. The body is parsed JSON, or the raw text when n8n did not answer JSON. `unwrap(body)` strips n8n's `data` envelope.

## READS / WRITES

- `POST /rest/login {emailOrLdapLoginId, password}`. The cookies n8n sets are kept per instance in process memory and sent as an explicit `Cookie` header on every call. n8n marks the cookie Secure, and a cookie jar would drop it over plain http.
- A 401 drops the cookie and logs in once more. A second 401 is returned to the caller.
- `logout(inst)` posts `/rest/logout` and drops the cookie. `forget(instance_id)` drops it without calling n8n.

## GUARDRAIL

Any non-GET to a path starting with `/rest/workflows`, `/rest/credentials` or `/rest/executions` raises `SessionMisuse`. `/rest` workflow edits land as drafts that the runtime never executes, and credential bodies belong to the credential mirror module. Workflow writes go through the public API.

## ON FAILURE

- No login stored, login refused (non-200) or login set no cookie: `SessionUnavailable`. The identity, vault and key-mint routes answer `409` with the message. The capability probe keeps its anonymous record and adds a note. The workspace projects module returns an empty member list.
- Cookie expired mid-flight: one re-login, invisible to the caller.
- Transport errors (`httpx`) are not caught in `rest`; they surface to the calling route.

## Settings

| Setting | Default | Effect |
|---|---|---|
| `AGD_TLS_VERIFY` | `true` | `0`, `false`, `no` or `off` disables certificate verification, same switch as the public-API client |
| Request timeout | 20 s | Constant `TIMEOUT` in the module, not configurable |

## Consumers

| Consumer | Calls |
|---|---|
| Capability record (`backend/n8n_capabilities.py`) | `GET /rest/settings` for `versionCli`, `license.planName`, the full `enterprise` map |
| Key minting (`backend/n8n_keys.py`) | `GET /rest/api-keys/scopes`, `GET /rest/api-keys`, `POST /rest/api-keys`, `DELETE /rest/api-keys/{id}` |
| External Secrets (`backend/modules/n8n_vault`) | `GET /rest/secret-providers/types`; `/rest/secret-providers/connections` (GET, POST); `/connections/{name}` (GET, DELETE); `POST /connections/{name}/test`; `POST /connections/{name}/reload` |
| Identity (`backend/modules/n8n_identity`) | `GET /rest/settings`; `/rest/sso/oidc/config` (GET, POST); `/rest/sso/saml/config` (GET, POST); `POST /rest/sso/saml/config/toggle`; `GET /rest/sso/saml/config/test`; `POST /rest/mfa/enforce-mfa` |
| Workspace projects (`backend/modules/n8n_projects`) | `GET /rest/projects/{id}` for member relations |

## Limits

- The cookie cache is per process and not persisted. A restart, or a second process, logs in again.
- One login per instance: every caller acts as the stored owner. There is no per-user n8n session.
- `/rest/license`, the worker status endpoint and n8n's MCP settings are not called by anything in the code.
