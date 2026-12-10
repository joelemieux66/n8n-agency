"""SAML 2.0 service provider on python3-saml (spec sections 5.1 to 5.3, 5.6).

SP-initiated: a signed AuthnRequest (HTTP-Redirect) whose ID is kept in a
single-use `auth_tokens` row (kind `saml_state`) that also rides in
RelayState; the ACS checks the response and assertion signatures,
`InResponseTo`, audience, destination and timestamps with the IdP's clock
skew, then records the assertion ID for 24 hours so a replay is refused.
IdP-initiated responses are accepted only when the org turned them on, and
must be fresh (5 minutes on IssueInstant). Single logout runs both ways.
"""

from __future__ import annotations

import datetime as dt
import logging
import secrets
from typing import Any

import httpx
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from onelogin.saml2.auth import OneLogin_Saml2_Auth
from onelogin.saml2.constants import OneLogin_Saml2_Constants
from onelogin.saml2.errors import OneLogin_Saml2_Error
from onelogin.saml2.idp_metadata_parser import OneLogin_Saml2_IdPMetadataParser
from onelogin.saml2.logout_request import OneLogin_Saml2_Logout_Request
from onelogin.saml2.settings import OneLogin_Saml2_Settings
from onelogin.saml2.utils import OneLogin_Saml2_Utils

from backend.auth import idps, sessions
from backend.config import resolve_ref

logger = logging.getLogger(__name__)

STATE_TTL = 600
RESULT_TTL = 120
SLO_TTL = 600
ASSERTION_ID_TTL_SEC = 24 * 3600
UNSOLICITED_MAX_AGE_SEC = 300
PURPOSES = ("login", "test", "stepup")
NAME_ID_FORMATS = {
    "unspecified": OneLogin_Saml2_Constants.NAMEID_UNSPECIFIED,
    "persistent": OneLogin_Saml2_Constants.NAMEID_PERSISTENT,
    "emailAddress": OneLogin_Saml2_Constants.NAMEID_EMAIL_ADDRESS,
    "transient": OneLogin_Saml2_Constants.NAMEID_TRANSIENT,
}
# Attribute names tried when the mapped one is absent (Entra, Okta, ADFS, Google conventions).
FALLBACK_ATTRIBUTES = {
    "email": ("email", "mail", "emailAddress", "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/emailaddress",
              "urn:oid:0.9.2342.19200300.100.1.3"),
    "name": ("name", "displayName", "http://schemas.microsoft.com/identity/claims/displayname",
             "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/name", "urn:oid:2.16.840.1.113730.3.1.241"),
    "groups": ("groups", "memberOf", "http://schemas.microsoft.com/ws/2008/06/identity/claims/groups",
               "http://schemas.xmlsoap.org/claims/Group"),
}


class SamlError(Exception):
    """A failed exchange; `code` is what the login page or popup shows."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(code)
        self.code = code
        self.detail = detail


def client_factory() -> httpx.AsyncClient:
    """Outbound HTTP for IdP metadata. Tests swap this for an ASGI transport."""
    from backend import net

    return httpx.AsyncClient(timeout=10.0, follow_redirects=True, event_hooks=net.idp_fetch_hooks())


def state_cookie_name() -> str:
    return "__Host-agd_saml" if sessions.is_https() else "agd_saml"


def state_cookie_kwargs() -> dict[str, Any]:
    # The ACS is a cross-site POST, so the cookie needs SameSite=None, which browsers only honour over https.
    https = sessions.is_https()
    return {
        "key": state_cookie_name(),
        "httponly": True,
        "secure": https,
        "samesite": "none" if https else "lax",
        "path": "/",
        "max_age": STATE_TTL,
    }


# ── SP identity ───────────────────────────────────────────────────────────────


def generate_sp_keypair(cn: str) -> tuple[str, str]:
    """A self-signed signing certificate for the SP (10 years). Returns (key PEM, cert PEM)."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn[:64])])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=3650))
        .sign(key, hashes.SHA256())
    )
    key_pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()
    return key_pem, cert.public_bytes(serialization.Encoding.PEM).decode()


def sp_urls(org_slug: str) -> dict[str, str]:
    base = idps.public_url()
    root = f"/api/auth/saml/{org_slug}"
    return {
        "entity_id": f"{base}{root}/metadata",
        "metadata": f"{base}{root}/metadata",
        "acs": f"{base}{root}/acs",
        "slo": f"{base}{root}/slo",
    }


def cert_fingerprint(pem: str) -> str:
    try:
        cert = x509.load_pem_x509_certificate(_pem(pem).encode())
    except Exception:
        return ""
    return cert.fingerprint(hashes.SHA256()).hex(":").upper()


def _pem(cert: str) -> str:
    """Accept a bare base64 body or a PEM block; return PEM."""
    body = OneLogin_Saml2_Utils.format_cert(cert, heads=False).strip()
    return OneLogin_Saml2_Utils.format_cert(body, heads=True)


def split_certs(blob: str) -> list[str]:
    """One or more PEM blocks (or a single bare body) to a list of bare bodies."""
    blob = (blob or "").strip()
    if not blob:
        return []
    if "-----BEGIN" not in blob:
        return [OneLogin_Saml2_Utils.format_cert(blob, heads=False).strip()]
    out = []
    for chunk in blob.split("-----BEGIN CERTIFICATE-----")[1:]:
        body = chunk.split("-----END CERTIFICATE-----")[0]
        body = "".join(body.split())
        if body:
            out.append(OneLogin_Saml2_Utils.format_cert(body, heads=False).strip())
    return out


# ── IdP metadata ──────────────────────────────────────────────────────────────


def parse_idp_metadata(xml: str, entity_id: str | None = None) -> dict[str, Any]:
    """IdP entity id, redirect-binding SSO and SLO URLs and signing certs from metadata XML."""
    try:
        parsed = OneLogin_Saml2_IdPMetadataParser.parse(xml, entity_id=entity_id or None)
    except Exception as e:
        raise SamlError("metadata_invalid", str(e)[:200])
    idp = (parsed or {}).get("idp") or {}
    sso = (idp.get("singleSignOnService") or {}).get("url", "")
    if not idp.get("entityId") or not sso:
        raise SamlError("metadata_invalid", "no entityID or redirect-binding SingleSignOnService")
    certs: list[str] = []
    multi = idp.get("x509certMulti") or {}
    for c in multi.get("signing") or []:
        certs.append(OneLogin_Saml2_Utils.format_cert(c, heads=False).strip())
    if idp.get("x509cert"):
        certs.append(OneLogin_Saml2_Utils.format_cert(idp["x509cert"], heads=False).strip())
    certs = list(dict.fromkeys(certs))
    if not certs:
        raise SamlError("metadata_invalid", "no signing certificate")
    return {
        "entity_id": idp["entityId"],
        "sso_url": sso,
        "slo_url": (idp.get("singleLogoutService") or {}).get("url", ""),
        "x509certs": certs,
    }


async def fetch_metadata(url: str) -> str:
    from backend import net

    if not url.startswith("https://") and not net.is_loopback_http(url):
        raise SamlError("metadata_url_invalid", "metadata_url must be https")
    async with client_factory() as http:
        try:
            r = await http.get(url, headers={"Accept": "application/samlmetadata+xml, application/xml, text/xml"})
            r.raise_for_status()
        except Exception as e:
            raise SamlError("metadata_fetch_failed", str(e)[:200])
    return r.text


# ── python3-saml wiring ───────────────────────────────────────────────────────


def _settings_dict(idp: dict[str, Any], org_slug: str, sp_key: str | None) -> dict[str, Any]:
    cfg = idp["config"]
    sp = sp_urls(org_slug)
    certs = cfg.get("x509certs") or []
    d: dict[str, Any] = {
        "strict": True,
        "debug": False,
        "sp": {
            "entityId": sp["entity_id"],
            "assertionConsumerService": {"url": sp["acs"], "binding": OneLogin_Saml2_Constants.BINDING_HTTP_POST},
            "singleLogoutService": {"url": sp["slo"], "binding": OneLogin_Saml2_Constants.BINDING_HTTP_REDIRECT},
            "NameIDFormat": NAME_ID_FORMATS.get(cfg.get("name_id_format") or "unspecified",
                                                OneLogin_Saml2_Constants.NAMEID_UNSPECIFIED),
            "x509cert": cfg.get("sp_cert") or "",
            "privateKey": sp_key or "",
        },
        "idp": {
            "entityId": cfg.get("entity_id") or "",
            "singleSignOnService": {"url": cfg.get("sso_url") or "",
                                    "binding": OneLogin_Saml2_Constants.BINDING_HTTP_REDIRECT},
            "x509certMulti": {"signing": certs, "encryption": certs},
        },
        "security": {
            "authnRequestsSigned": bool(sp_key),
            "logoutRequestSigned": bool(sp_key),
            "logoutResponseSigned": bool(sp_key),
            "wantAssertionsSigned": bool(cfg.get("want_assertions_signed", True)),
            "wantMessagesSigned": bool(cfg.get("want_response_signed", False)),
            "wantNameId": True,
            "wantAttributeStatement": False,
            "requestedAuthnContext": False,
            "rejectUnsolicitedResponsesWithInResponseTo": True,
            "signatureAlgorithm": OneLogin_Saml2_Constants.RSA_SHA256,
            "digestAlgorithm": OneLogin_Saml2_Constants.SHA256,
            "allowSingleLabelDomains": True,
        },
    }
    if cfg.get("slo_url"):
        d["idp"]["singleLogoutService"] = {"url": cfg["slo_url"],
                                           "binding": OneLogin_Saml2_Constants.BINDING_HTTP_REDIRECT}
    return d


def _request_data(path: str, get: dict | None = None, post: dict | None = None) -> dict[str, Any]:
    """python3-saml's view of the request, built from AGD_PUBLIC_URL so proxies cannot skew Destination."""
    base = idps.public_url() or "http://localhost"
    scheme, _, host = base.partition("://")
    return {
        "https": "on" if scheme == "https" else "off",
        "http_host": host,
        "script_name": path,
        "get_data": dict(get or {}),
        "post_data": dict(post or {}),
    }


def _sp_key(idp: dict[str, Any]) -> str:
    ref = idp["config"].get("sp_key_ref") or ""
    key = resolve_ref(ref) if ref else ""
    if not key or key.startswith("$"):
        raise SamlError("sp_key_unresolved", ref or "no sp_key_ref")
    return key


def _auth(idp: dict[str, Any], org_slug: str, path: str, get: dict | None = None,
          post: dict | None = None) -> OneLogin_Saml2_Auth:
    try:
        settings = _settings_dict(idp, org_slug, _sp_key(idp))
        return OneLogin_Saml2_Auth(_request_data(path, get, post), old_settings=settings)
    except SamlError:
        raise
    except OneLogin_Saml2_Error as e:
        raise SamlError("idp_config_invalid", str(e)[:200])


def sp_metadata_xml(idp: dict[str, Any], org_slug: str) -> str:
    settings = OneLogin_Saml2_Settings(_settings_dict(idp, org_slug, _sp_key(idp)), sp_validation_only=True)
    xml = settings.get_sp_metadata()
    errors = settings.validate_metadata(xml)
    if errors:
        raise SamlError("sp_metadata_invalid", ", ".join(errors)[:200])
    return xml.decode() if isinstance(xml, bytes) else xml


# ── SP-initiated login ────────────────────────────────────────────────────────


async def begin(
    db,
    *,
    idp: dict[str, Any],
    org_slug: str,
    purpose: str,
    next_path: str = "/",
    session_id: str | None = None,
) -> tuple[str, str]:
    """Build the signed AuthnRequest redirect. Returns (url, state); the state goes in RelayState and the cookie."""
    if purpose not in PURPOSES:
        raise SamlError("bad_purpose")
    auth = _auth(idp, org_slug, f"/api/auth/saml/{org_slug}/start")
    # The request ID is only known after login(); the state row is written with it and RelayState carries the state.
    state = secrets.token_urlsafe(32)
    try:
        url = auth.login(return_to=state)
    except OneLogin_Saml2_Error as e:
        raise SamlError("authn_request_failed", str(e)[:200])
    payload = {
        "org_id": idp["org_id"], "org_slug": org_slug, "idp_id": idp["id"], "purpose": purpose,
        "next": next_path, "request_id": auth.get_last_request_id(), "session_id": session_id,
    }
    await sessions.issue_token(db, "saml_state", None, STATE_TTL, payload, raw=state)
    return url, state


def clock_skew(idp: dict[str, Any]) -> int:
    skew = int(idp["config"].get("clock_skew_sec") or 120)
    return max(0, min(skew, 3600))


async def finish(
    db, *, idp: dict[str, Any], org_slug: str, form: dict[str, str], cookie_state: str
) -> tuple[dict[str, Any] | None, dict[str, Any], dict[str, Any]]:
    """Validate a SAMLResponse posted to the ACS.

    Returns (state payload or None for an IdP-initiated login, claims, session bits).
    """
    relay = (form.get("RelayState") or "").strip()
    payload = None
    request_id = None
    if relay:
        if sessions.is_https() and (not cookie_state or not secrets.compare_digest(relay, cookie_state)):
            raise SamlError("state_mismatch")
        tok = await sessions.consume_token(db, "saml_state", relay)
        if tok is None:
            raise SamlError("state_invalid")
        payload = tok["payload"]
        if payload.get("idp_id") != idp["id"]:
            raise SamlError("state_invalid", "state belongs to another IdP")
        request_id = payload.get("request_id")
    elif not idp["config"].get("allow_idp_initiated"):
        raise SamlError("unsolicited_refused", "IdP-initiated sign-in is off for this organization")
    if not form.get("SAMLResponse"):
        raise SamlError("response_missing")

    auth = _auth(idp, org_slug, f"/api/auth/saml/{org_slug}/acs", post=form)
    previous = OneLogin_Saml2_Constants.ALLOWED_CLOCK_DRIFT
    OneLogin_Saml2_Constants.ALLOWED_CLOCK_DRIFT = clock_skew(idp)
    try:
        auth.process_response(request_id=request_id)
    except OneLogin_Saml2_Error as e:
        raise SamlError("response_invalid", str(e)[:200])
    finally:
        OneLogin_Saml2_Constants.ALLOWED_CLOCK_DRIFT = previous
    if auth.get_errors():
        reason = auth.get_last_error_reason() or ", ".join(auth.get_errors())
        raise SamlError("response_invalid", str(reason)[:200])
    in_response_to = auth.get_last_response_in_response_to()
    if request_id is None and in_response_to:
        raise SamlError("response_invalid", "unsolicited response carries InResponseTo")
    if request_id is not None and in_response_to != request_id:
        raise SamlError("response_invalid", "InResponseTo does not match the AuthnRequest")
    if request_id is None:
        issued = auth.get_last_assertion_issue_instant()
        now = int(dt.datetime.now(dt.timezone.utc).timestamp())
        if issued is None or abs(now - int(issued)) > UNSOLICITED_MAX_AGE_SEC:
            raise SamlError("response_invalid", "unsolicited response is not fresh")
    assertion_id = auth.get_last_assertion_id()
    if not assertion_id:
        raise SamlError("response_invalid", "assertion has no ID")
    if not await _remember_assertion(db, idp["id"], assertion_id):
        raise SamlError("assertion_replayed")
    claims = to_claims(idp, auth)
    bits = {
        "name_id": auth.get_nameid() or "",
        "name_id_format": auth.get_nameid_format() or "",
        "session_index": auth.get_session_index() or "",
    }
    return payload, claims, bits


async def _remember_assertion(db, idp_id: str, assertion_id: str) -> bool:
    """True when first seen; False on replay. Old rows are swept on the way."""
    cutoff = sessions.ts(sessions.now_dt() - dt.timedelta(seconds=ASSERTION_ID_TTL_SEC))
    await db.execute("DELETE FROM saml_assertion_ids WHERE seen_at < ?", (cutoff,))
    res = await db.execute(
        "INSERT INTO saml_assertion_ids (id, idp_id, seen_at) VALUES (?, ?, ?) ON CONFLICT (id) DO NOTHING",
        (assertion_id[:255], idp_id, sessions.now_str()),
    )
    return bool(res.rowcount)


def to_claims(idp: dict[str, Any], auth: OneLogin_Saml2_Auth) -> dict[str, Any]:
    """Assertion attributes as the claims dict `sso.extract` reads: `sub` is the NameID.

    Single-valued attributes flatten to strings; the mapped email, name and
    groups names are filled from well-known alternatives when absent.
    """
    attrs = auth.get_attributes() or {}
    claims: dict[str, Any] = {}
    for k, v in attrs.items():
        if isinstance(v, list):
            claims[k] = v[0] if len(v) == 1 else list(v)
        else:
            claims[k] = v
    claims["sub"] = auth.get_nameid() or ""
    amap = idp["attribute_map"]
    for field, fallbacks in FALLBACK_ATTRIBUTES.items():
        mapped = amap.get(field) or field
        if claims.get(mapped) in (None, "", []):
            for alt in fallbacks:
                if claims.get(alt) not in (None, "", []):
                    claims[mapped] = claims[alt]
                    break
    email_key = amap.get("email") or "email"
    if not _looks_like_email(str(claims.get(email_key) or "")) and _looks_like_email(claims["sub"]):
        claims[email_key] = claims["sub"]  # emailAddress NameID and no email attribute
    groups_key = amap.get("groups") or "groups"
    if isinstance(claims.get(groups_key), str):
        claims[groups_key] = [claims[groups_key]]
    claims["email_verified"] = False  # SAML has no equivalent; trust comes from the verified domain
    return claims


def _looks_like_email(value: str) -> bool:
    from backend.auth import store

    return store.is_email(value or "")


# ── single logout ─────────────────────────────────────────────────────────────


async def logout_url(db, idp: dict[str, Any], org_slug: str, sess: dict[str, Any], post_logout: str) -> str | None:
    """SP-initiated SLO: a signed LogoutRequest to the IdP, or None when SLO is off or unsupported."""
    if not idp.get("rp_logout") or not idp["config"].get("slo_url") or not sess.get("idp_name_id"):
        return None
    try:
        auth = _auth(idp, org_slug, f"/api/auth/saml/{org_slug}/slo")
        relay = secrets.token_urlsafe(24)
        url = auth.logout(
            return_to=relay, name_id=sess["idp_name_id"], session_index=sess.get("idp_session_index") or None,
        )
    except (SamlError, OneLogin_Saml2_Error) as e:
        logger.info("saml logout request not built: %s", e)
        return None
    await sessions.issue_token(
        db, "saml_slo", sess.get("user_id"), SLO_TTL,
        {"request_id": auth.get_last_request_id(), "idp_id": idp["id"], "next": post_logout}, raw=relay,
    )
    return url


async def handle_slo(db, *, idp: dict[str, Any], org_slug: str, params: dict[str, str]) -> dict[str, Any]:
    """Process an IdP LogoutResponse (ends our SP-initiated SLO) or LogoutRequest (IdP-initiated).

    Returns {"redirect": url, "revoked": n, "kind": "response"|"request"}.
    """
    relay = (params.get("RelayState") or "").strip()
    if not params.get("Signature"):
        raise SamlError("slo_unsigned", "logout messages must carry a redirect-binding signature")
    if params.get("SAMLResponse"):
        tok = await sessions.consume_token(db, "saml_slo", relay) if relay else None
        if tok is None:
            raise SamlError("slo_state_invalid")
        auth = _auth(idp, org_slug, f"/api/auth/saml/{org_slug}/slo", get=params)
        try:
            auth.process_slo(keep_local_session=True, request_id=tok["payload"].get("request_id"))
        except OneLogin_Saml2_Error as e:
            raise SamlError("slo_invalid", str(e)[:200])
        if auth.get_errors():
            raise SamlError("slo_invalid", (auth.get_last_error_reason() or ", ".join(auth.get_errors()))[:200])
        return {"redirect": tok["payload"].get("next") or "/login?signed_out=1", "revoked": 0, "kind": "response"}
    if params.get("SAMLRequest"):
        auth = _auth(idp, org_slug, f"/api/auth/saml/{org_slug}/slo", get=params)
        try:
            xml = OneLogin_Saml2_Utils.decode_base64_and_inflate(params["SAMLRequest"])
            name_id = OneLogin_Saml2_Logout_Request.get_nameid(xml)
            indexes = OneLogin_Saml2_Logout_Request.get_session_indexes(xml)
            redirect = auth.process_slo(keep_local_session=True)
        except OneLogin_Saml2_Error as e:
            raise SamlError("slo_invalid", str(e)[:200])
        except Exception as e:
            raise SamlError("slo_invalid", str(e)[:200])
        if auth.get_errors():
            raise SamlError("slo_invalid", (auth.get_last_error_reason() or ", ".join(auth.get_errors()))[:200])
        revoked = await revoke_by_name_id(db, idp["id"], name_id, indexes)
        return {"redirect": redirect, "revoked": revoked, "kind": "request", "name_id": name_id}
    raise SamlError("slo_invalid", "no SAMLRequest or SAMLResponse")


async def revoke_by_name_id(db, idp_id: str, name_id: str, session_indexes: list[str] | None) -> int:
    if not name_id:
        return 0
    now = sessions.now_str()
    if session_indexes:
        marks = ", ".join("?" for _ in session_indexes)
        res = await db.execute(
            f"UPDATE sessions SET revoked_at = ?, revoked_reason = 'slo' WHERE idp_id = ? AND idp_name_id = ? "
            f"AND idp_session_index IN ({marks}) AND revoked_at IS NULL",
            (now, idp_id, name_id, *session_indexes),
        )
    else:
        res = await db.execute(
            "UPDATE sessions SET revoked_at = ?, revoked_reason = 'slo' WHERE idp_id = ? AND idp_name_id = ? "
            "AND revoked_at IS NULL",
            (now, idp_id, name_id),
        )
    return res.rowcount or 0
