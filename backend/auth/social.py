"""Social sign-in: Google, Microsoft (OIDC) and GitHub (OAuth2), cloud mode only (spec section 6.7).

Google and Microsoft are synthetic IdPs (`social:<provider>`) run through the
org OIDC code path with the provider id as the "org" in the callback URL.
GitHub has no ID token: identity is `GET /user` id, email the primary
verified address from `GET /user/emails`. A verified email is required from
all three. No domain enforcement, role mapping or JIT: a social login that
matches no identity links by verified email, else creates the account.
"""

from __future__ import annotations

import logging
import secrets
from typing import Any
from urllib.parse import urlencode

import httpx

from backend.auth import idps, mode, sessions, store
from backend.auth.sessions import now_str
from backend.config import resolve_ref, settings
from backend.db import Database

logger = logging.getLogger(__name__)

STATE_TTL = 600
PURPOSES = ("login", "link", "stepup")
METHODS = ("google", "microsoft", "github")
MS_CONSUMER_TENANT = "9188040d-6c67-4c5b-b112-36a304b66dad"

PROVIDERS: dict[str, dict[str, Any]] = {
    "google": {
        "label": "Google", "kind": "oidc", "issuer": "https://accounts.google.com",
        "discovery_url": "https://accounts.google.com/.well-known/openid-configuration",
        "scopes": "openid email profile", "prompt": "select_account",
    },
    "microsoft": {
        "label": "Microsoft", "kind": "oidc", "issuer": "https://login.microsoftonline.com/{tenant}/v2.0",
        "discovery_url": "https://login.microsoftonline.com/{tenant}/v2.0/.well-known/openid-configuration",
        "scopes": "openid email profile", "prompt": "select_account", "issuer_any_tenant": True,
    },
    "github": {
        "label": "GitHub", "kind": "oauth",
        "authorize_url": "https://github.com/login/oauth/authorize",
        "token_url": "https://github.com/login/oauth/access_token",
        "api_url": "https://api.github.com", "scopes": "read:user user:email",
    },
}


class SocialError(Exception):
    def __init__(self, code: str, detail: str = ""):
        super().__init__(code)
        self.code = code
        self.detail = detail


def client_factory() -> httpx.AsyncClient:
    """Outbound HTTP to GitHub. Tests swap this for an ASGI transport."""
    return httpx.AsyncClient(timeout=10.0, follow_redirects=False)


def _creds(provider: str) -> tuple[str, str]:
    cid = getattr(settings, f"agd_social_{provider}_client_id", "") or ""
    secret = getattr(settings, f"agd_social_{provider}_client_secret", "") or ""
    return cid.strip(), secret.strip()


def enabled(provider: str) -> bool:
    if provider not in PROVIDERS or not mode.is_cloud():
        return False
    cid, secret = _creds(provider)
    return bool(cid and secret)


def is_social(slug: str) -> bool:
    return slug in PROVIDERS


def start_path(provider: str, purpose: str | None = None) -> str:
    kind = PROVIDERS[provider]["kind"]
    path = "/api/auth/oauth/github/start" if kind == "oauth" else f"/api/auth/oidc/{provider}/start"
    return f"{path}?purpose={purpose}" if purpose else path


def configured() -> list[dict[str, Any]]:
    """Buttons for the login page: providers with credentials, in catalog order."""
    return [{"id": p, "label": PROVIDERS[p]["label"], "start": start_path(p)} for p in METHODS if enabled(p)]


def synthetic_idp(provider: str) -> dict[str, Any] | None:
    """An IdP-shaped dict for the OIDC code path (never a row)."""
    spec = PROVIDERS.get(provider)
    if spec is None or spec["kind"] != "oidc" or not enabled(provider):
        return None
    cid, secret = _creds(provider)
    tenant = (settings.agd_social_microsoft_tenant or "common").strip()
    return {
        "id": f"social:{provider}", "org_id": None, "kind": "oidc", "display_name": spec["label"],
        "enabled": True, "jit_provisioning": False, "rp_logout": False, "group_role_map": [],
        "attribute_map": dict(idps.DEFAULT_ATTRIBUTES),
        "config": {
            "issuer": spec["issuer"].format(tenant=tenant),
            "discovery_url": spec["discovery_url"].format(tenant=tenant),
            "client_id": cid, "client_secret_ref": secret, "scopes": spec["scopes"], "prompt": spec["prompt"],
            "issuer_any_tenant": bool(spec.get("issuer_any_tenant")),
        },
    }


def idp_for_id(idp_id: str) -> dict[str, Any] | None:
    if idp_id.startswith("social:"):
        return synthetic_idp(idp_id.split(":", 1)[1])
    return None


# ── claims to a person ────────────────────────────────────────────────────────


def who_from_oidc(provider: str, claims: dict[str, Any]) -> dict[str, Any]:
    """{subject, email, name, email_verified} with the provider's notion of a verified address."""
    email_raw = str(claims.get("email") or "")
    email = store.normalize_email(email_raw) if store.is_email(email_raw) else ""
    verified = claims.get("email_verified") is True
    if provider == "microsoft" and email and not verified:
        # Entra asserts no email_verified. Trust the tenant-verified UPN, or the optional xms_edov claim.
        upn = str(claims.get("preferred_username") or "").lower()
        verified = bool(claims.get("xms_edov")) or (store.is_email(upn) and store.normalize_email(upn) == email)
    return {
        "subject": str(claims.get("sub") or ""), "email": email,
        "name": str(claims.get("name") or claims.get("given_name") or "").strip(), "email_verified": verified,
    }


async def resolve(db: Database, provider: str, who: dict[str, Any]) -> dict[str, Any]:
    """Identity by subject; else link by verified email; else create. Returns {user, created, linked}."""
    if not who["subject"]:
        raise SocialError("subject_missing")
    rows = await db.fetch(
        "SELECT user_id FROM identities WHERE provider = ? AND subject = ?", (provider, who["subject"])
    )
    user = await store.get_user(db, rows[0]["user_id"]) if rows else None
    created = linked = False
    if user is None:
        if not who["email"]:
            raise SocialError("email_missing")
        if not who["email_verified"]:
            raise SocialError("email_unverified", who["email"])
        user = await store.user_by_email(db, who["email"])
        if user is None:
            uid = await store.create_user(
                db, display_name=who["name"] or who["email"].split("@", 1)[0], email=who["email"], verified=True
            )
            user = await store.get_user(db, uid)
            created = True
        else:
            linked = True
            await db.execute(
                "UPDATE user_emails SET verified_at = COALESCE(verified_at, ?) WHERE email = ?",
                (now_str(), who["email"]),
            )
            if user.get("status") == "pending_verification":
                # The provider proved the mailbox; the pending password was never proven.
                await db.execute("DELETE FROM identities WHERE user_id = ? AND provider = 'password'", (user["id"],))
                await sessions.void_tokens(db, "verify", user["id"])
                await db.execute("UPDATE users SET status = 'active' WHERE id = ?", (user["id"],))
                user["status"] = "active"
        await db.execute(
            "INSERT INTO identities (id, user_id, provider, subject, last_used_at) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT (provider, subject) DO NOTHING",
            (store.new_id("id"), user["id"], provider, who["subject"], now_str()),
        )
    if user.get("status") != "active":
        raise SocialError("user_disabled")
    await db.execute(
        "UPDATE identities SET last_used_at = ? WHERE provider = ? AND subject = ?",
        (now_str(), provider, who["subject"]),
    )
    await db.execute("UPDATE users SET last_login_at = ? WHERE id = ?", (now_str(), user["id"]))
    return {"user": user, "created": created, "linked": linked}


async def link(db: Database, provider: str, who: dict[str, Any], user_id: str) -> None:
    """Attach a provider identity to the signed-in user (settings page). The subject must be free."""
    if not who["subject"]:
        raise SocialError("subject_missing")
    rows = await db.fetch(
        "SELECT user_id FROM identities WHERE provider = ? AND subject = ?", (provider, who["subject"])
    )
    if rows and rows[0]["user_id"] != user_id:
        raise SocialError("identity_taken")
    if not rows:
        await db.execute(
            "INSERT INTO identities (id, user_id, provider, subject, last_used_at) VALUES (?, ?, ?, ?, ?)",
            (store.new_id("id"), user_id, provider, who["subject"], now_str()),
        )


async def belongs_to(db: Database, provider: str, who: dict[str, Any], user_id: str) -> bool:
    rows = await db.fetch(
        "SELECT user_id FROM identities WHERE provider = ? AND subject = ?", (provider, who["subject"])
    )
    return bool(rows) and rows[0]["user_id"] == user_id


# ── GitHub (OAuth2, no ID token) ──────────────────────────────────────────────


def github_redirect_uri() -> str:
    return f"{idps.public_url()}/api/auth/oauth/github/callback"


async def github_begin(db: Database, *, purpose: str, next_path: str, session_id: str | None) -> tuple[str, str]:
    """Authorization URL plus the state (also set as the pre-login cookie)."""
    if purpose not in PURPOSES:
        raise SocialError("bad_purpose")
    cid, _ = _creds("github")
    payload = {"provider": "github", "purpose": purpose, "next": next_path, "session_id": session_id}
    state = await sessions.issue_token(db, "oauth_state", None, STATE_TTL, payload)
    spec = PROVIDERS["github"]
    params = {"client_id": cid, "redirect_uri": github_redirect_uri(), "scope": spec["scopes"], "state": state,
              "allow_signup": "true"}
    return f"{spec['authorize_url']}?{urlencode(params)}", state


async def github_finish(db: Database, *, code: str, state: str, cookie_state: str) -> tuple[dict, dict]:
    """Exchange the code, read the user and the verified primary email. Returns (state payload, who)."""
    if not state or not cookie_state or not secrets.compare_digest(state, cookie_state):
        raise SocialError("state_mismatch")
    tok = await sessions.consume_token(db, "oauth_state", state)
    if tok is None or tok["payload"].get("provider") != "github":
        raise SocialError("state_invalid")
    if not code:
        raise SocialError("code_missing")
    cid, secret = _creds("github")
    secret = resolve_ref(secret)
    if not secret or secret.startswith("$"):
        raise SocialError("client_secret_unresolved")
    spec = PROVIDERS["github"]
    data = {"client_id": cid, "client_secret": secret, "code": code, "redirect_uri": github_redirect_uri()}
    async with client_factory() as http:
        try:
            r = await http.post(spec["token_url"], data=data, headers={"Accept": "application/json"})
        except Exception as e:
            raise SocialError("token_failed", str(e)[:200])
        if r.status_code != 200 or not isinstance(r.json(), dict) or not r.json().get("access_token"):
            raise SocialError("token_rejected", r.text[:200])
        bearer = {"Authorization": f"Bearer {r.json()['access_token']}", "Accept": "application/vnd.github+json"}
        try:
            u = await http.get(f"{spec['api_url']}/user", headers=bearer)
            e = await http.get(f"{spec['api_url']}/user/emails", headers=bearer)
        except Exception as ex:
            raise SocialError("userinfo_failed", str(ex)[:200])
    if u.status_code != 200 or not isinstance(u.json(), dict) or u.json().get("id") is None:
        raise SocialError("userinfo_failed", u.text[:200])
    profile = u.json()
    emails = e.json() if e.status_code == 200 and isinstance(e.json(), list) else []
    valid = [x for x in emails if isinstance(x, dict) and store.is_email(str(x.get("email")))]
    verified = [x for x in valid if x.get("verified")]
    chosen = next((x for x in verified if x.get("primary")), verified[0] if verified else None)
    if chosen is None:
        chosen = next((x for x in valid if x.get("primary")), valid[0] if valid else None)  # named in the refusal
    who = {
        "subject": str(profile["id"]),
        "email": store.normalize_email(chosen["email"]) if chosen else "",
        "name": str(profile.get("name") or profile.get("login") or "").strip(),
        "email_verified": bool(chosen and chosen.get("verified")),
    }
    return tok["payload"], who
