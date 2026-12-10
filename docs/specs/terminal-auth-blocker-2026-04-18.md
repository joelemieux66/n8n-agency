# Terminal auth — P0 blocker for Pro billing gate

**Status:** open — blocks any Pro tier activation in production.
**Severity:** P0 (privilege escalation to paying customers if unfixed).
**Opened:** 2026-04-18.
**Source:** `docs/specs/second-brain-integration-2026-04-18.md` §7, Risk #2.

## Problem

The Terminal feature ships a ttyd sidecar that exposes a full bash shell
on host port **7681** with no authentication. Today this is acceptable
only because:

- No tester has terminal enabled in their license (Terminal is Pro-gated
  as of license gating commit 2026-04-18).
- The maintainer's local install binds 7681 to localhost-only.
- The beta LXCs don't expose 7681 publicly (no CF tunnel ingress rule).

The moment any of those conditions changes — a Pro subscription activates,
or someone adds a tunnel rule to test remote access, or the Terminal
frontend is reached over a LAN — **any network-adjacent actor can drive
the shell**. The shell has full claude-code, the operator's secrets
exported as env vars, and RW access to the dashboard-data volume. This
is a privilege escalation exploit waiting for a config change.

## Fix scope (2–4 hours)

1. **Reverse-proxy ttyd through the dashboard.** No direct 7681 exposure.
   Dashboard's FastAPI proxies `/terminal/` and the underlying WebSocket
   upgrade to `http://terminal:7681/` on the internal docker network.
2. **Per-session token.** Terminal view calls `POST /api/terminal/session`
   which mints a short-lived token tied to the authenticated user (CF
   Access identity from `Cf-Access-Authenticated-User-Email` header, or
   the in-app user session for self-hosted installs). Token is embedded
   in the proxied URL or passed as a WebSocket sub-protocol header.
3. **WebSocket upgrade handler verifies the token** before routing to
   ttyd. Reject on missing or expired token with a 401.
4. **Close port 7681 on the host.** `docker-compose.yml` stops publishing
   the port; ttyd is reachable only on the internal compose network.
5. **CF Access in front of `/terminal/*`** for beta LXC deployments. Same
   email-allowlist policy as the dashboard itself — defense in depth over
   the per-session token.

## Why it wasn't done in the 4h polish

- Pre-beta polish was scoped to <1h per item (license gating, telemetry,
  pitch, README, docstrings).
- Reverse-proxying WebSockets through FastAPI requires either `httpx-ws`
  or switching ttyd to a unix socket — both are real chunks of design work.
- Gating Terminal at the license layer buys us time: a Free-tier user can't
  open the Terminal view in the UI, and no Pro user exists in prod yet.

## Dependencies

- `httpx-ws` or `websockets` Python library as a proxy client.
- Optional: bind-mount a unix socket from ttyd container → dashboard for
  lower-overhead proxying (avoids a TCP hop inside the same compose stack).

## Acceptance criteria

- [ ] `docker-compose.yml` no longer publishes 7681 to the host.
- [ ] `GET /terminal/` returns a 401 when no valid session token is present.
- [ ] WebSocket upgrade to `/terminal/ws` with a valid token succeeds and
      streams PTY data from ttyd.
- [ ] Invalid or expired tokens 401 at the upgrade step, never proxy through.
- [ ] CF Access rule added for `beta*.ageniusdesk.com/terminal/*` (beta fleet).
- [ ] Telemetry `terminal_session_start` continues to fire.
- [ ] Existing `claude-code` + `agdctl` + MCP sync flow works unchanged
      from the operator's perspective.

## Do NOT do (in this work)

- Change the ttyd image itself — it's fine as a backend.
- Change the per-session tmux model — already working.
- Rework the iframe — keep the existing view, only the URL changes.

## Block until

No Pro tier checkout flow is live until this is complete. Confirm with
billing wire-up (Stripe webhook → `save_license_key`) that it rejects
any Pro key activation while `terminal` feature flag is enabled but this
ticket is open — or simpler: don't ship billing until this lands.
