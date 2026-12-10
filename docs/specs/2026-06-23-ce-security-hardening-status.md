# CE Security Hardening — Status Log

Date: 2026-06-23
Repo: ageniusdesk-ce (M:\Code\ageniusdesk-ce)
Context: remediation pass against an external security hardening review.
CE commit: single squashed `feat: AgeniusDesk Community Edition initial public
release` (HEAD `444a210` at time of writing), not pushed.

Numbering matches the review's finding table.

## Completed

| # | Finding | What was done | Where |
|---|---------|---------------|-------|
| 1 | CORS allows all origins | Origins now configurable via `AGD_CORS_ORIGINS` (comma-separated). Default kept `*` to preserve behavior; operators restrict for browser-facing deploys. | `backend/main.py` `_cors_origins()`; `backend/config.py` |
| 3 | Admin token plaintext compare | Switched to constant-time `hmac.compare_digest`. | `backend/auth_gate.py` `_admin_token_ok` |
| 5 | No security headers | Middleware sends `X-Content-Type-Options: nosniff`, `X-Frame-Options: SAMEORIGIN`, `Referrer-Policy: strict-origin-when-cross-origin`, and `Strict-Transport-Security` only when the request is HTTPS. CSP is **opt-in** via `AGD_CSP` (see note below). | `backend/main.py` `security_headers` |
| 6 | WebSocket has no auth | `/ws` now requires an edge-auth identity header when `AGD_REQUIRE_AUTH=true`. No-op by default. Token-only mode does not gate WS (browsers can't set Authorization on a WS handshake); edge auth does. | `backend/main.py` websocket handler |
| 14 | No request size limit | Middleware rejects bodies over `AGD_MAX_REQUEST_BYTES` (default 25 MiB) with `413`, by Content-Length. | `backend/main.py` `limit_request_size` |
| 16 | Secrets file perms not enforced | `chmod 600` on `.secret_key`, `secrets.json`, `config.json`, `secret_scope.json` at startup (effective on the Linux container/host). | `backend/config.py` `harden_file_permissions`, called in `main.py` lifespan |

### Decision (not a code "fix")

| # | Finding | Decision |
|---|---------|----------|
| 4 | Docker socket mounted by default | **Kept mounted by default** (Containers tab / one-click n8n must work out of the box). Documented the host-escape risk prominently: warning block in `docker-compose.yml` and a Security section in `docs/CONFIG.md`. Operators secure it via `AGD_REQUIRE_AUTH` / an auth proxy / trusted LAN, or remove the socket line to disable the tab. |

### Supporting docs updated

- `.env.example`: documented `AGD_CORS_ORIGINS`, `AGD_MAX_REQUEST_BYTES`, `AGD_CSP`, `AGD_ADMIN_TOKEN`, and the WS-auth behavior; included a recommended CSP value.
- `docs/CONFIG.md`: new "Security" table + Docker-socket warning.

### Verified

Boot 200; headers present on `/`; HSTS correctly absent over HTTP; CSP correctly
absent until set; oversized request → 413; normal requests → 200; app UI loads
with zero console errors.

## Outstanding

### P0
- **#2 Rate limiting** — none on `/api/*`. Needs `slowapi` or a custom middleware.
- **#7 Secret scope not enforced in resolver** — `secret_scope.json` is consulted
  only by the n8n credential mirror, not by `_resolve_secret_ref`. Document
  clearly; optionally enforce in the resolver for defense-in-depth.

### P1
- **#8 Instance URL validation** — `n8n_proxy` accepts arbitrary instance URLs.
  Validate scheme; reject private/loopback IPs unless `AGD_ALLOW_PRIVATE_IPS=true`.
  (SSRF surface.)
- **#9 Audit logging** — no audit trail for privileged actions (admin, n8n
  credentials). Log user/action/timestamp/outcome to an `audit_log` table.
- **#10 API key pepper** — public API keys hashed with SHA-256, no server-side
  pepper. Add a pepper derived from `SECRET_KEY` before hashing. `public_api/auth.py`.
- **#11 Password complexity** — length-only. Add entropy/character-class checks.
- **#12 Session management** — no session tokens/rotation. (Lower value for the
  single-tenant, proxy-fronted model; see notes.)
- **#13 Error responses leak stack traces** — sanitize production error responses;
  keep full detail server-side only.

### P2
- **#15 TLS verify, no cert pinning** — partly addressed: `AGD_TLS_VERIFY` exists
  and is documented. Cert pinning not implemented.
- **#17 CSRF** — no CSRF protection on state-changing routes for browser clients.
- **#18 Webhook key scope** — webhook endpoints accept any valid API key; add a
  dedicated `webhook` scope separate from read/trigger.
- **#19 Dependency scanning in CI** — add `pip-audit`/`safety` to CI.
- **#20 Container recreate field validation** — validate template fields against a
  schema before `docker run`.

### P3
- **#21** automated secret rotation; **#22** 2FA (TOTP); **#23** admin IP allowlist
  (CIDR check in `auth_gate.py`); **#24** SRI on CDN assets; **#25**
  `/.well-known/security.txt`.

## Notes / pushback for the next reviewer

- **CSP (#5) is intentionally opt-in.** The editors load from CDNs
  (`cdn.jsdelivr.net`, `esm.sh`) and the music tab embeds arbitrary user-supplied
  origins. A strict default CSP breaks those features. A tested recommended policy
  ships in `.env.example`. Decide whether CE should ship a stricter default that
  drops/relaxes the music-embed feature.
- **Threat model is single-tenant self-host**, typically fronted by an auth proxy
  (Cloudflare Access) or on a trusted LAN. Under that model, **#12 (sessions)** and
  **#2 (rate limiting)** are lower leverage than **#8 (SSRF/URL validation)** and
  **#13 (error sanitization)**, which prevent footguns regardless of deployment.
- **#16 file perms** are best-effort and Linux-effective; no-op on Windows dev.
- Recommended next batch (high leverage, low risk): **#8, #13, #10, #19**.
