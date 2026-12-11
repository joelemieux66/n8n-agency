Last updated: 2026-11-24

# Sign-in and access

n8n Agency runs in one of two supported sign-in modes, set by `AGD_AUTH_MODE`. `edge` has no accounts. `local` adds accounts, sessions, org SSO, MFA and roles for one organization. The code is in `backend/auth/`.

A third mode, `cloud` (signup, social sign-in, several organizations per user), is in the code but is not supported in this release. Since 2026-11-24 the app refuses to start with `AGD_AUTH_MODE=cloud` unless `AGD_ALLOW_CLOUD_MODE=true` is set. That setting is for development and tests only. Where this page describes `cloud`, it describes that unsupported mode.

## Modes

| `AGD_AUTH_MODE` | Who gets in | Accounts |
|---|---|---|
| `edge` (default when unset or unknown) | A request carrying `Cf-Access-Authenticated-User-Email` or `X-Forwarded-User` from the reverse proxy, or `Authorization: Bearer <AGD_ADMIN_TOKEN>`. Enforced only when `AGD_REQUIRE_AUTH=true`. | None. An identity listed in `AGD_EDGE_ADMINS` is admin, any other edge identity is operator. With `AGD_REQUIRE_AUTH` off every caller is operator and the headers are ignored. |
| `local` | A session cookie, the admin bearer, or a route's own token. Every other `/api/*` call answers `401 login_required`. | One org (`default`). No signup. |
| `cloud` (not supported in this release; starts only with `AGD_ALLOW_CLOUD_MODE=true`) | Same as `local`. | Signup with email confirmation, social sign-in, a personal org per user, more orgs on request. |

Edge headers grant nothing in `local` and `cloud`. The admin bearer is admin in every mode. Settings › Account and Settings › Organization appear only in `local` and `cloud`.

Routes that authenticate on their own and skip the session gate: `/api/auth/`, `/api/v1/`, `/api/mcp-dashboard`, `/api/otel/v1`, `/api/llm-cost/ingest`, `/api/errors/webhook`, `/api/messages/webhook`, `/api/n8n/events/ingest/`.

## First owner (local)

While no identity exists, `/login` shows the setup form (`POST /api/auth/setup`: email, password, optional display name and org name). That account becomes owner of org `default` with workspace role admin everywhere, its address counts as verified, and it is signed in. Setup answers `409 setup_done` after that. In `cloud` there is no setup; the first account comes from signup.

At every start the bootstrap imports `data/users.json` (PBKDF2 hashes are upgraded to Argon2id at first login), imports `data/api_keys.json`, and gives each email address in `AGD_EDGE_ADMINS` an owner membership on `default`. An imported user without an email address cannot sign in until one is set.

## Passwords, lockout, sessions

- Passwords: 12 to 256 characters, must not contain the email local part or the org name, checked against Have I Been Pwned by range query (`AGD_HIBP_CHECK`; an unreachable check accepts the password). Hashing is Argon2id.
- Lockout: 5 failures in 15 minutes lock the account for 15 minutes. The lock doubles for each further block of 5 failures within 24 hours, up to 4 hours. A locked account gets the same `invalid_credentials` answer as a wrong password.
- IP rate limit: `AGD_LOGIN_IP_RATE` attempts per minute per client IP, counted per worker process.
- Session: a random opaque cookie (`__Host-agd_session` when `AGD_PUBLIC_URL` is https, else `agd_session`; HttpOnly, SameSite=Lax). Only its SHA-256 is stored. Idle and absolute expiry both apply. `last_seen_at` is written at most every 5 minutes.
- Lifetimes: password sessions use `AGD_SESSION_IDLE_SEC` and `AGD_SESSION_MAX_SEC`. OIDC and SAML sessions get 8 hours idle and 24 hours absolute. An org session policy overrides both, 300 seconds to 30 days; in `cloud` it can only shorten.
- Fresh session: sensitive changes (password, email, MFA, IdP, API keys, ingest tokens, enforcement) need a session re-authenticated within 15 minutes, else `403 step_up_required`. `POST /api/auth/reauth` takes the password (plus a code when MFA is on); accounts without a password step up through their SSO or social provider.
- CSRF: an unsafe method carrying the session cookie must send an Origin (or Referer) equal to the `AGD_PUBLIC_URL` origin, an `AGD_CORS_EXTRA_ORIGINS` entry, or the request host. `X-Forwarded-Host` counts only with `AGD_TRUST_FORWARDED_FOR=true`. Otherwise `403 csrf_origin_mismatch`. The SAML ACS and SLO posts are exempt.
- Links: verification, password reset and email change links last 1 hour and are single use. The email-change cancel link lasts 24 hours. Invites last 7 days. A password reset revokes every session; a password change or MFA enrollment revokes every other session.
- Settings › Account: Profile, Sign-in email (the old address stays as an alias until removed), Password, Sign-in methods, Two-factor authentication, Sessions (list and revoke), Sign out.

Cloud signup, recovery and invitations require a working mail provider. The mailbox holder follows the signup link and sets the password. Local administrators can copy local invitation links for manual delivery. The application keeps mail contents out of its logs.

## Org SSO

One identity provider per org, OIDC or SAML, configured under Settings › Organization › Single sign-on by an owner or admin. Saving one needs plan feature `sso_oidc` or `sso_saml`.

- **OIDC**: authorization code with PKCE, state bound to a pre-login cookie (10 minutes), ID token checked against the provider JWKS. Fields: issuer, client id, literal client secret (encrypted in this organization’s IdP configuration), optional discovery URL, scopes (default `openid email profile`). Optional RP-initiated logout.
- **SAML 2.0**: signed AuthnRequest, POST ACS with signature, audience, destination, `InResponseTo` and timestamp checks (clock skew default 120 seconds), assertion ids remembered 24 hours against replay. IdP metadata by URL or pasted XML. SP metadata at `GET /api/auth/saml/{org}/metadata`. The SP signing key is generated per org and kept in the secret store. IdP-initiated sign-in is off unless the org turns it on. Single logout runs both ways.
- **Email domains**: claim a domain, publish the token as a TXT record at `_agd-verify.<domain>`, verify. One org holds a verified domain at a time. The login page routes an address to SSO by its domain (`POST /api/auth/lookup`).
- **Provisioning**: the IdP subject links to one user. First contact can link an existing member through a verified primary email address in the organization’s verified domain. Tenant SSO sessions stay within their issuing organization. Global account changes require an independent account sign-in. With JIT off, an asserted user without a membership lands in Pending SSO sign-ins. With JIT on, the account and membership are created (default workspace role viewer on `*`).
- **Group mapping**: ordered rules map IdP groups to an org role and workspace roles on every SSO login. Mappable org roles: admin, member. Owner is never assigned by mapping. Mapped memberships show "managed by IdP" and cannot be edited by hand.
- **Enforcement** (`sso_mode`, owner with a fresh session): `off`, `optional` (login offers both), `required` (password and social login refused for addresses on a verified domain; existing sessions of that kind are revoked). `required` needs a verified domain, an enabled IdP, a successful Test sign-in within 24 hours, and a confirm. With break-glass on, owners keep password login.

## MFA

TOTP from an authenticator app: 6 digits, 30 second step, one step of skew either side. Enroll under Settings › Account (QR code, confirm with a code), which issues ten single-use recovery codes. Regenerating replaces the set. Turning it off needs a code. The secret is encrypted with the install key.

Password login for an enrolled account answers `mfa_required` with a 5 minute challenge, completed at `POST /api/auth/mfa/verify` with a TOTP or recovery code. Social logins still need the account's TOTP.

Org policy `mfa_required` (owner, fresh session, enrolled first): password sessions without MFA get `403 mfa_enrollment_required` on everything except `/api/auth/`. SSO sessions pass; the IdP owns the factor. In local mode an owner can reset a non-owner member’s factor from the members table. Cloud users recover their global account factor through account recovery.

## Roles

| Org role | Access |
|---|---|
| `owner` | Admin in every workspace. Enforcement, session policy, MFA policy. The last owner cannot be demoted or removed. |
| `admin` | Admin in every workspace. Members, invites, domains, IdP, API keys, ingest tokens, org name. |
| `member` | The workspace roles on the membership. |

Workspace roles are `viewer`, `operator`, `admin`, set per workspace id or `*` for all. A member sees only the workspaces on the membership. Under the `all` view a member gets the lowest role across their entries. Invites carry an org role (not owner) and workspace roles. Removing a member revokes their sessions and disables their API keys.

Some data has no org on it and is one dataset for the whole install: LLM Cost sources, snapshots, devices, settings and price overrides, and alert destinations, subscriptions and the catch-all. In local and cloud mode only members of the install's own organization (`default`) reach them, with their usual role; another org's owner gets 403. Attributed spend, model lifecycle and the price table are scoped per org and open to every org.

## API keys and ingest tokens

Both are created under Settings › Organization by an owner or admin with a fresh session, stored as SHA-256 hashes, and shown once.

- **API keys** (`agd_...`) authenticate `/api/v1/` in the `X-API-Key` header. A key can be pinned to one workspace. `/api/admin/api-keys` is an alias of `/api/orgs/default/api-keys`.

| Scope | Satisfies |
|---|---|
| `read` | read |
| `trigger` | trigger, read |
| `write:instances` | write:instances, read |
| `write:secrets` | write:secrets, read |
| `admin` | everything |

- **Ingest tokens** (`agdi_webhook_...`, `agdi_otel_...`) name the org that machine ingest lands in. Kind `webhook` covers `/api/errors/webhook` and `/api/messages/webhook` (header `x-agd-webhook-token`); kind `otel` covers the OTLP receiver (header `x-agd-otel-token`). A Bearer header also works. The install-wide `AGD_WEBHOOK_TOKEN` and `AGD_OTEL_TOKEN` still work and mean org `default`. With no env token set, a call without a per-org token is refused in every mode; `AGD_OPEN_INGEST=true` opens the receivers in `edge` and `local`, never in `cloud`.

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `AGD_AUTH_MODE` | unset (`edge`) | `edge` or `local`. `cloud` is not supported in this release |
| `AGD_ALLOW_CLOUD_MODE` | `false` | `true` lets `AGD_AUTH_MODE=cloud` start. Unsupported; for development and tests only |
| `AGD_REQUIRE_AUTH` | `false` | Edge mode: require an edge header or the admin bearer |
| `AGD_ADMIN_TOKEN` | empty | Bearer token that is admin in every mode |
| `AGD_EDGE_ADMINS` | empty | Comma-separated edge identities that are admin; email entries become owners at boot |
| `AGD_EDGE_SECRET` | empty | When set, the edge identity headers count only on a request that also carries `X-AGD-Edge-Secret` with this value; the proxy adds it |
| `AGD_PUBLIC_URL` | empty | App origin: cookie name and Secure flag, CSRF origin, absolute links in mail |
| `AGD_SESSION_IDLE_SEC` / `AGD_SESSION_MAX_SEC` | `43200` / `2592000` | Password session idle and absolute lifetime |
| `AGD_HIBP_CHECK` | `true` | Breach check on new passwords. `AGD_OFFLINE=true` turns it off |
| `AGD_LOGIN_IP_RATE` | `20` | Login attempts per minute per IP, `0` is off |
| `AGD_TRUST_FORWARDED_FOR` | `false` | A proxy in front sets the forwarded headers: read the client IP from `X-Forwarded-For` and accept `X-Forwarded-Host` in the CSRF and `/ws` origin checks |
| `AGD_EMAIL_PROVIDER` | `none` | `none`, `smtp` or `resend`; with `AGD_EMAIL_FROM`, `AGD_SMTP_*`, `AGD_RESEND_API_KEY` |
| `AGD_SOCIAL_GOOGLE_*`, `AGD_SOCIAL_MICROSOFT_*`, `AGD_SOCIAL_GITHUB_*` | empty | Cloud mode: OAuth client id and secret per provider (secret as a value or `$REF`); `AGD_SOCIAL_MICROSOFT_TENANT` defaults to `common` |
| `AGD_WEBHOOK_TOKEN`, `AGD_OTEL_TOKEN` | empty | Install-wide ingest tokens, org `default` |
| `AGD_OPEN_INGEST` | `false` | Accept ingest without a token when no install token is set (`edge` and `local` only) |

## Not built

- SCIM provisioning.
- WebAuthn passkeys, LDAP, per-org encryption keys, login page branding, org deletion with export (listed as later in `docs/specs/2026-10-24-login-and-auth.md`).
- Social sign-in has no domain enforcement, role mapping or JIT.
