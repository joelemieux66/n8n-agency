"""Login spec phase 2: org OIDC end to end against a mock IdP.

Domains, IdP config, lookup routing, JIT + group mapping, pending, identity
linking, token validation failures, sso_mode=required with break-glass, IdP
test round trip, SSO step-up, per-org session policy, RP-initiated logout.
"""

from __future__ import annotations

import json
import secrets
import time
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from authlib.oauth2.rfc7636 import create_s256_code_challenge
from fastapi import FastAPI, Form, Request
from fastapi.responses import JSONResponse, RedirectResponse
from httpx import ASGITransport
from joserfc import jwt
from joserfc.jwk import RSAKey

from backend.auth import domains, oidc, sessions, sso_web, store
from backend.auth.sessions import now_dt, ts
from backend.config import settings
from tests import test_auth_phase1 as p1

OWNER, _client, _login, _setup_owner = p1.OWNER, p1._client, p1._login, p1._setup_owner
local_mode, outbox, c = p1.local_mode, p1.outbox, p1.c  # fixtures re-registered for this module

ISSUER = "https://idp.test"
CLIENT_ID = "agd-client"
CLIENT_SECRET = "a-client-secret-value"
DOMAIN = "example.com"


def test_popup_keeps_provider_fields_inside_script_json():
    detail = 'A </ScRiPt> marker & "quoted" text'
    summary = {"groups": ["<reviewers>", detail]}
    page = sso_web.popup("test", False, detail=detail, summary=summary).body.decode()

    assert page.lower().count("</script>") == 1
    script = page.split("<script>", 1)[1].split("</script>", 1)[0]
    serialized = script.removeprefix("var m = ")
    message, _ = json.JSONDecoder().raw_decode(serialized)
    assert "<" not in script
    assert message["detail"] == detail
    assert message["summary"] == summary


class MockIdp:
    """A minimal OpenID Provider: discovery, JWKS, authorize (auto-approve), token, userinfo."""

    def __init__(self):
        self.key = RSAKey.generate_key(2048, parameters={"kid": "k1"})
        self.published = [self.key]
        self.sign_with = self.key
        self.claims: dict = {}
        self.userinfo: dict = {}
        self.tamper = None
        self.codes: dict[str, dict] = {}
        self.token_calls = 0
        self.app = self._build()

    def _build(self) -> FastAPI:
        app = FastAPI()
        me = self

        @app.get("/.well-known/openid-configuration")
        async def disc():
            return {
                "issuer": ISSUER, "authorization_endpoint": f"{ISSUER}/authorize",
                "token_endpoint": f"{ISSUER}/token", "jwks_uri": f"{ISSUER}/jwks",
                "userinfo_endpoint": f"{ISSUER}/userinfo", "end_session_endpoint": f"{ISSUER}/logout",
            }

        @app.get("/jwks")
        async def jwks():
            return {"keys": [k.as_dict(private=False) for k in me.published]}

        @app.get("/authorize")
        async def authorize(request: Request):
            q = dict(request.query_params)
            assert q["response_type"] == "code" and q["client_id"] == CLIENT_ID
            assert q["code_challenge_method"] == "S256" and "openid" in q["scope"]
            code = secrets.token_urlsafe(16)
            me.codes[code] = {"nonce": q["nonce"], "challenge": q["code_challenge"], "redirect_uri": q["redirect_uri"]}
            return RedirectResponse(f"{q['redirect_uri']}?code={code}&state={q['state']}", status_code=302)

        @app.post("/token")
        async def token(request: Request, grant_type: str = Form(...), code: str = Form(...),
                        redirect_uri: str = Form(...), code_verifier: str = Form(...), client_id: str = Form("")):
            me.token_calls += 1
            auth = httpx.BasicAuth(CLIENT_ID, CLIENT_SECRET)._auth_header
            if request.headers.get("authorization") != auth:
                return JSONResponse({"error": "invalid_client"}, status_code=401)
            rec = me.codes.pop(code, None)
            if rec is None or rec["redirect_uri"] != redirect_uri:
                return JSONResponse({"error": "invalid_grant"}, status_code=400)
            if create_s256_code_challenge(code_verifier) != rec["challenge"]:
                return JSONResponse({"error": "invalid_grant", "error_description": "pkce"}, status_code=400)
            now = int(time.time())
            claims = {"iss": ISSUER, "aud": CLIENT_ID, "exp": now + 300, "iat": now, "nonce": rec["nonce"],
                      **me.claims}
            if me.tamper:
                claims = me.tamper(claims)
            id_token = jwt.encode({"alg": "RS256", "kid": me.sign_with.kid}, claims, me.sign_with)
            return {"access_token": "at-" + secrets.token_hex(4), "token_type": "Bearer", "id_token": id_token}

        @app.get("/userinfo")
        async def userinfo():
            return me.userinfo

        return app


@pytest.fixture()
def idp(monkeypatch):
    provider = MockIdp()
    oidc.clear_caches()
    monkeypatch.setattr(oidc, "client_factory", lambda: httpx.AsyncClient(transport=ASGITransport(app=provider.app)))
    monkeypatch.setattr(settings, "agd_public_url", "http://test")
    return provider


@pytest.fixture()
def txt(monkeypatch):
    """Control what the TXT lookup returns."""
    records: dict[str, list[str]] = {}

    async def fake_lookup(name):
        return records.get(name, [])

    monkeypatch.setattr(domains, "lookup_txt", fake_lookup)
    return records


IDP_BODY = {
    "kind": "oidc", "display_name": "Acme SSO", "issuer": ISSUER, "client_id": CLIENT_ID,
    "client_secret": CLIENT_SECRET, "scopes": "openid email profile groups",
    "group_role_map": [{"group": "agd-admins", "org_role": "admin"},
                       {"group": "ops", "org_role": "member", "workspace_roles": {"*": "operator"}}],
    "jit_provisioning": True, "enabled": True,
}


async def _claim_domain(c, txt, domain=DOMAIN):
    row = (await c.post("/api/orgs/default/domains", json={"domain": domain})).json()
    txt[row["txt_name"]] = [row["verify_token"]]
    r = await c.post(f"/api/orgs/default/domains/{domain}/verify", json={})
    assert r.json()["ok"], r.text
    return row


async def _put_idp(c, **overrides):
    r = await c.put("/api/orgs/default/idp", json={**IDP_BODY, **overrides})
    assert r.status_code == 200, r.text
    return r.json()["idp"]


async def _drive(c, idp, claims, purpose="login", client=None, next_path="/"):
    """Start the flow, auto-approve at the mock IdP, return the callback response."""
    idp.claims = claims
    browser = client or c
    r = await browser.get("/api/auth/oidc/default/start", params={"purpose": purpose, "next": next_path},
                          follow_redirects=False)
    assert r.status_code == 302, r.text
    async with httpx.AsyncClient(transport=ASGITransport(app=idp.app)) as ic:
        a = await ic.get(r.headers["location"], follow_redirects=False)
    assert a.status_code == 302, a.text
    cb = a.headers["location"]
    assert cb.startswith("http://test/api/auth/oidc/default/callback?")
    return await browser.get(cb, follow_redirects=False)


async def _make_required(c, txt, idp, **idp_overrides):
    """Owner setup, domain verified, IdP enabled and tested, sso_mode=required."""
    await _setup_owner(c)
    await _claim_domain(c, txt)
    await _put_idp(c, **idp_overrides)
    r = await _drive(c, idp, {"sub": "owner-sub", "email": OWNER["email"].lower()}, purpose="test")
    assert r.status_code == 200 and '"ok": true' in r.text, r.text
    r = await c.patch("/api/orgs/default", json={"sso_mode": "required", "confirm": True})
    assert r.status_code == 200, r.text


# ── domains and idp config ────────────────────────────────────────────────────


async def test_domain_claim_verify_and_remove(c, txt):
    await _setup_owner(c)
    assert (await c.post("/api/orgs/default/domains", json={"domain": "not a domain"})).status_code == 400
    row = (await c.post("/api/orgs/default/domains", json={"domain": "Example.COM."})).json()
    assert row["domain"] == DOMAIN and row["txt_name"] == "_agd-verify.example.com" and not row["verified"]
    assert row["verify_token"].startswith("agd-verify=")
    r = (await c.post(f"/api/orgs/default/domains/{DOMAIN}/verify", json={})).json()
    assert r == {"ok": False, "reason": "txt_missing", "domain": r["domain"]}
    txt[row["txt_name"]] = ["unrelated", row["verify_token"]]
    r = (await c.post(f"/api/orgs/default/domains/{DOMAIN}/verify", json={})).json()
    assert r["ok"] and r["reason"] == "verified" and r["domain"]["verified"]
    assert (await c.post(f"/api/orgs/default/domains/{DOMAIN}/verify", json={})).json()["reason"] == "already_verified"
    assert (await c.get("/api/orgs/default")).json()["verified_domains"] == 1
    assert (await c.delete(f"/api/orgs/default/domains/{DOMAIN}")).status_code == 200
    assert (await c.get("/api/orgs/default/domains")).json()["domains"] == []


async def test_idp_config_is_validated_and_secret_never_echoed(c, idp):
    await _setup_owner(c)
    r = await c.put("/api/orgs/default/idp", json={**IDP_BODY, "issuer": "http://plain.example"})
    assert r.status_code == 400 and r.json()["detail"]["detail"] == "invalid_idp"
    r = await c.put("/api/orgs/default/idp", json={**IDP_BODY, "group_role_map": [{"group": "x", "org_role": "owner"}]})
    assert r.status_code == 400 and "org_role" in r.json()["detail"]["message"]
    r = await c.put("/api/orgs/default/idp", json={**IDP_BODY, "client_secret": None})
    assert r.status_code == 400 and "client_secret" in r.json()["detail"]["message"]
    view = await _put_idp(c)
    assert view["client_secret_set"] is True and CLIENT_SECRET not in str(view)
    assert view["redirect_uri"] == "http://test/api/auth/oidc/default/callback"
    assert view["discovery_url"] == f"{ISSUER}/.well-known/openid-configuration"
    assert (await c.get("/api/orgs/default/idp")).json()["idp"]["display_name"] == "Acme SSO"
    # A credential can only be retained for the same provider and client.
    rejected = await c.put("/api/orgs/default/idp", json={**IDP_BODY, "client_secret_ref": "$OTHER"})
    assert rejected.status_code == 400
    changed = await c.put("/api/orgs/default/idp", json={**IDP_BODY, "client_secret": None, "client_id": "new-client"})
    assert changed.status_code == 400
    again = await _put_idp(c, client_secret=None, display_name="Renamed")
    assert again["client_secret_set"] is True and again["display_name"] == "Renamed"
    # Deleting while enforcement is on is refused; off is fine (owner, fresh).
    assert (await c.delete("/api/orgs/default/idp")).status_code == 200
    assert (await c.get("/api/orgs/default/idp")).json()["idp"] is None


async def test_whitespace_around_a_pasted_client_secret_is_dropped(c, idp, txt, caplog):
    """#69 review: a trailing space or newline from a paste must not reach the token exchange."""
    await _setup_owner(c)
    await _claim_domain(c, txt)
    with caplog.at_level("DEBUG"):
        view = await _put_idp(c, client_secret=f"  {CLIENT_SECRET} \n")
        assert view["client_secret_set"] is True
        # The mock IdP answers invalid_client unless the secret is exact.
        r = await _drive(c, idp, {"sub": "owner-sub", "email": OWNER["email"].lower()}, purpose="test")
    assert r.status_code == 200 and '"ok": true' in r.text, r.text
    assert idp.token_calls == 1
    assert CLIENT_SECRET not in caplog.text
    # Only whitespace is not a secret: the stored one is kept.
    kept = await _put_idp(c, client_secret=" \t\n", display_name="Renamed")
    assert kept["client_secret_set"] is True
    r = await _drive(c, idp, {"sub": "owner-sub", "email": OWNER["email"].lower()}, purpose="test")
    assert r.status_code == 200 and '"ok": true' in r.text, r.text
    # And it does not stand in for one when none is stored.
    assert (await c.delete("/api/orgs/default/idp")).status_code == 200
    r = await c.put("/api/orgs/default/idp", json={**IDP_BODY, "client_secret": "   "})
    assert r.status_code == 400 and "client_secret" in r.json()["detail"]["message"]


# ── routing and enforcement ───────────────────────────────────────────────────


async def test_lookup_routes_by_verified_domain_and_sso_mode(c, idp, txt):
    await _setup_owner(c)
    email = f"someone@{DOMAIN}"
    assert (await c.post("/api/auth/lookup", json={"email": email})).json() == {"method": "password"}
    await _claim_domain(c, txt)
    await _put_idp(c)
    assert (await c.post("/api/auth/lookup", json={"email": email})).json() == {"method": "password"}
    r = await c.patch("/api/orgs/default", json={"sso_mode": "optional"})
    assert r.status_code == 200, r.text
    r = (await c.post("/api/auth/lookup", json={"email": email})).json()
    assert r["method"] == "password" and r["sso"]["idp_display_name"] == "Acme SSO"
    assert r["sso"]["start"] == "/api/auth/oidc/default/start"
    assert (await c.post("/api/auth/lookup", json={"email": "x@other.test"})).json() == {"method": "password"}
    # required needs a recent successful test
    r = await c.patch("/api/orgs/default", json={"sso_mode": "required", "confirm": True})
    assert r.status_code == 409 and r.json()["detail"]["missing"] == ["recent_test"]
    t = await _drive(c, idp, {"sub": "o", "email": OWNER["email"].lower(), "groups": ["agd-admins"]}, purpose="test")
    assert t.status_code == 200 and "agd-sso" in t.text
    view = (await c.get("/api/orgs/default/idp")).json()["idp"]
    assert view["last_test_ok_at"] and view["last_test"]["matched_rule"] == "agd-admins"
    assert (await c.patch("/api/orgs/default", json={"sso_mode": "required"})).status_code == 409  # confirm
    assert (await c.patch("/api/orgs/default", json={"sso_mode": "required", "confirm": True})).status_code == 200
    r = (await c.post("/api/auth/lookup", json={"email": email})).json()
    assert r["method"] == "sso" and r["breakglass"] is True and r["org"] == "default"
    # Changing the issuer voids the test; a later re-flip would need a new one.
    await c.patch("/api/orgs/default", json={"sso_mode": "off"})
    await _put_idp(c, issuer="https://other.idp.test")
    assert (await c.get("/api/orgs/default/idp")).json()["idp"]["last_test_ok_at"] is None


async def test_sso_required_blocks_password_except_breakglass_owner(c, idp, txt, test_db):
    await _make_required(c, txt, idp)
    # A password member on the domain, created through an invite.
    inv = (await c.post("/api/orgs/default/invites", json={"email": f"pat@{DOMAIN}"})).json()
    async with _client() as pat:
        r = await pat.post("/api/auth/invites/accept", json={"token": inv["link"].split("invite=")[1],
                                                             "password": "pat passphrase ok 1"})
        assert r.status_code == 200 and pat.cookies.get("agd_session")
        # The password session the acceptance created cannot stay active under required (section 5.4).
        assert (await pat.get("/api/auth/state")).json()["authenticated"] is False
        assert (await pat.get("/api/auth/me")).status_code == 401
        r = await pat.post("/api/auth/login", json={"email": f"pat@{DOMAIN}", "password": "pat passphrase ok 1"})
        assert r.status_code == 403 and r.json()["detail"]["detail"] == "sso_required"
        assert r.json()["detail"]["start"] == "/api/auth/oidc/default/start"
    # The last verified domain cannot go while required.
    assert (await c.delete(f"/api/orgs/default/domains/{DOMAIN}")).status_code == 409
    # The owner keeps password sign-in while break-glass is on.
    async with _client() as owner:
        assert await _login(owner, OWNER["email"], OWNER["password"]) == 200
    assert (await c.patch("/api/orgs/default", json={"sso_breakglass_owners": False})).status_code == 200
    async with _client() as owner:
        assert await _login(owner, OWNER["email"], OWNER["password"]) == 403
    # Break-glass off also ends the acting owner's own password session: the lockout the UI warns about.
    assert (await c.get("/api/auth/me")).status_code == 401


# ── oidc login ────────────────────────────────────────────────────────────────


async def test_oidc_login_jit_provisions_and_maps_roles(c, idp, txt, test_db):
    await _setup_owner(c)
    await _claim_domain(c, txt)
    await _put_idp(c)
    async with _client() as alice:
        claims = {"sub": "alice-1", "email": f"Alice@{DOMAIN}", "name": "Alice", "groups": ["ops", "other"]}
        r = await _drive(c, idp, claims, client=alice, next_path="/?tab=x")
        assert r.status_code == 303 and r.headers["location"] == "/?tab=x", r.text
        assert alice.cookies.get("agd_session") and not alice.cookies.get("agd_oidc")
        me = (await alice.get("/api/auth/me")).json()
        assert me["email"] == f"alice@{DOMAIN}" and me["auth_method"] == "oidc" and me["assurance"] == "sso"
        assert me["org_role"] == "member" and me["role"] == "operator" and me["fresh"] is True
        assert me["identities"] == []
        linked = await store.identities_of(test_db, me["user_id"])
        assert len(linked) == 1 and linked[0]["provider"].startswith("oidc:idp_")
        members = (await c.get("/api/orgs/default/members")).json()["members"]
        alice_row = next(m for m in members if m["email"] == f"alice@{DOMAIN}")
        assert alice_row["managed_by"] == "idp" and alice_row["has_password"] is False
        r = await c.patch(f"/api/orgs/default/members/{alice_row['user_id']}", json={"org_role": "admin"})
        assert r.status_code == 409 and r.json()["detail"] == "managed_by_idp"
        # Same subject, new email at the IdP: the subject wins, roles follow the new group.
        r = await _drive(c, idp, {"sub": "alice-1", "email": f"alice.renamed@{DOMAIN}", "groups": ["agd-admins"]},
                         client=alice)
        assert r.status_code == 303
        me2 = (await alice.get("/api/auth/me")).json()
        assert me2["user_id"] == me["user_id"] and me2["org_role"] == "admin" and me2["role"] == "admin"
        # No matching group: roles are kept.
        await _drive(c, idp, {"sub": "alice-1", "email": f"alice@{DOMAIN}", "groups": []}, client=alice)
        assert (await alice.get("/api/auth/me")).json()["org_role"] == "admin"
    rows = await test_db.fetch("SELECT auth_method, idp_id, expires_at, created_at FROM sessions WHERE auth_method = ?",
                               ("oidc",))
    assert len(rows) == 3 and rows[0]["idp_id"]
    span = sessions.parse_ts(rows[0]["expires_at"]) - sessions.parse_ts(rows[0]["created_at"])
    assert span == timedelta(hours=24)


async def test_oidc_without_jit_lands_in_pending_and_links_existing_users(c, idp, txt, test_db):
    await _setup_owner(c)
    await _claim_domain(c, txt)
    await _put_idp(c, jit_provisioning=False)
    async with _client() as bob:
        r = await _drive(c, idp, {"sub": "bob-1", "email": f"bob@{DOMAIN}", "name": "Bob", "groups": ["g"]}, client=bob)
        assert r.status_code == 303
        assert r.headers["location"] == f"/login?sso_error=sso_not_provisioned&org=default&sso_detail=bob@{DOMAIN}"
        assert not bob.cookies.get("agd_session")
        await _drive(c, idp, {"sub": "bob-1", "email": f"bob@{DOMAIN}"}, client=bob)
    pending = (await c.get("/api/orgs/default/sso/pending")).json()["pending"]
    assert len(pending) == 1 and pending[0]["email"] == f"bob@{DOMAIN}" and pending[0]["attempts"] == 2
    assert pending[0]["groups"] == [] and pending[0]["subject"] == "bob-1"
    # The owner (a password account on the domain) signs in through the IdP: linked, not duplicated.
    async with _client() as owner:
        r = await _drive(c, idp, {"sub": "owner-sub", "email": OWNER["email"]}, client=owner)
        assert r.status_code == 303 and r.headers["location"] == "/"
        me = (await owner.get("/api/auth/me")).json()
        assert me["org_role"] == "owner" and me["identities"] == []
        linked = await store.identities_of(test_db, me["user_id"])
        assert sorted(i["provider"][:4] for i in linked) == ["oidc", "pass"]
    members = (await c.get("/api/orgs/default/members")).json()["members"]
    assert len(members) == 1
    assert (await c.delete(f"/api/orgs/default/sso/pending/bob@{DOMAIN}")).status_code == 200
    assert (await c.get("/api/orgs/default/sso/pending")).json()["pending"] == []


async def test_oidc_rejects_bad_state_nonce_key_and_expiry(c, idp, txt):
    await _setup_owner(c)
    await _claim_domain(c, txt)
    await _put_idp(c)
    async with _client() as eve:
        # Callback without the browser's state cookie.
        r = await eve.get("/api/auth/oidc/default/callback?code=x&state=y", follow_redirects=False)
        assert r.headers["location"] == "/login?sso_error=state_mismatch&org=default"
        # IdP error response.
        r = await eve.get("/api/auth/oidc/default/callback?error=access_denied&error_description=nope",
                          follow_redirects=False)
        assert r.headers["location"].startswith("/login?sso_error=idp_error")

        async def expect(code, claims):
            resp = await _drive(c, idp, claims, client=eve)
            assert resp.status_code == 303 and resp.headers["location"].startswith(f"/login?sso_error={code}"), (
                resp.headers.get("location"))
            assert not eve.cookies.get("agd_session")

        good = {"sub": "eve-1", "email": f"eve@{DOMAIN}"}
        idp.tamper = lambda cl: {**cl, "nonce": "wrong"}
        await expect("id_token_invalid", good)
        idp.tamper = lambda cl: {**cl, "exp": int(time.time()) - 600}
        await expect("id_token_invalid", good)
        idp.tamper = lambda cl: {**cl, "aud": "someone-else"}
        await expect("id_token_invalid", good)
        idp.tamper = None
        await expect("email_missing", {"sub": "eve-2"})
        idp.tamper = lambda cl: {**cl, "email_verified": False}
        await expect("email_unverified", {"sub": "eve-3", "email": "eve@unverified.test"})
        idp.tamper = lambda cl: {**cl, "email_verified": True}
        await expect("email_unverified", {"sub": "eve-3", "email": "eve@unverified.test"})
        idp.tamper = None
        # Signed with a key the JWKS does not publish: refused. Once published (rotation): accepted.
        k2 = RSAKey.generate_key(2048, parameters={"kid": "k2"})
        idp.sign_with = k2
        await expect("id_token_invalid", good)
        idp.published.append(k2)
        r = await _drive(c, idp, good, client=eve)
        assert r.status_code == 303 and r.headers["location"] == "/" and eve.cookies.get("agd_session")
        # A state can be used once.
        r = await eve.get("/api/auth/oidc/default/start", follow_redirects=False)
        state = parse_qs(urlsplit(r.headers["location"]).query)["state"][0]
        async with httpx.AsyncClient(transport=ASGITransport(app=idp.app)) as ic:
            cb = (await ic.get(r.headers["location"], follow_redirects=False)).headers["location"]
        assert (await eve.get(cb, follow_redirects=False)).status_code == 303
        # The callback cleared the state cookie; even with it restored, the consumed state is refused.
        eve.cookies.set("agd_oidc", state)
        r = await eve.get(f"/api/auth/oidc/default/callback?code=again&state={state}", follow_redirects=False)
        assert r.headers["location"].startswith("/login?sso_error=state_invalid")


# ── step-up, session policy, logout ──────────────────────────────────────────


async def test_sso_only_user_steps_up_through_the_idp(c, idp, txt, test_db):
    await _setup_owner(c)
    await _claim_domain(c, txt)
    await _put_idp(c, group_role_map=[{"group": "agd-admins", "org_role": "admin"}])
    async with _client() as dana:
        await _drive(c, idp, {"sub": "dana-1", "email": f"dana@{DOMAIN}", "groups": ["agd-admins"]}, client=dana)
        uid = (await dana.get("/api/auth/me")).json()["user_id"]
        await test_db.execute("UPDATE sessions SET fresh_until = ? WHERE user_id = ?",
                              (ts(now_dt() - timedelta(minutes=1)), uid))
        r = await dana.post("/api/orgs/default/api-keys", json={"name": "k", "scopes": ["read"]})
        assert r.status_code == 403 and r.json()["detail"]["need"] == "fresh"
        r = await dana.post("/api/auth/reauth", json={"password": "anything"})
        assert r.status_code == 400 and r.json()["detail"]["sso"] == "/api/auth/oidc/default/start?purpose=stepup"
        # A different subject at the IdP is not a step-up for this session.
        r = await _drive(c, idp, {"sub": "mallory", "email": f"mallory@{DOMAIN}"}, purpose="stepup", client=dana)
        assert r.status_code == 400 and "subject_mismatch" in r.text
        r = await _drive(c, idp, {"sub": "dana-1", "email": f"dana@{DOMAIN}"}, purpose="stepup", client=dana)
        assert r.status_code == 200 and '"ok": true' in r.text and '"purpose": "stepup"' in r.text
        r = await dana.post("/api/orgs/default/api-keys", json={"name": "k", "scopes": ["read"]})
        assert r.status_code == 200
    # test and stepup need a session: anonymous gets the popup error page.
    async with _client() as anon:
        r = await anon.get("/api/auth/oidc/default/start?purpose=test", follow_redirects=False)
        assert r.status_code == 400 and "login_required" in r.text


async def test_org_session_policy_applies_to_new_sessions(c, idp, txt, test_db, monkeypatch):
    await _setup_owner(c)
    r = await c.patch("/api/orgs/default", json={"session_idle_sec": 60})
    assert r.status_code == 400 and r.json()["detail"]["detail"] == "invalid_session_policy"
    r = await c.patch("/api/orgs/default", json={"session_idle_sec": 600, "session_max_sec": 3600})
    assert r.status_code == 200, r.text
    org = await store.get_org(test_db, "default")
    assert sessions.lifetimes("password", org) == (600, 3600) and sessions.lifetimes("oidc", org) == (600, 3600)
    assert sessions.lifetimes("password", None) == (settings.agd_session_idle_sec, settings.agd_session_max_sec)
    async with _client() as other:
        assert await _login(other, OWNER["email"], OWNER["password"]) == 200
        sid = sessions._hash(other.cookies.get("agd_session"))
    rows = await test_db.fetch("SELECT created_at, expires_at FROM sessions WHERE id = ?", (sid,))
    assert sessions.parse_ts(rows[0]["expires_at"]) - sessions.parse_ts(rows[0]["created_at"]) == timedelta(hours=1)
    # Reset to defaults with 0; cloud mode never exceeds the defaults.
    assert (await c.patch("/api/orgs/default", json={"session_idle_sec": 0, "session_max_sec": 0})).status_code == 200
    assert (await store.get_org(test_db, "default"))["session_idle_sec"] is None
    monkeypatch.setattr(settings, "agd_auth_mode", "cloud")
    assert sessions.lifetimes("password", {"session_max_sec": 10 ** 9})[1] == settings.agd_session_max_sec
    monkeypatch.setattr(settings, "agd_auth_mode", "local")
    # Admins cannot change policy; only owners.
    inv = (await c.post("/api/orgs/default/invites", json={"email": "adm@x.test", "org_role": "admin"})).json()
    async with _client() as adm:
        await adm.post("/api/auth/invites/accept", json={"token": inv["link"].split("invite=")[1],
                                                         "password": "admin passphrase ok"})
        assert (await adm.patch("/api/orgs/default", json={"sso_mode": "off"})).status_code == 403
        assert (await adm.patch("/api/orgs/default", json={"name": "Renamed"})).status_code == 200


async def test_rp_initiated_logout_redirects_to_the_idp(c, idp, txt):
    await _setup_owner(c)
    await _claim_domain(c, txt)
    await _put_idp(c, rp_logout=True)
    async with _client() as u:
        await _drive(c, idp, {"sub": "u-1", "email": f"u@{DOMAIN}"}, client=u)
        r = (await u.post("/api/auth/logout", json={})).json()
        assert r["redirect"].startswith(f"{ISSUER}/logout?")
        q = parse_qs(urlsplit(r["redirect"]).query)
        assert q["client_id"] == [CLIENT_ID] and q["post_logout_redirect_uri"] == ["http://test/login?signed_out=1"]
        assert (await u.get("/api/auth/me")).status_code == 401
    # Password sessions and rp_logout=off answer no redirect.
    assert (await c.post("/api/auth/logout", json={})).json()["redirect"] is None


async def test_sso_entry_points_and_edge_mode(c, idp, monkeypatch):
    await _setup_owner(c)
    r = await c.get("/login/sso/default?next=/settings", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/api/auth/oidc/default/start?next=/settings"
    r = await c.get("/login/sso/default?next=//evil", follow_redirects=False)
    assert r.headers["location"].endswith("next=/")
    r = await c.get("/api/auth/oidc/default/start", follow_redirects=False)
    assert r.headers["location"] == "/login?sso_error=no_idp&org=default"
    r = await c.get("/api/auth/oidc/nope/start", follow_redirects=False)
    assert r.headers["location"] == "/login?sso_error=org_not_found&org=nope"
    await _put_idp(c, enabled=False)
    r = await c.get("/api/auth/oidc/default/start", follow_redirects=False)
    assert r.headers["location"] == "/login?sso_error=idp_disabled&org=default"
    monkeypatch.setattr(settings, "agd_auth_mode", "")
    r = await c.get("/api/auth/oidc/default/start", follow_redirects=False)
    assert r.headers["location"] == "/login?sso_error=auth_mode_edge&org=default"


async def test_upgrade_retires_prior_tenant_sessions_and_mailbox_links(c, test_db):
    from backend.db import run_migrations

    await _setup_owner(c)
    uid = (await c.get("/api/auth/me")).json()["user_id"]
    for method in ("saml", "oidc"):
        await sessions.create(test_db, user_id=uid, org_id="default", auth_method=method, assurance="sso")
    proofs = {kind: await sessions.issue_token(test_db, kind, uid, 600)
              for kind in ("verify", "email_change", "email_cancel", "reset")}
    invite = await c.post("/api/orgs/default/invites", json={"email": "upgrade@example.test"})
    assert invite.status_code == 200
    raw_invite = invite.json()["link"].split("invite=")[1]

    await test_db.execute("DELETE FROM schema_migrations WHERE version = '024'")
    await test_db.commit()
    assert await run_migrations(test_db) == ["024"]
    retired = await test_db.fetch("SELECT auth_method FROM sessions WHERE revoked_reason = 'sso_policy_upgrade'")
    assert {row["auth_method"] for row in retired} == {"saml", "oidc"}
    assert (await c.get("/api/auth/me")).status_code == 200
    for kind, raw in proofs.items():
        assert await sessions.peek_token(test_db, kind, raw) is None
    assert (await c.get(f"/api/auth/invites/{raw_invite}")).status_code == 404
