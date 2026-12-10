Last updated: 2026-11-22

# n8n identity: OIDC, SAML, MFA

Configures n8n's native SSO on a licensed instance from the dashboard. n8n Agency is the control plane here, not the identity provider and not the login: users sign in to n8n through whatever IdP the instance is pointed at. Sign-in to n8n Agency itself is a separate feature with its own page.

Code: `backend/modules/n8n_identity/router.py`, over the [session transport](n8n-session-transport.md). UI: the Identity modal on the instance row in Settings (`frontend/js/views/settings.js`).

## IN

- A stored owner login on the instance.
- A [capability record](n8n-capabilities.md). When its `enterprise` map is filled and none of `oidc`, `saml`, `ldap` is on, the module reports "SSO is not licensed on this instance". An empty map (unprobed, or probed without a login) does not block.
- The IdP side, set up by the operator: an OIDC application whose redirect URL is the callback the modal shows, giving a client id, a client secret and an https discovery URL. For SAML, a metadata URL or the metadata XML.

## Routes

All under `/api/n8n/identity`. An instance outside the request's workspace scope is a 404.

| Route | Role | Does |
|---|---|---|
| `GET /instances/{id}` | viewer | SSO state, OIDC and SAML config without secrets, MFA state, the login and callback URLs |
| `PUT /instances/{id}/oidc` | admin | Save the OIDC config |
| `PUT /instances/{id}/saml` | admin | Save the SAML config, then set the login toggle |
| `POST /instances/{id}/saml/test` | admin | n8n's own SAML test; returns the IdP redirect |
| `PUT /instances/{id}/mfa` | admin | Body `{enforced}`. Enforce MFA for every user, or stop |

## READS

| Data | Request to n8n |
|---|---|
| Login and callback URLs, `managedByEnv`, MFA `enabled` and `enforced` | `GET /rest/settings`, keys `sso` and `mfa` |
| OIDC config | `GET /rest/sso/oidc/config`. Returned fields: `clientId`, `discoveryEndpoint`, `loginEnabled`, `prompt`, `additionalScopes`, `rpInitiatedLogoutEnabled`, plus `has_secret`. The secret is never returned. |
| SAML config | `GET /rest/sso/saml/config`. Returned fields: `loginEnabled`, `loginLabel`, `metadataUrl`, `entityID`, `returnUrl`, `loginBinding`, `acsBinding`, plus `has_metadata`. The metadata XML is never returned. |

A 403 from n8n on the OIDC read turns the answer into `available: false` with the reason that the feature is not licensed.

## WRITES

| Action | Request to n8n |
|---|---|
| Save OIDC | `POST /rest/sso/oidc/config {clientId, clientSecret, discoveryEndpoint, loginEnabled, prompt, additionalScopes, rpInitiatedLogoutEnabled}` |
| Save SAML | `POST /rest/sso/saml/config {metadataUrl or metadata, loginLabel, loginEnabled, ignoreSSL}`, then `POST /rest/sso/saml/config/toggle {loginEnabled}` |
| Test SAML | `GET /rest/sso/saml/config/test` |
| Enforce MFA | `POST /rest/mfa/enforce-mfa {enforce}` |

Each save writes an audit line: `n8n.identity.oidc`, `n8n.identity.saml`, `n8n.identity.mfa`.

## GUARDRAILS

- Saves and the SAML test need the admin role.
- The discovery endpoint must start with `https://` (400 otherwise).
- Client secret: a `$NAME` value is resolved from the secrets store at save time, and a reference that does not resolve is refused before n8n is called. A blank secret re-sends the one n8n already holds; blank on the first save is a 400.
- Enabling an OIDC or SAML login, and enforcing MFA, are each behind a confirm in the modal.
- `managedByEnv` true is shown as a "managed by env" pill: the instance's SSO is pinned by environment variables.
- When MFA is disabled on the instance, the modal says enforcement needs `N8N_MFA_ENABLED` on.

## ON FAILURE

| Case | Answer |
|---|---|
| No owner login, or SSO not licensed per the record | `GET` returns `available: false` with the reason; saves answer 409 |
| n8n refuses the owner login | 409 with the session message |
| n8n refuses a save | 502 with n8n's status and the first 200 characters of its message |
| SAML saved but the toggle failed | 502 saying so; the config is saved, the login state is not changed |

## Not built

- LDAP configuration. The record's `ldap` flag only counts toward "SSO is licensed".
- IdP group to project role mapping. The minted key asks for the `roleMappingRule:*` scopes, but no route uses them.
- The modal sends a SAML metadata URL only. Pasting metadata XML and `ignoreSSL` are accepted by the API, with no field in the UI.
- Enforcing SSO-only login (removing password login) is done inside n8n, not here.
