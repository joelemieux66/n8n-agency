"""IdP records, one per org (spec section 5.1).

Protocol settings live in `config_json`, including the encrypted OIDC credential.
The SAML SP signing key uses a server-generated secret reference. `group_role_map` rules are
evaluated in order on every SSO login (section 5.5).
"""

from __future__ import annotations

import json
from typing import Any

from backend.auth import store
from backend.auth.sessions import now_str
from backend.config import settings
from backend.db import Database

KINDS = ("oidc", "saml")
DEFAULT_SCOPES = "openid email profile"
DEFAULT_ATTRIBUTES = {"email": "email", "name": "name", "groups": "groups"}
MAPPABLE_ORG_ROLES = ("admin", "member")  # owner is never assignable by mapping
SAML_NAME_ID_FORMATS = ("unspecified", "persistent", "emailAddress", "transient")
SAML_ENDPOINT_KEYS = ("entity_id", "sso_url", "x509certs")  # a change here voids the last test
OIDC_ENDPOINT_KEYS = ("issuer", "client_id", "discovery_url", "client_secret_ciphertext")


class InvalidIdp(ValueError):
    pass


def _decode(r: Any) -> dict[str, Any]:
    d = dict(r)
    d["config"] = json.loads(d.pop("config_json") or "{}")
    d["attribute_map"] = {**DEFAULT_ATTRIBUTES, **json.loads(d.pop("attribute_map_json") or "{}")}
    d["group_role_map"] = json.loads(d.pop("group_role_map_json") or "[]")
    d["last_test"] = json.loads(d.pop("last_test_json") or "null")
    return d


async def get(db: Database, org_id: str) -> dict[str, Any] | None:
    rows = await db.fetch("SELECT * FROM idps WHERE org_id = ? ORDER BY created_at LIMIT 1", (org_id,))
    return _decode(rows[0]) if rows else None


async def get_by_id(db: Database, idp_id: str) -> dict[str, Any] | None:
    if idp_id.startswith("social:"):
        from backend.auth import social

        return social.idp_for_id(idp_id)
    rows = await db.fetch("SELECT * FROM idps WHERE id = ?", (idp_id,))
    return _decode(rows[0]) if rows else None


async def enabled_for(db: Database, org_id: str) -> dict[str, Any] | None:
    idp = await get(db, org_id)
    return idp if idp and idp.get("enabled") else None


def validate_group_role_map(rules: Any) -> list[dict[str, Any]]:
    if not isinstance(rules, list):
        raise InvalidIdp("group_role_map must be a list")
    out = []
    for i, rule in enumerate(rules):
        if not isinstance(rule, dict) or not str(rule.get("group", "")).strip():
            raise InvalidIdp(f"rule {i}: group is required")
        org_role = rule.get("org_role") or "member"
        if org_role not in MAPPABLE_ORG_ROLES:
            raise InvalidIdp(f"rule {i}: org_role must be one of {', '.join(MAPPABLE_ORG_ROLES)}")
        ws = rule.get("workspace_roles") or {}
        if not isinstance(ws, dict) or any(v not in store.WORKSPACE_ROLES for v in ws.values()):
            raise InvalidIdp(f"rule {i}: workspace_roles values must be one of {', '.join(store.WORKSPACE_ROLES)}")
        out.append({"group": str(rule["group"]).strip(), "org_role": org_role, "workspace_roles": ws})
    return out


def validate_oidc_config(cfg: dict[str, Any]) -> dict[str, Any]:
    issuer = str(cfg.get("issuer") or "").strip().rstrip("/")
    client_id = str(cfg.get("client_id") or "").strip()
    from backend import net

    if not issuer.startswith("https://") and not net.is_loopback_http(issuer):
        raise InvalidIdp("issuer must be an https URL")
    if not client_id:
        raise InvalidIdp("client_id is required")
    discovery = str(cfg.get("discovery_url") or "").strip() or f"{issuer}/.well-known/openid-configuration"
    if not discovery.startswith("https://") and not net.is_loopback_http(discovery):
        raise InvalidIdp("discovery_url must be an https URL")
    scopes = " ".join(str(cfg.get("scopes") or DEFAULT_SCOPES).split())
    if "openid" not in scopes.split():
        scopes = "openid " + scopes
    return {
        "issuer": issuer,
        "client_id": client_id,
        "client_secret_ciphertext": cfg.get("client_secret_ciphertext") or "",
        "discovery_url": discovery,
        "scopes": scopes,
        "prompt": str(cfg.get("prompt") or "").strip(),
    }


def validate_saml_config(cfg: dict[str, Any]) -> dict[str, Any]:
    """IdP endpoints and certs (from metadata or typed in), SP key ref and cert, policy flags."""
    entity_id = str(cfg.get("entity_id") or "").strip()
    sso_url = str(cfg.get("sso_url") or "").strip()
    slo_url = str(cfg.get("slo_url") or "").strip()
    certs = [str(c).strip() for c in (cfg.get("x509certs") or []) if str(c).strip()]
    if not entity_id:
        raise InvalidIdp("IdP entity id is required (upload metadata or enter it)")
    if not sso_url.startswith("https://") and not sso_url.startswith("http://localhost"):
        raise InvalidIdp("IdP sign-on URL must be https")
    if slo_url and not slo_url.startswith("https://") and not slo_url.startswith("http://localhost"):
        raise InvalidIdp("IdP logout URL must be https")
    if not certs:
        raise InvalidIdp("at least one IdP signing certificate is required")
    sp_key_ref = str(cfg.get("sp_key_ref") or "").strip()
    if not sp_key_ref.startswith("$"):
        raise InvalidIdp("sp_key_ref must be a $NAME reference")
    if not str(cfg.get("sp_cert") or "").strip():
        raise InvalidIdp("sp_cert is required")
    name_id_format = str(cfg.get("name_id_format") or "unspecified")
    if name_id_format not in SAML_NAME_ID_FORMATS:
        raise InvalidIdp(f"name_id_format must be one of {', '.join(SAML_NAME_ID_FORMATS)}")
    try:
        skew = int(cfg.get("clock_skew_sec") if cfg.get("clock_skew_sec") not in (None, "") else 120)
    except (TypeError, ValueError):
        raise InvalidIdp("clock_skew_sec must be a number of seconds")
    if not 0 <= skew <= 3600:
        raise InvalidIdp("clock_skew_sec must be between 0 and 3600")
    metadata_url = str(cfg.get("metadata_url") or "").strip()
    return {
        "metadata_url": metadata_url,
        "entity_id": entity_id,
        "sso_url": sso_url,
        "slo_url": slo_url,
        "x509certs": certs,
        "sp_key_ref": sp_key_ref,
        "sp_cert": str(cfg["sp_cert"]).strip(),
        "name_id_format": name_id_format,
        "want_assertions_signed": bool(cfg.get("want_assertions_signed", True)),
        "want_response_signed": bool(cfg.get("want_response_signed", False)),
        "clock_skew_sec": skew,
        "allow_idp_initiated": bool(cfg.get("allow_idp_initiated", False)),
    }


def endpoints_changed(kind: str, old: dict[str, Any], new: dict[str, Any]) -> bool:
    keys = SAML_ENDPOINT_KEYS if kind == "saml" else OIDC_ENDPOINT_KEYS
    return any(old.get(k) != new.get(k) for k in keys)


async def upsert(
    db: Database,
    org_id: str,
    *,
    kind: str,
    display_name: str,
    config: dict[str, Any],
    attribute_map: dict[str, str],
    group_role_map: list[dict[str, Any]],
    jit_provisioning: bool,
    rp_logout: bool,
    enabled: bool,
) -> dict[str, Any]:
    """Create or replace the org's IdP (one per org). Returns the stored row."""
    if kind not in KINDS:
        raise InvalidIdp("kind must be oidc or saml")
    existing = await get(db, org_id)
    attrs = {
        k: str(v).strip() for k, v in (attribute_map or {}).items() if k in DEFAULT_ATTRIBUTES and str(v).strip()
    }
    if existing:
        await db.execute(
            "UPDATE idps SET kind = ?, display_name = ?, enabled = ?, config_json = ?, attribute_map_json = ?, "
            "group_role_map_json = ?, jit_provisioning = ?, rp_logout = ?, updated_at = ? WHERE id = ?",
            (kind, display_name, enabled, json.dumps(config), json.dumps(attrs), json.dumps(group_role_map),
             jit_provisioning, rp_logout, now_str(), existing["id"]),
        )
        idp_id = existing["id"]
    else:
        idp_id = store.new_id("idp")
        await db.execute(
            "INSERT INTO idps (id, org_id, kind, display_name, enabled, config_json, attribute_map_json, "
            "group_role_map_json, jit_provisioning, rp_logout) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (idp_id, org_id, kind, display_name, enabled, json.dumps(config), json.dumps(attrs),
             json.dumps(group_role_map), jit_provisioning, rp_logout),
        )
    return await get_by_id(db, idp_id)


async def remove(db: Database, org_id: str) -> bool:
    res = await db.execute("DELETE FROM idps WHERE org_id = ?", (org_id,))
    return bool(res.rowcount)


async def mark_test(db: Database, idp_id: str, ok: bool, summary: dict[str, Any]) -> None:
    summary = {**summary, "ok": ok, "at": now_str()}
    await db.execute(
        "UPDATE idps SET last_test_ok_at = CASE WHEN ? THEN ? ELSE last_test_ok_at END, last_test_json = ? "
        "WHERE id = ?",
        (ok, now_str(), json.dumps(summary), idp_id),
    )


def public_url() -> str:
    return (settings.agd_public_url or "").strip().rstrip("/")


def callback_path(org_slug: str) -> str:
    return f"/api/auth/oidc/{org_slug}/callback"


def redirect_uri(org_slug: str) -> str:
    return f"{public_url()}{callback_path(org_slug)}"


def start_path(idp: dict[str, Any], org_slug: str, purpose: str | None = None) -> str:
    """Where a browser goes to begin this IdP's flow."""
    path = f"/api/auth/{idp['kind']}/{org_slug}/start"
    return f"{path}?purpose={purpose}" if purpose else path


def public_view(idp: dict[str, Any] | None, org_slug: str) -> dict[str, Any] | None:
    """What the settings page sees: no secret values, plus the URLs the IdP admin needs."""
    if idp is None:
        return None
    cfg = idp["config"]
    view = {
        "id": idp["id"],
        "kind": idp["kind"],
        "display_name": idp["display_name"],
        "enabled": bool(idp["enabled"]),
        "attribute_map": idp["attribute_map"],
        "group_role_map": idp["group_role_map"],
        "jit_provisioning": bool(idp["jit_provisioning"]),
        "rp_logout": bool(idp["rp_logout"]),
        "last_test_ok_at": idp.get("last_test_ok_at"),
        "last_test": idp.get("last_test"),
        "sso_url": f"/login/sso/{org_slug}",
        "start": start_path(idp, org_slug),
        "updated_at": idp.get("updated_at"),
    }
    if idp["kind"] == "saml":
        from backend.auth import saml

        sp = saml.sp_urls(org_slug)
        view.update({
            "metadata_url": cfg.get("metadata_url", ""),
            "entity_id": cfg.get("entity_id", ""),
            "idp_sso_url": cfg.get("sso_url", ""),
            "slo_url": cfg.get("slo_url", ""),
            "x509cert_fingerprints": [saml.cert_fingerprint(c) for c in cfg.get("x509certs") or []],
            "name_id_format": cfg.get("name_id_format", "unspecified"),
            "want_assertions_signed": bool(cfg.get("want_assertions_signed", True)),
            "want_response_signed": bool(cfg.get("want_response_signed", False)),
            "clock_skew_sec": cfg.get("clock_skew_sec", 120),
            "allow_idp_initiated": bool(cfg.get("allow_idp_initiated", False)),
            "sp_entity_id": sp["entity_id"],
            "sp_acs_url": sp["acs"],
            "sp_slo_url": sp["slo"],
            "sp_metadata_url": sp["metadata"],
            "sp_cert": cfg.get("sp_cert", ""),
            "sp_cert_fingerprint": saml.cert_fingerprint(cfg.get("sp_cert", "")),
        })
    else:
        view.update({
            "issuer": cfg.get("issuer", ""),
            "client_id": cfg.get("client_id", ""),
            "client_secret_set": bool(cfg.get("client_secret_ciphertext")),
            "discovery_url": cfg.get("discovery_url", ""),
            "scopes": cfg.get("scopes", DEFAULT_SCOPES),
            "prompt": cfg.get("prompt", ""),
            "redirect_uri": redirect_uri(org_slug) if public_url() else callback_path(org_slug),
        })
    return view
