"""OIDC relying party: discovery, JWKS, authorization code + PKCE, ID token checks (spec section 5.2).

State is a single-use `auth_tokens` row (kind `oidc_state`, 10 minutes) that
also travels in a pre-login cookie, so the callback is bound to the browser
that started it. Discovery documents cache for an hour; the JWKS refreshes on
a `kid` miss. PKCE is Authlib's; JOSE is joserfc (Authlib's successor for JWT).
"""

from __future__ import annotations

import json
import logging
import re
import secrets
import time
from typing import Any
from urllib.parse import urlencode

import httpx
from authlib.oauth2.rfc7636 import create_s256_code_challenge
from joserfc import jwt
from joserfc.errors import InvalidKeyIdError, JoseError
from joserfc.jwk import KeySet

from backend.auth import idps, sessions
from backend.config import decrypt_value, resolve_ref

logger = logging.getLogger(__name__)

STATE_TTL = 600
DISCOVERY_TTL = 3600
JWKS_TTL = 3600
LEEWAY = 60
ALGS = ["RS256", "RS384", "RS512", "ES256", "ES384", "PS256"]
PURPOSES = ("login", "test", "stepup", "link")  # link: social identity attach (social_router)

_discovery: dict[str, tuple[float, dict[str, Any]]] = {}
_jwks: dict[str, tuple[float, Any]] = {}


class OidcError(Exception):
    """A failed round trip; `code` is what the login page or popup shows."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(code)
        self.code = code
        self.detail = detail


def client_factory() -> httpx.AsyncClient:
    """Outbound HTTP to the IdP. Tests swap this for an ASGI transport."""
    from backend import net

    return httpx.AsyncClient(timeout=10.0, follow_redirects=False, event_hooks=net.idp_fetch_hooks())


def clear_caches() -> None:
    _discovery.clear()
    _jwks.clear()


def state_cookie_name() -> str:
    return "__Host-agd_oidc" if sessions.is_https() else "agd_oidc"


def state_cookie_kwargs() -> dict[str, Any]:
    return {
        "key": state_cookie_name(),
        "httponly": True,
        "secure": sessions.is_https(),
        "samesite": "lax",
        "path": "/",
        "max_age": STATE_TTL,
    }


# ── discovery and keys ────────────────────────────────────────────────────────


async def discovery(cfg: dict[str, Any]) -> dict[str, Any]:
    url = cfg["discovery_url"]
    hit = _discovery.get(url)
    if hit and hit[0] > time.monotonic():
        return hit[1]
    async with client_factory() as http:
        try:
            r = await http.get(url)
            r.raise_for_status()
            doc = r.json()
        except Exception as e:
            raise OidcError("discovery_failed", str(e)[:200])
    if not isinstance(doc, dict) or not doc.get("authorization_endpoint") or not doc.get("token_endpoint"):
        raise OidcError("discovery_invalid", "authorization_endpoint or token_endpoint missing")
    if doc.get("issuer") and doc["issuer"].rstrip("/") != cfg["issuer"].rstrip("/") \
            and not _issuer_ok(cfg, doc["issuer"]):
        raise OidcError("issuer_mismatch", f"discovery says {doc['issuer']}")
    _discovery[url] = (time.monotonic() + DISCOVERY_TTL, doc)
    return doc


async def jwks(doc: dict[str, Any], *, force: bool = False):
    url = doc.get("jwks_uri")
    if not url:
        raise OidcError("discovery_invalid", "jwks_uri missing")
    hit = _jwks.get(url)
    if hit and hit[0] > time.monotonic() and not force:
        return hit[1]
    async with client_factory() as http:
        try:
            r = await http.get(url)
            r.raise_for_status()
            keyset = KeySet.import_key_set(r.json())
        except Exception as e:
            raise OidcError("jwks_failed", str(e)[:200])
    _jwks[url] = (time.monotonic() + JWKS_TTL, keyset)
    return keyset


# ── flow ──────────────────────────────────────────────────────────────────────


async def begin(
    db,
    *,
    idp: dict[str, Any],
    org_slug: str,
    purpose: str,
    next_path: str = "/",
    login_hint: str = "",
    session_id: str | None = None,
) -> tuple[str, str]:
    """Build the authorization URL. Returns (url, state); the state goes in the cookie too."""
    if purpose not in PURPOSES:
        raise OidcError("bad_purpose")
    cfg = idp["config"]
    doc = await discovery(cfg)
    nonce = secrets.token_urlsafe(24)
    verifier = secrets.token_urlsafe(48)
    payload = {
        "org_id": idp["org_id"], "org_slug": org_slug, "idp_id": idp["id"], "purpose": purpose,
        "next": next_path, "nonce": nonce, "verifier": verifier, "session_id": session_id,
    }
    state = await sessions.issue_token(db, "oidc_state", None, STATE_TTL, payload)
    params = {
        "response_type": "code",
        "client_id": cfg["client_id"],
        "redirect_uri": idps.redirect_uri(org_slug),
        "scope": cfg.get("scopes") or idps.DEFAULT_SCOPES,
        "state": state,
        "nonce": nonce,
        "code_challenge": create_s256_code_challenge(verifier),
        "code_challenge_method": "S256",
    }
    if cfg.get("prompt"):
        params["prompt"] = cfg["prompt"]
    if login_hint:
        params["login_hint"] = login_hint
    sep = "&" if "?" in doc["authorization_endpoint"] else "?"
    return f"{doc['authorization_endpoint']}{sep}{urlencode(params)}", state


async def finish(db, *, code: str, state: str, cookie_state: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Exchange the code and validate the ID token. Returns (state payload, claims)."""
    if not state or not cookie_state or not secrets.compare_digest(state, cookie_state):
        raise OidcError("state_mismatch")
    tok = await sessions.consume_token(db, "oidc_state", state)
    if tok is None:
        raise OidcError("state_invalid")
    payload = tok["payload"]
    idp = await idps.get_by_id(db, payload["idp_id"])
    if idp is None:
        raise OidcError("idp_removed")
    payload["idp"] = idp
    if not code:
        raise OidcError("code_missing")
    cfg = idp["config"]
    doc = await discovery(cfg)
    if idp["id"].startswith("social:"):
        secret = resolve_ref(cfg.get("client_secret_ref") or "")
        if not secret or secret.startswith("$"):
            raise OidcError("client_secret_unresolved")
    else:
        # Legacy global secret references have no verifiable tenant ownership.
        ciphertext = cfg.get("client_secret_ciphertext") or ""
        if not ciphertext.startswith("fernet:"):
            raise OidcError("client_secret_unresolved")
        try:
            secret = json.loads(decrypt_value(ciphertext))
        except ValueError:
            raise OidcError("client_secret_unresolved") from None
        if not isinstance(secret, str) or not secret:
            raise OidcError("client_secret_unresolved")
    data = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": idps.redirect_uri(payload["org_slug"]),
        "code_verifier": payload["verifier"],
        "client_id": cfg["client_id"],
    }
    async with client_factory() as http:
        try:
            r = await http.post(doc["token_endpoint"], data=data, auth=(cfg["client_id"], secret),
                                headers={"Accept": "application/json"})
        except Exception as e:
            raise OidcError("token_failed", str(e)[:200])
    if r.status_code != 200:
        # The endpoint is whatever the discovery document named; its body is not ours to relay.
        raise OidcError("token_rejected", f"HTTP {r.status_code}")
    body = r.json()
    id_token = body.get("id_token")
    if not id_token:
        raise OidcError("id_token_missing")
    claims = await _validate_id_token(id_token, cfg, doc, payload["nonce"])
    email_claim = idp["attribute_map"].get("email", "email")
    if not claims.get(email_claim) and body.get("access_token") and doc.get("userinfo_endpoint"):
        async with client_factory() as http:
            try:
                bearer = {"Authorization": f"Bearer {body['access_token']}"}
                u = await http.get(doc["userinfo_endpoint"], headers=bearer)
                if u.status_code == 200 and isinstance(u.json(), dict):
                    claims = {**u.json(), **claims}
            except Exception as e:
                logger.info("userinfo failed: %s", e)
    return payload, claims


_MS_TENANT_ISSUER = re.compile(r"^https://login\.microsoftonline\.com/[0-9a-f-]{36}/v2\.0$")


def _issuer_ok(cfg: dict[str, Any], issuer: str) -> bool:
    """Multi-tenant Microsoft apps: the issuer carries the user's tenant id (social sign-in only)."""
    if not cfg.get("issuer_any_tenant"):
        return False
    issuer = str(issuer or "").rstrip("/")
    return bool(_MS_TENANT_ISSUER.match(issuer)) or "{tenantid}" in issuer


async def _validate_id_token(id_token: str, cfg: dict[str, Any], doc: dict[str, Any], nonce: str) -> dict[str, Any]:
    iss_rule: dict[str, Any] = {"essential": True, "value": cfg["issuer"]}
    if cfg.get("issuer_any_tenant"):
        iss_rule = {"essential": True}  # checked against the tenant pattern below
    registry = jwt.JWTClaimsRegistry(
        leeway=LEEWAY,
        iss=iss_rule,
        aud={"essential": True, "value": cfg["client_id"]},
        nonce={"essential": True, "value": nonce},
        sub={"essential": True},
        exp={"essential": True},
        iat={"essential": True},
    )
    keyset = await jwks(doc)
    for attempt in (1, 2):
        try:
            token = jwt.decode(id_token, keyset, algorithms=ALGS)
            registry.validate(token.claims)
            iss = str(token.claims.get("iss") or "")
            if cfg.get("issuer_any_tenant") and iss.rstrip("/") != cfg["issuer"].rstrip("/") \
                    and not _issuer_ok(cfg, iss):
                raise OidcError("id_token_invalid", f"issuer {iss} is not a Microsoft tenant")
            return dict(token.claims)
        except InvalidKeyIdError:
            if attempt == 2:
                raise OidcError("id_token_invalid", "unknown signing key")
            keyset = await jwks(doc, force=True)
        except JoseError as e:
            raise OidcError("id_token_invalid", f"{e.__class__.__name__}: {e.description or e.error}")
        except Exception as e:
            raise OidcError("id_token_invalid", str(e)[:200])
    raise OidcError("id_token_invalid")


async def logout_url(idp: dict[str, Any], post_logout: str) -> str | None:
    """RP-initiated logout URL when the IdP advertises one and the org turned it on."""
    if not idp.get("rp_logout"):
        return None
    try:
        doc = await discovery(idp["config"])
    except OidcError:
        return None
    end = doc.get("end_session_endpoint")
    if not end:
        return None
    params = {"client_id": idp["config"]["client_id"], "post_logout_redirect_uri": post_logout}
    sep = "&" if "?" in end else "?"
    return f"{end}{sep}{urlencode(params)}"
