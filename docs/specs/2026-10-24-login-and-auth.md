# Login, accounts and SSO

Status: APPROVED (2026-10-24; passwords kept, GitHub social sign-in added, SAML in-house). Phases 0, 1 and 2 landed 2026-10-24; phases 3, 4 and 5 landed 2026-10-27; phase 6 landed 2026-10-28. Owner: The maintainer. Scope: `M:\Code\agdenterprise-v2` (product rename pending; this spec uses "AGD").

Decision this spec asks for: AGD gets its own account model. Paid cloud product, so a user signs up with an email and that email is the login for the life of the account; SSO (OIDC, SAML) is the sign-in method larger orgs attach on top of that same identity, never a second account.

Related: `docs/specs/2026-09-07-workspaces-and-tenancy.md` section 9 (hard tenancy: this spec supplies the accounts and the tenant id it needs), `docs/n8n-identity.md` (SSO configured *on n8n instances*; a different concern, AGD is the client there), `docs/security.md` (posture this replaces), `docs/specs/2026-09-28-feature-profiles.md` (plan-gated features reuse its switch mechanism).

## 1. Goal

1. **One identity per email.** Email is the primary key of a person. Password, Google/Microsoft sign-in and enterprise SSO are *methods* that resolve to that one row. No method creates a parallel account.
2. **Email stays the login.** The registered address is the identifier the user types, the one invoices and alerts go to, and the claim SSO assertions are matched on. Changing it is a verified, audited flow, and the previous address keeps resolving to the same account.
3. **SSO for orgs, not for users.** An organization attaches an IdP, verifies its email domains, and chooses whether SSO is optional or required for members on those domains. Members keep the same user row before and after.
4. **Tenant boundary.** The organization is the billing entity and the security boundary. Workspaces (existing, view scope) nest under it. This is the first half of hard tenancy.
5. **Self-hosted stays supported.** Installs behind Cloudflare Access or on a LAN keep working with no accounts, or run local accounts without signup or billing.

Non-goals here: SCIM provisioning, LDAP, WebAuthn passkeys, per-org encryption keys, row-level filtering of every scoped table, billing UI and dunning, white-label login pages. Each is listed in section 11 with what it depends on.

## 2. Vocabulary

- **User.** One person. Keyed by `user_id`; identified by primary email.
- **Email.** An address on a user. Exactly one `primary`; others are `alias` (previous primaries) and keep resolving.
- **Identity.** One way a user proves who they are: `password`, `totp` (second factor), `oauth:google`, `oauth:microsoft`, `oauth:github`, `oidc:<idp_id>`, `saml:<idp_id>`. A user has many.
- **Organization (org).** Tenant. Owns workspaces, instances, secrets, API keys, billing, IdP config, verified domains.
- **Membership.** User in org with an org role. A user can be in many orgs.
- **Org role.** `owner`, `admin`, `member`, `billing`. Section 7.
- **Workspace role.** Existing `viewer`, `operator`, `admin`, now per membership per workspace. Section 7.
- **IdP.** An org's configured OIDC or SAML provider. One active per org in phase 1.
- **Verified domain.** An email domain an org proved it controls (DNS TXT). Unlocks SSO routing, auto-join and enforcement for addresses on it.
- **Session.** Server-side record behind an opaque cookie. Carries the user, the auth method that created it, the active org and an assurance level.
- **Auth mode.** Install-wide `AGD_AUTH_MODE`: `edge`, `local`, `cloud`. Section 9.

## 3. Current state (measured 2026-10-24)

| Area | Today | Disposition |
|---|---|---|
| `backend/auth_gate.py`, `backend/roles.py` | `AGD_REQUIRE_AUTH` off by default; identity = `Cf-Access-Authenticated-User-Email` / `X-Forwarded-User` header or `AGD_ADMIN_TOKEN` bearer; `AGD_EDGE_ADMINS` lists admins; everyone else is operator | Becomes auth mode `edge`. `current_user` and `require_role` keep their names and return shape so the vendored CE module runtime reads them unchanged |
| `data/users.json` + `POST /api/admin/users` | PBKDF2-SHA256 100k, no login route consumes it, no session | Migrated into `users` + `identities(password)` on first boot in `local`/`cloud`; file left in place, no longer read |
| `users`, `sessions`, `api_keys`, `audit_log` tables (`001_foundation.sql`) | Created, never read; `tenant_id` columns default `'default'` | Replaced by migration 015 (section 8). Not built on: column set is wrong for multi-org and `sessions` is refresh-token shaped |
| `data/api_keys.json` (`public_api/api_keys.py`) | sha256 hashes, scopes `read`/`trigger`, `X-API-Key` | Moves to `api_keys` table with `org_id`; scopes extended. Same header |
| Workspaces (`config.json`) | View scope over instances, no security claim | Gain `org_id`. Phase 1 has one org `default` so nothing moves yet |
| CORS `allow_origins=["*"]` (`main.py`) | Safe only because nothing reads cookies | Must tighten before the session cookie ships (section 6.4) |
| `backend/license.py` | Tiers Free/Pro/Business, `two_factor_auth` gated at Pro | Tiers become org plans (section 9.3); MFA is never plan-gated |
| `docs/n8n-identity.md` | AGD configures SAML/OIDC *on licensed n8n instances* over the owner session | Untouched. A customer may point both AGD and their n8n at the same IdP; nothing in this spec couples them |
| `backend/audit.py` | Actor from `current_user`, scope from workspace header | Actor gains `user_id` and `org_id`; new event names in section 10 |

## 4. Identity model

### 4.1 Email rules

- Normalize: trim, lowercase the whole address (RFC 5321 allows a case-sensitive local part; no mail provider in practice honors it, and a case-split account is a support ticket). Stored normalized, displayed as entered.
- No plus or dot stripping. `a+x@d.com` and `a@d.com` are different accounts. Gmail dot-aliases are the user's problem to keep straight.
- Unique across the install: one user per normalized address, over `primary` and `alias` rows together. A retired alias is never reassigned to another user.
- Verification required before: creating an org, being invited into an org as anything above `viewer`, enabling MFA, receiving alert email. Unverified accounts expire after 7 days.

### 4.2 Email change

- IN: `POST /api/auth/email/change {new_email}` from a session with `fresh` assurance (section 6.2).
- Flow: verification link to the new address (TTL 1h), notice to the old address with a cancel link (TTL 24h). The change applies only when the new address is confirmed and the old address did not cancel.
- OUT: new row `primary`; old row `alias`. Login with the old address still resolves. SSO assertions carrying the old address still link.
- Blocked when the user is a member of an org with `sso_required` on a verified domain and the new address leaves that domain, unless an org admin runs it from the member page (audited as `org.member.email_changed`).
- Removing an alias: allowed by the user, audited, never required.

### 4.3 Identity linking

The invariant: an authentication of any method resolves to the user who owns the asserted email, or creates that user, and never a second row.

| Method | Match key | Then | Creates a user when |
|---|---|---|---|
| password | email | verify Argon2id hash | signup only |
| oauth:google / oauth:microsoft / oauth:github | `(provider, subject)` first, then verified email (OIDC `email_verified=true`; GitHub primary verified email) | link `identities` row on first match by email | `cloud` mode, email not yet registered |
| oidc:<idp> | `(idp_id, subject)` first, then email claim | link on first match; the email must be on one of the org's verified domains, else refused `sso_domain_not_verified` | org `jit_provisioning` on and email on a verified domain |
| saml:<idp> | `(idp_id, NameID)` first, then email attribute (`email`, `mail`, `http://schemas.xmlsoap.org/ws/2005/05/identity/claims/emailaddress`) | same | same |

- Subject drift: `(idp, subject)` unknown but email matches an existing identity for the same `idp_id` with a different subject. Relink, audit `auth.identity.relinked`, notify the user. An IdP migration (Okta to Entra) looks exactly like this and must not lock a whole org out.
- Email claim missing from an assertion: refuse `sso_no_email`. The IdP mapping page shows which attribute AGD read.
- A social or SSO login for an email that exists only with a password identity: link, audit `auth.identity.linked`, email the user. No password prompt: the email is verified by the provider and the account is reachable by password reset through the same mailbox anyway, so a prompt adds friction without adding proof. Exception: `email_verified=false` from Google/Microsoft is refused.

### 4.4 Orgs and membership

- Signup in `cloud` creates the user, then on first login a personal org (`<name>'s org`, plan `trial`) with the user as `owner`. In `local` the setup wizard creates org `default` and the first owner; signup is off.
- Invite: `POST /api/orgs/{org}/invites {email, org_role, workspace_roles}` sends a link (TTL 7d). Accepting with an existing account adds a membership; with no account, runs signup with the email pre-filled and locked.
- Auto-join: org setting per verified domain, `auto_join: off | request | join`. `join` adds any newly verified user on that domain as `member` with the org's default workspace roles. `request` queues an admin approval.
- Domain capture: when a domain is verified, existing users on it who are not members get a banner and an invite. Nothing is moved without the user accepting, except under `sso_required` (section 5.4).
- Leaving or removal: membership row ends (`ended_at`), sessions whose active org is that org are revoked, API keys the user owned in that org are disabled (listed in the removal response for reassignment). The user row stays; it may belong to other orgs.
- Last owner cannot leave or be demoted. Org deletion is a separate, owner-only, plan-aware flow (section 11).

## 5. SSO

### 5.1 IdP record

```
idps(id, org_id, kind oidc|saml, display_name, enabled,
     oidc: issuer, client_id, client_secret_ref, discovery_url, scopes, prompt,
     saml: metadata_url | metadata_xml, sp_entity_id, acs_url, want_assertions_signed, want_response_signed, clock_skew_sec,
     attribute_map {email, name, groups}, group_role_map [{group, org_role, workspace_roles}],
     jit_provisioning bool, created_at, updated_at)
```

- Client secret and metadata go through the existing secret store (`$NAME` refs), never inline in the row.
- SP metadata: `GET /api/auth/saml/{org}/metadata` (public). ACS: `POST /api/auth/saml/{org}/acs`. OIDC redirect: `GET /api/auth/oidc/{org}/callback`. The settings page shows all three for the IdP admin.
- One IdP per org in phase 1. The table allows many; the UI does not.

### 5.2 Login flow (SP-initiated)

1. `/login` asks for email only.
2. `POST /api/auth/lookup {email}` returns one of: `password` (show password field), `sso {org, idp_display_name}` (redirect), `choose [...]` (email belongs to several orgs with IdPs; pick), `signup_allowed` (cloud only, unknown address). Response timing is equalized and an unknown address answers `password` in `cloud` mode so the endpoint does not enumerate accounts; the password step then fails normally.
3. Routing rule: the email's domain is a verified domain of an org with an enabled IdP and `sso_mode` is `required` -> `sso`. `sso_mode` `optional` -> show password field with an "or continue with <IdP>" button. No match -> `password`.
4. OIDC: authorization code + PKCE, `state` bound to the session-less pre-login cookie, `nonce` checked, ID token validated against the discovery document's JWKS (cached 1h, refreshed on `kid` miss). SAML: AuthnRequest signed, response and assertion signature checked, `InResponseTo` matched, `NotBefore`/`NotOnOrAfter` with skew, assertion ID stored 24h for replay rejection.
5. Resolve identity (section 4.3), apply group role map, create session with `auth_method = oidc|saml`, `idp_id`, `assurance = sso`.
6. Return to the `next` captured at step 1, same-origin only.

Direct links: `GET /login/sso/{org_slug}` skips the email step for bookmarks and IdP portal tiles.

### 5.3 IdP-initiated SAML

Accepted, off by default (`idps.allow_idp_initiated`). Unsolicited responses have no `InResponseTo`; replay protection is the stored assertion ID plus a 5-minute freshness window on `IssueInstant`. The session lands on the org's default workspace. OIDC has no IdP-initiated flow; an Entra "My Apps" tile is a link to `/login/sso/{org}`.

### 5.4 Enforcement

`orgs.sso_mode`: `off` | `optional` | `required`.

- `required`: members whose primary email is on a verified domain cannot authenticate to this org with password or social. Existing password identities stay in the row (they may still open another org that allows them), but a session created by password cannot activate this org; the switcher triggers step-up through the IdP (section 6.3).
- Break-glass: `orgs.sso_breakglass_owners` (default on). Owners keep password + MFA for this org. The settings page states this is the lockout protection and that turning it off means an IdP outage locks the org until support intervenes. Same guardrail the n8n identity module already applies on instances.
- Turning `required` on needs: at least one verified domain, an enabled IdP, a successful test login by the admin flipping it (`idps.last_test_ok_at` within 24h), and a confirm. Audited.
- Domain capture under `required`: users on the domain who are not members are routed to the IdP at login; if the IdP asserts them and `jit_provisioning` is on, they join. If off, they get `sso_not_provisioned` and the org admin sees them under Pending.

### 5.5 Role mapping

`group_role_map` evaluated on every SSO login in order; first match sets `org_role` and the workspace role set. No match: existing membership roles are kept; a new JIT user gets `member` + the org default workspace roles. Roles set by mapping are marked `managed_by: idp` on the membership and the UI shows them read-only; an admin edit of a managed role is refused with the mapping rule named. `owner` is never assignable by mapping.

### 5.6 Logout

- `POST /api/auth/logout` revokes the session and clears the cookie.
- OIDC RP-initiated logout: when the discovery document advertises `end_session_endpoint` and `idps.rp_logout` is on, redirect there with `id_token_hint`. SAML single logout: phase 3 (section 11); until then AGD logout is local only and the login page says so for SAML orgs.

## 6. Sessions, passwords, MFA

### 6.1 Session

- Cookie `__Host-agd_session`: 256-bit random, `HttpOnly; Secure; SameSite=Lax; Path=/`. No `Domain` attribute. `__Host-` requires HTTPS; a plain-http dev bind uses `agd_session` with the same flags minus `Secure`, selected by `AGD_PUBLIC_URL` scheme.
- Server row keyed by sha256 of the cookie value. Raw value never stored.
- Lifetimes: idle 12h, absolute 30d for password/social. SSO sessions: idle 8h, absolute 24h, both overridable per org (`orgs.session_idle_sec`, `orgs.session_max_sec`), never above the defaults in `cloud`.
- Touch: `last_seen_at` written at most once per 5 minutes.
- Revocation: `GET /api/auth/sessions` lists the user's sessions (ip, user agent, created, last seen, current flag); `DELETE /api/auth/sessions/{id}`; password change and MFA enrollment revoke every other session; org removal revokes sessions whose active org is that org; an admin can revoke all sessions of a member.
- No JWT access tokens for the browser. Opaque cookie, one DB read per request (indexed PK; a 60s in-process cache keyed by hash is acceptable later).

### 6.2 Assurance

Session carries `assurance`: `password`, `mfa`, `sso`, and `fresh_until` (15 minutes after any interactive authentication). Routes declare what they need:

| Requirement | Routes |
|---|---|
| `fresh` | email change, password change, MFA enroll/disable, API key create, IdP config write, org deletion, billing changes |
| `mfa` when `orgs.mfa_required` | every route under an org that requires it, for members not authenticated by SSO |

Step-up: a 403 `{"detail": "step_up_required", "need": "fresh"}`; the frontend re-prompts (password + MFA, or the IdP) and retries.

### 6.3 Active org and switching

Session has `active_org_id`. `POST /api/auth/org {org_id}` switches. Refused with `step_up_required: sso` when the target org is `sso_required` for this user and the session's `idp_id` is not the target org's IdP. Workspace header semantics are unchanged; `X-AGD-Workspace` is validated against the active org's workspaces, unknown id stays a 400.

### 6.4 CSRF and CORS

- Unsafe methods require `Origin` (or `Referer` fallback) to equal `AGD_PUBLIC_URL`'s origin. Missing header on an unsafe method with a session cookie is refused. API-key requests (`X-API-Key`) skip the check: no cookie, no CSRF.
- `allow_origins` becomes `[AGD_PUBLIC_URL origin]` plus `AGD_CORS_EXTRA_ORIGINS`. `allow_credentials=True` only for those. The wildcard is gone in every mode, including `edge`.

### 6.5 Passwords

- Argon2id (`argon2-cffi`), parameters `time=3, memory=64MiB, parallelism=1`, stored with parameters so they can be raised. Existing PBKDF2 hashes from `users.json` verify on first login and are rehashed.
- Policy: 12 to 256 characters, no composition rules, checked against Have I Been Pwned by k-anonymity range query (first 5 sha1 hex chars sent, never the hash); a hit is refused with the count. HIBP unreachable: allowed, logged. Blocklist of the email local part and the org name.
- Reset: `POST /api/auth/password/forgot {email}` always answers 202. Link TTL 1h, single use, invalidated by any later request. Reset revokes all sessions. Under `sso_required` the mail says to use SSO instead and no link is sent.
- Lockout: 5 failures per account in 15 minutes locks the account for 15 minutes, doubling per repeat to 4h. IP rate limit 20 login attempts per minute. Both answer the generic `invalid_credentials`; lockout is visible in the audit log and the account's security page, not in the response.

### 6.6 MFA

- TOTP (RFC 6238, 30s, 6 digits, 1 step skew), secret Fernet-encrypted with the install key. Ten recovery codes, Argon2id-hashed, single use; a regenerate invalidates the set.
- Enroll: `fresh` session, secret shown as QR + text, confirmed by a valid code before enabling. Disable: `fresh` session plus a code or recovery code.
- `orgs.mfa_required`: members not authenticated via SSO must have MFA enabled to activate the org; a member without it is sent to enrollment on login. SSO sessions satisfy it (the IdP owns the second factor).
- Admin reset: an org owner can clear a member's MFA (audited, member emailed) so a lost phone does not need support. Not for other owners.
- Never plan-gated. The `two_factor_auth` tier feature in `license.py` is dropped.

### 6.7 Social sign-in

Google, Microsoft and GitHub, `cloud` mode only. Google and Microsoft go through the org OIDC code path with a fixed `idp_id`. GitHub is OAuth2 without OIDC: identity is `GET /user` id, email is the primary verified address from `GET /user/emails` (scope `user:email`); an account with no verified email is refused. All three require a verified email. Purpose: lower signup friction and give small teams on Workspace or 365 an SSO-shaped login without configuring an IdP. Not a substitute for org SSO: no domain enforcement, no role mapping, no JIT.

## 7. Authorization

Org role and workspace role are both kept. Org role answers "can this person administer the tenant"; workspace role answers "what can they do to these instances".

| Org role | Grants |
|---|---|
| `owner` | everything, billing, delete org, manage owners, break-glass login |
| `admin` | members, invites, domains, IdP, workspaces, API keys, settings, all workspaces at workspace `admin` |
| `member` | only the workspaces on the membership, at the role set per workspace |
| `billing` | billing pages only, no workspace access |

Workspace roles on a membership: `{workspace_id: viewer|operator|admin}` plus a wildcard `*` for "all current and future". Resolution for a request: org `owner`/`admin` -> workspace `admin`; else the membership's entry for the active workspace; `all` scope resolves to the lowest role across the member's workspaces and hides workspaces they are not on. `require_role(min)` keeps its signature and reads the resolved workspace role, so every existing route-level check keeps working.

Service principals: API keys carry `org_id`, an optional workspace restriction, scopes (`read`, `trigger`, `write:instances`, `write:secrets`, `admin`), and an owner user for audit. The `AGD_ADMIN_TOKEN` is accepted only in `edge` mode. Machine ingest (`AGD_WEBHOOK_TOKEN`, `AGD_OTEL_TOKEN`) became per-org ingest tokens in phase 6 (`ingest_tokens`); the install-wide env tokens keep working and mean org `default`.

## 8. Data model

Migration `015_auth.sql`. Replaces the dead `users`/`sessions`/`api_keys` tables from 001 (dropped after a guard that they hold zero rows; a non-empty table aborts the migration with the row count).

```sql
CREATE TABLE users (
    id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active',     -- active|disabled|pending_verification
    mfa_enabled BOOLEAN NOT NULL DEFAULT FALSE,
    mfa_secret_enc TEXT,
    created_at TEXT NOT NULL DEFAULT agd_now(),
    last_login_at TEXT
);

CREATE TABLE user_emails (
    email TEXT PRIMARY KEY,                    -- normalized
    user_id TEXT NOT NULL REFERENCES users(id),
    kind TEXT NOT NULL,                        -- primary|alias
    verified_at TEXT,
    created_at TEXT NOT NULL DEFAULT agd_now()
);
CREATE UNIQUE INDEX ux_user_emails_primary ON user_emails(user_id) WHERE kind = 'primary';

CREATE TABLE identities (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id),
    provider TEXT NOT NULL,                    -- password|google|microsoft|github|<idp_id>
    subject TEXT NOT NULL,                     -- provider subject; user_id for password, so (provider, subject) stays unique per user
    password_hash TEXT,                        -- argon2id or legacy pbkdf2$...
    created_at TEXT NOT NULL DEFAULT agd_now(),
    last_used_at TEXT,
    UNIQUE (provider, subject)
);
CREATE UNIQUE INDEX ux_identities_password ON identities(user_id) WHERE provider = 'password';

CREATE TABLE orgs (
    id TEXT PRIMARY KEY,
    slug TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    plan TEXT NOT NULL DEFAULT 'trial',
    sso_mode TEXT NOT NULL DEFAULT 'off',      -- off|optional|required
    sso_breakglass_owners BOOLEAN NOT NULL DEFAULT TRUE,
    mfa_required BOOLEAN NOT NULL DEFAULT FALSE,
    session_idle_sec INTEGER, session_max_sec INTEGER,
    default_workspace_roles_json TEXT NOT NULL DEFAULT '{}',
    billing_customer_id TEXT,
    created_at TEXT NOT NULL DEFAULT agd_now(),
    deleted_at TEXT
);

CREATE TABLE memberships (
    org_id TEXT NOT NULL REFERENCES orgs(id),
    user_id TEXT NOT NULL REFERENCES users(id),
    org_role TEXT NOT NULL,                    -- owner|admin|member|billing
    workspace_roles_json TEXT NOT NULL DEFAULT '{}',
    managed_by TEXT NOT NULL DEFAULT 'admin',  -- admin|idp
    created_at TEXT NOT NULL DEFAULT agd_now(),
    ended_at TEXT,
    PRIMARY KEY (org_id, user_id)
);

CREATE TABLE org_domains (
    org_id TEXT NOT NULL REFERENCES orgs(id),
    domain TEXT NOT NULL,
    verify_token TEXT NOT NULL,
    verified_at TEXT,
    auto_join TEXT NOT NULL DEFAULT 'off',     -- off|request|join
    PRIMARY KEY (org_id, domain)
);
CREATE UNIQUE INDEX ux_org_domains_verified ON org_domains(domain) WHERE verified_at IS NOT NULL;

CREATE TABLE idps ( ... as in 5.1 ... );

CREATE TABLE invites (
    id TEXT PRIMARY KEY, org_id TEXT NOT NULL, email TEXT NOT NULL,
    org_role TEXT NOT NULL, workspace_roles_json TEXT NOT NULL DEFAULT '{}',
    token_hash TEXT NOT NULL, invited_by TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT agd_now(), expires_at TEXT NOT NULL, accepted_at TEXT, revoked_at TEXT
);

CREATE TABLE sessions (
    id TEXT PRIMARY KEY,                       -- sha256(cookie value)
    user_id TEXT NOT NULL REFERENCES users(id),
    active_org_id TEXT,
    auth_method TEXT NOT NULL,                 -- password|google|microsoft|github|oidc|saml
    idp_id TEXT,
    assurance TEXT NOT NULL,                   -- password|mfa|sso
    fresh_until TEXT NOT NULL,
    ip TEXT NOT NULL DEFAULT '', user_agent TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT agd_now(), last_seen_at TEXT NOT NULL DEFAULT agd_now(),
    expires_at TEXT NOT NULL, revoked_at TEXT, revoked_reason TEXT
);
CREATE INDEX idx_sessions_user ON sessions(user_id, created_at DESC);

CREATE TABLE auth_tokens (                      -- email verify, reset, email change, pre-login state
    id TEXT PRIMARY KEY, kind TEXT NOT NULL, user_id TEXT, payload_json TEXT NOT NULL DEFAULT '{}',
    token_hash TEXT NOT NULL UNIQUE, expires_at TEXT NOT NULL, used_at TEXT
);

CREATE TABLE saml_assertion_ids (id TEXT PRIMARY KEY, idp_id TEXT NOT NULL, seen_at TEXT NOT NULL);

CREATE TABLE recovery_codes (user_id TEXT NOT NULL, code_hash TEXT NOT NULL, used_at TEXT, PRIMARY KEY (user_id, code_hash));

CREATE TABLE api_keys (
    id TEXT PRIMARY KEY, org_id TEXT NOT NULL, owner_user_id TEXT NOT NULL,
    name TEXT NOT NULL, key_prefix TEXT NOT NULL, key_hash TEXT NOT NULL UNIQUE,
    scopes_json TEXT NOT NULL DEFAULT '["read"]', workspace_id TEXT,
    created_at TEXT NOT NULL DEFAULT agd_now(), expires_at TEXT, last_used_at TEXT, disabled_at TEXT
);

CREATE TABLE login_attempts (email TEXT NOT NULL, ip TEXT NOT NULL, at TEXT NOT NULL, ok BOOLEAN NOT NULL);
CREATE INDEX idx_login_attempts ON login_attempts(email, at DESC);
```

Workspaces: the `workspaces` table since phase 6 (migration 019: `id`, `org_id`, `name`, `color`, `projects_json`, `seq`, `created_at`, `archived_at`), plus `ingest_tokens` and `org_id` on `errors`, `messages`, `n8n_events` and `otel_spans`. Before that, `config.json["workspaces"][]` with `org_id` stamped `'default'`.

Data migration on first boot in `local`/`cloud`: `users.json` entries -> `users` + `user_emails(primary, unverified)` + `identities(password, legacy hash)`; `api_keys.json` -> `api_keys` under org `default`; `AGD_EDGE_ADMINS` entries -> `users` with no identity (they can set a password through reset) and `owner` memberships on `default`. Idempotent; sources left in place.

## 9. Auth modes and deployment

### 9.1 `AGD_AUTH_MODE`

| Mode | Login | Who creates users | Signup | Billing | Default for |
|---|---|---|---|---|---|
| `edge` | today's behavior: trusted edge headers or admin token, no accounts | the proxy | no | no | existing installs where the var is unset and `config.json` exists |
| `local` | accounts in Postgres, password + MFA, org SSO allowed | setup wizard, then admins (invites, no email required: invite link shown on screen when SMTP is unset) | no | no (plan from license key) | fresh installs |
| `cloud` | as `local` plus signup, social sign-in, multi-org, billing | self-service | yes | yes | the hosted product |

The three modes share one code path; `edge` is `current_user` returning the header identity with `org = default`, `owner` for `AGD_EDGE_ADMINS`, `member` + workspace `operator` on `*` for anyone else. `AGD_REQUIRE_AUTH` keeps its meaning inside `edge` and is ignored elsewhere (always on).

### 9.2 Email delivery

`AGD_EMAIL_PROVIDER = smtp | resend | none`, `AGD_EMAIL_FROM`. Templates: verify, reset, invite, email-change (new and old), security notice (new identity linked, MFA changed, new login from unseen IP). `none` in `local` prints the link to the server log and shows it to the inviting admin.

### 9.3 Plans

`orgs.plan` and the plan catalog (`backend/plans.py`, replacing the tier map in `license.py`) gate: `sso_oidc`, `sso_saml`, `scim` (later), `audit_export`, `session_policy`, seat count, instance count. Gating uses the feature-profile switch mechanism (`features.py` resolution + path gate) with the plan as another layer under the profile. In `local` the plan comes from the license key. Billing provider integration (Stripe customer per org, seat = active membership excluding `billing`, trial 14d) is its own spec, `docs/specs/2026-10-29-billing.md` (DRAFT 2026-10-29); this one only reserves `billing_customer_id` and the `billing` role.

## 10. API

All under `/api/auth` unless noted. Public routes are rate-limited per IP.

| Route | Auth | Does |
|---|---|---|
| `POST /lookup {email}` | public | routing answer (5.2) |
| `POST /signup {email, password, display_name}` | public, `cloud` | creates pending user, sends verify |
| `POST /login {email, password}` | public | password step; may answer `mfa_required {challenge}` |
| `POST /mfa/verify {challenge, code}` | public | completes login |
| `GET /oidc/{org}/start`, `GET /oidc/{org}/callback` | public | org OIDC; `google`, `microsoft` as org for social |
| `GET /oauth/github/start`, `GET /oauth/github/callback` | public, `cloud` | GitHub sign-in (6.7) |
| `GET /saml/{org}/metadata`, `POST /saml/{org}/acs` | public | SAML |
| `POST /logout` | session | revoke + cookie clear (+ RP logout redirect) |
| `GET /me` | session | user, emails, identities, memberships, active org, assurance |
| `POST /org {org_id}` | session | switch active org |
| `GET/DELETE /sessions[/{id}]` | session | list and revoke |
| `POST /password/change`, `/password/forgot`, `/password/reset` | fresh / public / public | 6.5 |
| `POST /email/change`, `GET /email/confirm`, `GET /email/cancel` | fresh / public / public | 4.2 |
| `POST /mfa/enroll`, `/mfa/confirm`, `/mfa/disable`, `/mfa/recovery/regenerate` | fresh | 6.6 |
| `GET /verify?token=` | public | email verification |
| `POST /api/orgs` | session (`cloud`) | create org |
| `GET/PATCH /api/orgs/{org}` | admin | settings incl. `sso_mode`, `mfa_required`, session policy |
| `GET/POST/DELETE /api/orgs/{org}/members[/{user}]`, `PATCH ... {org_role, workspace_roles}` | admin | membership |
| `POST /api/orgs/{org}/members/{user}/mfa/reset`, `/sessions/revoke` | owner / admin | 6.6, 6.1 |
| `GET/POST/DELETE /api/orgs/{org}/invites[/{id}]`, `POST /api/auth/invites/accept` | admin / public | 4.4 |
| `GET/POST/DELETE /api/orgs/{org}/domains[/{domain}]`, `POST .../verify` | admin | DNS TXT `_agd-verify.<domain>` = token |
| `GET/PUT/DELETE /api/orgs/{org}/idp`, `POST .../test` | admin, fresh | 5.1; test = full login round trip in a popup, records `last_test_ok_at` |
| `GET/POST/DELETE /api/orgs/{org}/api-keys[/{id}]` | admin, fresh | replaces `/api/admin/api-keys` |

Frontend: `/login`, `/signup`, `/verify`, `/reset`, `/invite/{token}`, `/login/sso/{org}`, Settings > Account (emails, identities, password, MFA, sessions), Settings > Organization (general, members, invites, domains, SSO, API keys). The existing `settings-*.js` pattern.

Audit events (`backend/audit.py`): `auth.login.ok|fail|locked`, `auth.logout`, `auth.session.revoked`, `auth.signup`, `auth.email.verified|change_requested|changed|change_cancelled`, `auth.password.changed|reset_requested|reset`, `auth.mfa.enrolled|disabled|reset_by_admin|recovery_used`, `auth.identity.linked|relinked|removed`, `auth.sso.login|refused` (with reason), `org.created|updated|deleted`, `org.member.invited|joined|updated|removed|email_changed`, `org.domain.added|verified|removed`, `org.idp.created|updated|removed|tested`, `org.sso_mode.changed`, `org.api_key.created|disabled`. Actor carries `user_id`, `org_id`, `auth_method`.

## 11. Phases

| Phase | Ships | Depends on |
|---|---|---|
| 0 | **LANDED 2026-10-24.** migration 015, `users`/`orgs`/`memberships` with org `default`, `AGD_AUTH_MODE` with `edge` as the only behavior change being the CORS tightening, data migration from `users.json` and `api_keys.json`, `current_user` returning the new shape. `backend/auth/` (`mode`, `cors`, `store`, `bootstrap`), `tests/test_auth_phase0.py` | nothing |
| 1 | **LANDED 2026-10-24.** `local` mode: setup wizard owner, password login, sessions, CSRF, lockout, reset, email verification, email change, Argon2id with PBKDF2 rehash, Settings > Account, Settings > Organization (members, invites, API keys), workspace roles on memberships, API keys table as the live path. `backend/auth/{passwords,sessions,limits,emails,middleware,access,router,orgs_router,api_keys}.py`, `frontend/login.html` + `js/login.js`, `views/settings-account.js`, `views/settings-org.js`, `tests/test_auth_phase1.py` | 0, email provider |
| 2 | **LANDED 2026-10-24.** Org OIDC (authorization code + PKCE, state in a single-use row bound to a pre-login cookie, nonce, JWKS with `kid`-miss refresh), verified domains by DNS TXT, lookup routing, JIT, group role map with `managed_by: idp`, `sso_mode` with prerequisites and confirm, break-glass owners, SSO step-up, per-org session policy, IdP test round trip, pending list, RP-initiated logout. `backend/auth/{domains,idps,oidc,sso,oidc_router}.py`, migration 016, Settings › Organization (domains, SSO, pending), `tests/test_auth_phase2.py` | 1 |
| 3 | **LANDED 2026-10-27.** SAML 2.0 SP on python3-saml / xmlsec: signed AuthnRequest (HTTP-Redirect), POST-binding ACS with signature, audience, destination, `InResponseTo`, timestamp (per-IdP skew) and replay checks, IdP-initiated responses behind `allow_idp_initiated` with a 5-minute freshness window, SP metadata endpoint, metadata import by URL or XML, SP key pair in the secret store, single logout both ways (signed, redirect binding), step-up and test purposes through a same-site `finish` hop. `backend/auth/{saml,saml_router,sso_web}.py`, migration 017, Settings › Organization protocol switch, `tests/test_auth_phase3.py` | 2 |
| 4 | **LANDED 2026-10-27.** `cloud` mode: self-service signup with email confirmation (pending accounts purged after 7 days), social sign-in (Google and Microsoft as synthetic IdPs through the OIDC code path, GitHub over OAuth2 with the verified primary address), identity linking from the account page, personal org on first login, several orgs per user with `POST /api/auth/org` switching and a sidebar switcher, `POST /api/orgs` and leave, plans catalog (`backend/plans.py`: free, team, business, enterprise; `trial` is business for 14 days) gating SSO, session policy and seats, the `billing` role held to the org and account pages. Migration 018, `backend/auth/{social,social_router,orgs}.py`, `tests/test_auth_phase4.py` | 1; billing spec for the rest |
| 5 | **LANDED 2026-10-27.** TOTP (pyotp, 30 s, 6 digits, one step of skew), secret Fernet-encrypted on the user row, enrollment confirmed by a code and signing out other sessions, ten Argon2id-hashed single-use recovery codes with regenerate, login challenge (`mfa_required {challenge}` then `POST /mfa/verify`) under the account lockout, step-up with password plus code, `orgs.mfa_required` admitting only enrolled or SSO sessions, owner reset of a member's factor. `backend/auth/mfa.py`, Settings › Account card with inline QR (segno), login page code step, `tests/test_auth_phase5.py` | 1; can run parallel to 2 |
| 6 | **LANDED 2026-10-28.** Hard tenancy: workspaces move to the `workspaces` table under their org (migration 019, `backend/workspace_records.py`, a process copy for the sync readers, the `config.json` entries imported once at boot), every org gets a home workspace, `all` under a session is the active org's instances (`backend/workspaces.py`: fleet-wide only when one org owns every workspace), another org's workspace or instance id is unknown (400 / 404, an app-level `instance_id` path guard), per-org ingest tokens (`ingest_tokens`, `POST /api/orgs/{org}/ingest-tokens`, Settings › Organization) with `org_id` stamped on `errors`, `messages`, `n8n_events` and `otel_spans` and filtered on read, org-held WebSocket events, the org on every audit line. `tests/test_auth_phase6.py` | 0; the workspaces spec section 9 |
| later | SCIM 2.0 (users + groups, token per org), WebAuthn, LDAP for `local`, per-org encryption key, login page branding, org deletion with export | 2, 3, 6 |

Phase 1 lands on the k3s lab and VM 103 stack in `local` mode; `edge` stays on any Access-fronted deployment until phase 2 proves SSO against Cloudflare Access for SaaS (the OIDC IdP the n8n identity module is already tested against) and Entra.

## 11a. Phase 1 deviations from the text above

- **Admin bearer stays valid in `local` mode** (section 7 said edge only). The Compose and Kubernetes stack bootstraps authenticate with `AGD_ADMIN_TOKEN` and API keys have no `admin` scope consumer yet; the token acts as a service principal with owner role until the stack scripts move to an `admin`-scoped key.
- **Fresh installs still default to `edge`** (section 9.1 said `local`). The default flips once the stack packages ship `AGD_AUTH_MODE=local` and their bootstraps run the setup route; until then an unset variable keeps every existing deployment unchanged.
- **`cloud` ran as `local`** with a startup warning until phase 4 landed (2026-10-27).
- **Lookup answers `password` for every address** in `local`; SSO routing arrives with phase 2.
- **IP rate limit is per process** (in memory), not shared across workers.
- **`/api/admin/api-keys` is kept** as a table-backed alias of `/api/orgs/default/api-keys` so existing callers keep working.

## 11b. Phase 2 deviations from the text above

- **JOSE is joserfc, not `authlib.jose`.** Authlib 1.8 deprecates its `jose` module in favour of joserfc (same author); PKCE still comes from Authlib. The protocol surface in section 5.2 is unchanged.
- **Email trust on first contact** (section 4.3 said `email_verified=true`): an org IdP's email claim is also trusted when its domain is one of the org's verified domains, because Entra and several others omit `email_verified`. Without either, the login is refused with `email_unverified`.
- **Membership needs JIT.** An existing account that the IdP asserts but that has no membership in the org lands in Pending unless `jit_provisioning` is on; a mapping match alone does not create a membership.
- **Mapping never demotes an owner.** A rule that matches an owner leaves the row as is.
- **RP-initiated logout sends `client_id` and `post_logout_redirect_uri`, no `id_token_hint`**; the ID token is not kept after validation. IdPs that insist on the hint show their own confirmation page.
- **`sso_mode`, break-glass and session policy are owner-only and need a fresh session** (section 10 listed `PATCH /api/orgs/{org}` as admin). Turning break-glass off ends the acting owner's own password session on its next request, which is the lockout the settings page warns about.
- **Direct IdP links use the org slug** (`/login/sso/default` in phase 2; slugs become meaningful with multi-org in phase 4). `/api/auth/org` (switching) arrived with phase 4; `choose` lookup answers are not needed (the login page lists the user's orgs after sign-in).
- **Pending is a table** (`sso_pending`, migration 016) keyed by org and email, with the asserted subject, name, groups and attempt count.

## 11c. Phase 3 deviations from the text above

- **Pre-login cookie binding is https-only for SAML.** The ACS is a cross-site POST, so the `agd_saml` state cookie is `SameSite=None; Secure` and is only required when the install runs under https; over plain http the single-use `RelayState` row plus `InResponseTo` carry the binding. OIDC keeps the Lax cookie because its callback is a GET.
- **Test and step-up finish on a same-site GET.** The session cookie is `SameSite=Lax` and absent from the IdP's POST, so the ACS stores the validated claims in a one-time `saml_result` token (2 minutes) and redirects to `/api/auth/saml/{org}/finish`, which has the cookie and completes the purpose.
- **IdP metadata is stored parsed, not as a secret.** `entity_id`, `sso_url`, `slo_url` and the signing certificates live in `idps.config_json`; only the SP private key goes to the secret store (`$SAML_SP_KEY_<org>`). The SP certificate is public and shown on the settings page.
- **Email trust** follows the phase 2 rule: SAML has no `email_verified`, so the address must be on one of the org's verified domains. An `emailAddress` NameID stands in when no email attribute is asserted; Entra, Okta and ADFS attribute names are tried when the mapped one is absent.
- **Single logout messages must be signed** on the redirect binding whichever way they travel, independent of `want_response_signed`; an unsigned LogoutRequest would otherwise let anyone end sessions by NameID. IdP-initiated logout revokes the sessions that match the NameID (and SessionIndex when given) at that IdP only.
- **One assertion ID store, swept on use.** `saml_assertion_ids` rows older than 24 hours are deleted on each ACS hit; there is no separate job.
- **The SP signs everything** (AuthnRequest, LogoutRequest, LogoutResponse) with a per-org self-signed certificate minted on first save, 10 years, rotated by deleting and recreating the provider.
- **No encrypted assertions yet.** The SP metadata advertises the signing certificate only; an IdP configured to encrypt is refused with `response_invalid`.

## 11d. Phase 5 deviations from the text above

- **Enrollment does not require a verified email** (section 4.1 listed it). A `local` install without a mail provider could never enroll; the security notices still go to the primary address when one is set.
- **The challenge survives wrong codes.** `POST /mfa/verify` leaves the challenge live on a bad code so the user is not sent back to the password step; each miss counts toward the account lockout (5 in 15 minutes) and the challenge expires after 5 minutes. A correct code consumes it.
- **`mfa_required` needs an enrolled owner.** Turning the policy on is refused with `enroll_first` when the acting owner's own session would not satisfy it, so the setting cannot lock out its author. Held members can still reach `/api/auth/*` (their account page) to enroll; everything else answers `403 mfa_enrollment_required`.
- **Owner reset also signs the member out** everywhere (`mfa_reset`), on top of the audit entry and the email.
- **The QR is inline SVG** rendered server-side (segno); no image service and no secret in a URL.

## 11e. Phase 4 deviations from the text above

- **Microsoft email trust.** Entra ID tokens carry no `email_verified`. The address is trusted when `xms_edov` is true or when it equals the `preferred_username` (the UPN, whose domain the tenant verified). Any other Microsoft `email` claim is refused with `email_unverified`. Multi-tenant apps assert a per-tenant issuer, so the synthetic Microsoft IdP accepts any `https://login.microsoftonline.com/<tenant id>/v2.0` issuer; org IdPs keep the exact match.
- **Social logins honour the account's second factor.** Section 6.6 scoped TOTP to password sign-in; a social login for an enrolled user is held at the login page's code step through the same `mfa_challenge` token (carried in the redirect URL, useless without the code) so a provider account cannot bypass AGD's own factor. Social sessions carry assurance `password`, satisfy `mfa_required` only when enrolled, and are closed by `sso_mode = required` like passwords (social is not org SSO).
- **A pending signup completes through any proof of the mailbox**: the verification link, a password reset, or a social login whose verified address matches.
- **Signup never says whether an address exists.** A taken address answers the same `202` and the mailbox gets a "you already have an account" notice with a reset link.
- **The personal org is created at first login, not at signup** (as 4.4 says), so an invite accepted before any login leaves the user with only the inviting org; the personal org appears on the first login that finds no membership.
- **Switching orgs** refuses with `step_up_required: sso` when the target requires SSO for the user's address and the session did not come from that org's IdP; owners with break-glass pass. Removal from the active org moves the session to another membership on the next request.
- **Plans gate the write, not the read.** `PUT /idp` is refused with `plan_required` (naming the cheapest plan that carries OIDC or SAML), session policy likewise; an IdP saved under a trial keeps working after the trial ends until it is edited. Seats count active memberships plus open invites, `billing` excluded. Instance limits are reported, not enforced (the license path still owns `can_add_instance`).
- **`billing` is enforced in the middleware**: a `billing` member's session answers `403 billing_role` on every `/api/*` route except `/api/auth/*`, `/api/orgs/*` and `/api/status`.
- **Workspace validation against the active org** (section 6.3) landed with phase 6; until then workspaces lived in `config.json` with `org_id` stamped `default`.
- **No org deletion, no plan changes, no invoices.** `orgs.plan` is set by hand or by the future billing integration (`docs/specs/2026-10-29-billing.md`, drafted 2026-10-29).

## 11f. Phase 6 deviations from the text above

- **Workspaces moved to Postgres, instances did not.** The `workspaces` table (org, name, colour, project mapping, creation order) is the record; `backend/config.py` keeps a process copy that `backend/workspace_records.py` refreshes after every write, so the sync readers every route calls (`get_workspaces`, `instance_ids_in`, `workspace_of`) keep their signatures. One process, one copy: a second worker needs its own refresh (none runs today). Instances stay in the encrypted `config.json` and name their workspace; the org of an instance is the org of its workspace. The file's workspace entries are imported once at boot under org `default` (flag `workspaces_imported`) and left in place.
- **`org_id` is stamped on ingest rows only**: `errors`, `messages`, `n8n_events`, `otel_spans`. Everything else keyed by an instance derives its org through the workspace and is filtered by the instance id set, which is the data-layer filter this phase tightens rather than a column per table. `errors` and `messages` are also read by org: an org's `all` view includes its rows that name no instance; a workspace view hides them.
- **`all` is fleet-wide only when one org owns every workspace.** A single-org `local` install and `edge` mode keep their output byte for byte, legacy rows included; the first second org narrows every session's `all` to its own instances.
- **A member's unknown workspaces are 400, not 403.** Selecting a workspace off the membership, or another org's, answers the same `Unknown workspace` as a missing id, so a scope header cannot probe for ids.
- **The active instance stays global.** An ingest row inherits it only when the ingest org owns it; a route reached with another org's `instance_id` in the path is a 404 through an app-level dependency rather than a check per route.
- **Provisioned instances keep the install-wide OTel token.** The Docker and Kubernetes deployers still export `AGD_OTEL_TOKEN`; per-org tokens are for operator-configured instances. Tenant-scoped provisioning waits for the host and cluster registries to carry an org (workspaces spec phase 3).
- **Cloud mode refuses tokenless ingest.** `local` and `edge` keep the open-on-a-trusted-LAN default when no install token is set.
- **Still shared across orgs**: secret resolution, module installs, the Harness vault, the n8n credential mirror, Docker hosts and clusters. The per-org encryption key (section 14, open decision 2) is not reserved.

## 12. Implementation choices

- **In-house over a broker.** WorkOS or Auth0 would hand over OIDC, SAML and SCIM in days, and add a third party to every customer login, a per-connection fee that the plan price has to carry, and a dependency a self-hosted `local` install cannot have. The identity store is ours either way; the protocol code is Authlib (OIDC, OAuth) and python3-saml (SAML, xmlsec). Decided 2026-10-24: SAML in-house, no broker fallback planned.
- **Server-side sessions over JWT.** Revocation, admin visibility and per-org policy all need a row. One indexed read per request is cheap; the frontend is same-origin and never needs a bearer token.
- **Email as key, not username.** The `username` column is gone. Display name is free text.
- **Org before user-level isolation.** Phase 0 creates one org and nothing changes for an existing install. The schema is multi-org from the first migration so phase 4 adds rows, not columns.
- **New package `backend/auth/`:** `models.py`, `sessions.py`, `passwords.py`, `mfa.py`, `emails.py`, `router.py`, `providers/{oidc,saml,social}.py`, `orgs/` for the org routes. `auth_gate.py` and `roles.py` become thin adapters over it and keep their public names.
- **Deps added:** `argon2-cffi`, `authlib`, `python3-saml` (phase 3, needs `xmlsec` system lib; the Dockerfile adds `libxmlsec1-dev`), `pyotp` (phase 5).

## 13. Tests

- Unit: email normalization and uniqueness across kinds; identity resolution table (4.3) including subject drift and unverified social email; lookup routing matrix; role resolution (org role x workspace roles x scope); session lifetimes and revocation cascades; Argon2id verify + PBKDF2 rehash; lockout schedule; HIBP unreachable path.
- Protocol: OIDC against a local mock IdP (Authlib test server) covering nonce mismatch, expired token, `kid` rotation, missing email; SAML against signed fixtures covering bad signature, replayed assertion, skew, unsolicited response on/off.
- Integration: `edge` mode byte-for-byte parity with today's `test_auth_gate.py` and module-identity tests; `local` setup wizard to first login; invite accept with and without an existing account; `sso_required` flip refused without a passing test; break-glass owner login under IdP down; org removal revokes sessions and disables keys.
- Security: CSRF (missing and foreign Origin), cookie flags, no account enumeration on `lookup`/`forgot`/`signup` (timing and body equality), reset token single use, `__Host-` prefix under HTTPS.

## 14. Decisions

Resolved 2026-10-24 (The maintainer):

1. Password login stays in `cloud`. Section 6.5 applies as written.
2. Social sign-in: Google, Microsoft and GitHub.
3. SAML is built in-house (python3-saml), phase 3. No broker.

Still open:

1. Product name. Cookie name, SP entity id and email templates carry it; pick before phase 1 ships.
2. Per-org encryption key for the secret store. One install key is acceptable for `local`, not for `cloud` (workspaces spec 9). Scope for the hard-tenancy phase, decide now whether phase 0 reserves `orgs.kek_ref`.
