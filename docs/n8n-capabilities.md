Last updated: 2026-11-22

# n8n capability record

Per-instance detection of what the connected n8n can do natively, so each module can take the Community path (n8n Agency supplies the feature) or the licensed path (n8n Agency drives n8n's own feature). Read-only against n8n: every probe is a GET.

Code: `backend/n8n_capabilities.py` (`probe`, `refresh_capabilities`, `feature_available`, `unavailable_reason`), `n8n_proxy/client.probe_get` (one GET against one instance, never raises), routes in `backend/modules/n8n_proxy/router.py`.

## IN

- A stored instance record (Postgres `n8n_instances`): `url`, `api_key`, and optionally the owner login.
- Triggers:

| Trigger | Route | Role |
|---|---|---|
| Manual refresh (the Refresh action beside the edition chip in Settings) | `POST /api/n8n/instances/{id}/capabilities/refresh` | operator |
| Add an instance | `POST /api/n8n/instances` | |
| Edit that changes the key or the URL | `PUT /api/n8n/instances/{id}` | |
| Key rotation | `POST /api/n8n/instances/{id}/rotate-key` | operator |
| Key mint over the owner session | `POST /api/n8n/instances/{id}/api-key/mint` | operator |

The add, edit and rotate triggers are best-effort: a failed probe logs a warning and never fails the calling route.

## READS

One GET each, 8 s timeout (`PROBE_TIMEOUT`), every status tolerated.

| Signal | Request | Auth |
|---|---|---|
| Edition, version, SSO state | `GET {url}/rest/settings` | none |
| Full enterprise map, plan, version | `GET /rest/settings` over the [session transport](n8n-session-transport.md) | owner login, when one is stored |
| Key scopes | `GET /api/v1/discover` | API key |
| Endpoint presence | `/api/v1/projects?limit=1`, `/api/v1/variables?limit=1`, `/api/v1/insights/summary`, `/api/v1/roles`, `/api/v1/settings/log-streaming/destinations`, `/api/v1/settings/otel`, `/api/v1/settings/security-policy`, `/api/v1/data-tables?limit=1` | API key |
| Workflow history | `/api/v1/workflows?limit=1`, then `/api/v1/workflows/{firstId}/history?limit=1` | API key |

How the fields are derived:

- `licensed`: true when any of `enterprise.{saml,ldap,oidc}` is true in the anonymous settings payload, or any flag in the authenticated `enterprise` map is on.
- `version`: `versionCli` from the anonymous payload; the authenticated payload overrides it when it carries one.
- `plan` (`license.planName`) and `enterprise` (every boolean flag n8n returns, for example `externalSecrets`, `logStreaming`, `workerView`, `sourceControl`, `projects`): only from the authenticated read. Without a stored login they stay `null` and `{}`.
- A feature is present when its endpoint answered 200.
- `source_control` has no read route in the public API and no endpoint is called for it; `endpoints.source_control` stays `null`. It is present when the key holds the `sourceControl:pull` scope and `enterprise.sourceControl` is true in the settings payload (the authenticated one first). When neither settings read carries the flag, `licensed` decides.
- The bodies of `/api/v1/settings/otel` and the workflow history probe are dropped unparsed. The OTel settings echo `exporterHeaders`, which carry a bearer.

## OUT

Persisted on the instance as `capabilities`. Returned by `GET /api/n8n/instances` (per row), `GET /api/n8n/instances/{id}/capabilities`, the refresh route and the mint route.

```json
{
  "probed_at": "2026-09-20T18:11:03.120000+00:00",
  "version": "2.37.10",
  "licensed": true,
  "sso": {"saml": true, "ldap": true, "oidc": true},
  "enterprise": {"externalSecrets": true, "logStreaming": true, "workerView": true, "sourceControl": true, "...": true},
  "plan": "Enterprise",
  "key_scopes": ["workflow:list", "..."],
  "endpoints": {"projects": 200, "variables": 200, "insights_summary": 200, "roles": 200,
                "log_streaming": 200, "settings_otel": 200, "security_policy": 200,
                "source_control": null, "data_tables": 200, "workflow_history": 200},
  "features": {"projects": true, "variables": true, "insights": true, "roles": true,
               "log_streaming": true, "otel_settings": true, "security_policy": true,
               "source_control": true, "data_tables": true, "workflow_history": true},
  "notes": []
}
```

`endpoints` holds the raw status per probe (`null` means a transport failure or not probed). `features` is the boolean a module reads. `capabilities` is `null` on a never-probed instance.

In Settings the instance row shows a chip: Unprobed, Community or Enterprise. Its tooltip lists the version, the features that answered, the notes and the probe time.

## ON FAILURE

- Anonymous `/rest/settings` unreachable or non-200: `licensed` false, `version` null, a note says the edition is unknown and treated as Community. The other probes still run.
- Owner login refused or unreachable: the anonymous read is kept, a note says the enterprise map was not read.
- `/api/v1/discover` non-200: `key_scopes` is `[]`, no note.
- Licensed instance with 403 on a license-gated endpoint: a frozen-key note lists the endpoints. n8n freezes a key's scopes at mint. Mint a new key (the Mint action on the instance row, or by hand) and the record refreshes.
- No workflows: history is not probed, `workflow_history` is false, a note says why.
- Transport failure on one probe: that endpoint is `null`; the rest of the record is still built.
- Manual refresh on an unknown or out-of-workspace id: 404.

## Consumers

| Consumer | Reads | Effect |
|---|---|---|
| Events (`n8n_events`) | `features.log_streaming` | Push availability and the reason it is off. `null` (unprobed) falls through to a live check. |
| External Secrets (`n8n_vault`) | `enterprise.externalSecrets`, else `licensed` | Whether connections are offered. |
| Identity (`n8n_identity`) | `enterprise.oidc`, `saml`, `ldap` | Whether SSO config is offered. See [n8n identity](n8n-identity.md). |
| Workspace projects (`n8n_projects`) | `features.projects`, `key_scopes` | Whether linking is offered and which actions the key allows. See [workspace projects](workspace-projects.md). |
| Consumption (`insights`) | `features.insights` | Licensed or Community path for the summary. |
| Workers (`queues`) | `licensed` | `licensed_workers_view` on the instance card. |

## Not built

No scheduled re-probe. A record changes only on the triggers above, so a license applied later shows after the next refresh.
