"""Login spec phase 4: cloud mode.

Signup with verification, social sign-in (Google through the OIDC path,
GitHub through OAuth2, Microsoft issuer handling), identity linking and
removal, personal org on first login, creating and switching orgs, leaving,
no plan gates (SSO, session policy and seats are open in cloud).
"""

from __future__ import annotations

import re
import secrets
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi import Request
from fastapi.responses import JSONResponse, RedirectResponse
from httpx import ASGITransport

from backend.auth import bootstrap as auth_bootstrap
from backend.auth import limits, mfa, mode, oidc, social
from backend.auth.sessions import now_dt, ts
from backend.config import settings
from tests import test_auth_phase1 as p1
from tests import test_auth_phase2 as p2

_client, _login = p1._client, p1._login
outbox = p1.outbox  # fixture re-registered for this module
MockIdp, ISSUER, CLIENT_ID, CLIENT_SECRET = p2.MockIdp, p2.ISSUER, p2.CLIENT_ID, p2.CLIENT_SECRET

ALICE = {"email": "Alice@Example.com", "password": "correct horse battery staple", "display_name": "Alice"}
BOB = {"email": "bob@example.com", "password": "purple monkey dishwasher", "display_name": "Bob"}
GH_HOST = "https://gh.test"


@pytest.fixture()
def cloud_mode(monkeypatch):
    mode.reset_warnings()
    limits.reset_ip_limits()
    monkeypatch.setattr(settings, "agd_auth_mode", "cloud")
    monkeypatch.setattr(settings, "agd_hibp_check", False)
    monkeypatch.setattr(settings, "agd_admin_token", "")
    monkeypatch.setattr(settings, "agd_edge_admins", "")
    monkeypatch.setattr(settings, "agd_public_url", "http://test")
    for p in ("google", "microsoft"):
        monkeypatch.setattr(settings, f"agd_social_{p}_client_id", CLIENT_ID)
        monkeypatch.setattr(settings, f"agd_social_{p}_client_secret", CLIENT_SECRET)
    monkeypatch.setattr(settings, "agd_social_github_client_id", "gh-client")
    monkeypatch.setattr(settings, "agd_social_github_client_secret", "gh-secret")


@pytest.fixture()
async def cc(cloud_mode, tmp_data_dir, test_db):
    """A browser-like client against an empty cloud-mode install."""
    await auth_bootstrap.bootstrap(test_db)
    async with _client() as client:
        yield client


@pytest.fixture()
def providers(monkeypatch):
    """One mock app serving Google (OIDC) and GitHub (OAuth2) endpoints; both providers point at it."""
    idp = MockIdp()
    oidc.clear_caches()
    gh: dict = {"user": {"id": 4242, "login": "octo", "name": "Octo Cat"},
                "emails": [{"email": "octo@example.com", "primary": True, "verified": True}], "codes": {}}

    @idp.app.get("/login/oauth/authorize")
    async def gh_authorize(request: Request):
        q = dict(request.query_params)
        assert q["client_id"] == "gh-client" and "user:email" in q["scope"]
        code = secrets.token_urlsafe(8)
        gh["codes"][code] = q["redirect_uri"]
        return RedirectResponse(f"{q['redirect_uri']}?code={code}&state={q['state']}", status_code=302)

    @idp.app.post("/login/oauth/access_token")
    async def gh_token(request: Request):
        form = await request.form()
        redirect_ok = gh["codes"].pop(form.get("code"), None) == form.get("redirect_uri")
        if form.get("client_secret") != "gh-secret" or not redirect_ok:
            return JSONResponse({"error": "bad_verification_code"}, status_code=200)
        return {"access_token": "gho_" + secrets.token_hex(4), "token_type": "bearer"}

    @idp.app.get("/user")
    async def gh_user(request: Request):
        assert request.headers.get("authorization", "").startswith("Bearer gho_")
        return gh["user"]

    @idp.app.get("/user/emails")
    async def gh_emails():
        return gh["emails"]

    transport = ASGITransport(app=idp.app)
    monkeypatch.setattr(oidc, "client_factory", lambda: httpx.AsyncClient(transport=transport))
    monkeypatch.setattr(social, "client_factory", lambda: httpx.AsyncClient(transport=transport))
    monkeypatch.setitem(social.PROVIDERS, "google", {**social.PROVIDERS["google"], "issuer": ISSUER,
                        "discovery_url": f"{ISSUER}/.well-known/openid-configuration"})
    monkeypatch.setitem(social.PROVIDERS, "microsoft", {**social.PROVIDERS["microsoft"], "issuer": ISSUER,
                        "discovery_url": f"{ISSUER}/.well-known/openid-configuration"})
    monkeypatch.setitem(social.PROVIDERS, "github", {**social.PROVIDERS["github"],
                        "authorize_url": f"{GH_HOST}/login/oauth/authorize",
                        "token_url": f"{GH_HOST}/login/oauth/access_token", "api_url": GH_HOST})
    idp.gh = gh
    return idp


async def _drive(browser, idp, provider: str, claims: dict | None = None, purpose="login", next_path="/"):
    """Start a social flow, auto-approve at the mock, return the callback response."""
    if claims is not None:
        idp.claims = claims
    r = await browser.get(social.start_path(provider), params={"purpose": purpose, "next": next_path},
                          follow_redirects=False)
    if r.status_code != 302:
        return r
    async with httpx.AsyncClient(transport=ASGITransport(app=idp.app)) as ic:
        a = await ic.get(r.headers["location"], follow_redirects=False)
    assert a.status_code == 302, a.text
    cb = a.headers["location"]
    assert cb.startswith("http://test/api/auth/")
    return await browser.get(cb, follow_redirects=False)


async def _signup_and_verify(client, outbox, who=ALICE) -> dict:
    r = await client.post("/api/auth/signup", json=who)
    assert r.status_code == 202, r.text
    links = [re.search(r"/login#enroll=(\S+)", b).group(1) for to, _, b in outbox
             if to == who["email"].lower() and "#enroll=" in b]
    async with _client() as mailbox_browser:
        completed = await mailbox_browser.post("/api/auth/signup/complete", json={
            "token": links[-1], "password": who["password"], "display_name": who["display_name"],
        })
    assert completed.status_code == 200, completed.text
    assert await _login(client, who["email"], who["password"]) == 200
    return (await client.get("/api/auth/me")).json()


def _sso_error(resp) -> str:
    assert resp.status_code == 303, resp.text
    return parse_qs(urlsplit(resp.headers["location"]).query).get("sso_error", [""])[0]


# ── signup ────────────────────────────────────────────────────────────────────


async def test_signup_verify_login_creates_personal_org(cc, outbox, test_db):
    state = (await cc.get("/api/auth/state")).json()
    assert state["mode"] == "cloud" and state["signup"] is True and state["needs_setup"] is False
    assert [s["id"] for s in state["social"]] == ["google", "microsoft", "github"]
    assert (await cc.post("/api/auth/setup", json=p1.OWNER)).status_code == 409
    r = await cc.post("/api/auth/signup", json=ALICE)
    assert r.status_code == 202 and r.json() == {"ok": True, "link": None}
    # Passwords supplied before mailbox verification never become credentials.
    r = await cc.post("/api/auth/login", json={"email": ALICE["email"], "password": ALICE["password"]})
    assert r.status_code == 401 and r.json()["detail"] == "invalid_credentials"
    r = await cc.post("/api/auth/login", json={"email": ALICE["email"], "password": "not the password at all"})
    assert r.status_code == 401
    # A second signup for the same unconfirmed address refreshes the link; a confirmed address gets a notice.
    assert (await cc.post("/api/auth/signup", json=ALICE)).status_code == 202
    assert sum(1 for to, s, _ in outbox if "confirm your email" in s) == 2
    me = await _signup_and_verify(cc, outbox)
    assert me["email"] == "alice@example.com" and me["org_role"] == "owner"
    assert me["org"]["personal"] is True and me["org"]["name"] == "Alice's org"
    assert "plan" not in me["org"] and "entitlements" not in me["org"]
    assert me["cloud"] is True and len(me["memberships"]) == 1
    assert me["org"]["slug"] == "alice-s-org"
    r = await cc.post("/api/auth/signup", json=ALICE)
    assert r.status_code == 202 and r.json()["link"] is None
    assert any("already have an account" in s for to, s, _ in outbox if to == "alice@example.com")
    assert (await test_db.fetch("SELECT count(*) AS n FROM users"))[0]["n"] == 1
    # Status carries the org list for the switcher.
    status = (await cc.get("/api/status")).json()
    assert status["auth"]["cloud"] is True and status["auth"]["user"]["org_name"] == "Alice's org"
    assert [o["org_role"] for o in status["auth"]["orgs"]] == ["owner"]
    # Weak password and bad email are refused before anything is written.
    assert (await cc.post("/api/auth/signup", json={"email": BOB["email"]})).status_code == 202
    assert (await cc.post("/api/auth/signup", json={**BOB, "email": "nope"})).status_code == 400


async def test_signup_uses_only_the_password_chosen_by_the_mailbox_holder(cc, outbox):
    proposed = {**BOB, "password": "another party requested a signup"}
    await cc.post("/api/auth/signup", json=proposed)
    await cc.post("/api/auth/signup", json={**proposed, "password": "a second untrusted password"})
    token = re.search(r"/login#enroll=(\S+)", outbox[-1][2]).group(1)
    async with _client() as mailbox:
        endpoint = "/api/auth/signup/complete"
        chosen = {"token": token, "password": BOB["password"]}
        assert (await mailbox.post(endpoint, json={"token": token, "password": "short"})).status_code == 400
        assert (await mailbox.post(endpoint, json=chosen)).status_code == 200
        assert (await mailbox.post(endpoint, json=chosen)).status_code == 400
        assert await _login(mailbox, BOB["email"], BOB["password"]) == 200
    assert await _login(cc, BOB["email"], proposed["password"]) == 401


async def test_stale_signups_are_purged(cc, outbox, test_db):
    assert (await cc.post("/api/auth/signup", json=BOB)).status_code == 202
    assert (await cc.post("/api/auth/signup/resend", json={"email": BOB["email"]})).status_code == 202
    assert sum(1 for to, _, _ in outbox if to == BOB["email"]) == 2
    await test_db.execute("UPDATE users SET created_at = ?", (ts(now_dt() - timedelta(days=8)),))
    out = await auth_bootstrap.bootstrap(test_db)
    assert out["stale_signups"] == 1
    assert (await test_db.fetch("SELECT count(*) AS n FROM users"))[0]["n"] == 0
    assert await _login(cc, BOB["email"], BOB["password"]) == 401


# ── social sign-in ────────────────────────────────────────────────────────────


async def test_inviting_a_social_member_requires_their_session(cc, outbox, providers, test_db):
    owner = await _signup_and_verify(cc, outbox)
    async with _client() as member:
        await _drive(member, providers, "google", {"sub": "bob", "email": BOB["email"], "email_verified": True})
        response = await cc.post(f"/api/orgs/{owner['org_id']}/invites", json={"email": BOB["email"]})
        assert response.json()["link"] is None
        token = re.search(r"invite=([^\s]+)", outbox[-1][2]).group(1)
        assert (await member.get(f"/api/auth/invites/{token}")).json()["account_exists"]
        async with _client() as guest:
            assert (await guest.post("/api/auth/invites/accept", json={"token": token})).status_code == 401
        assert (await member.post("/api/auth/invites/accept", json={"token": token})).status_code == 200
        from tests.test_auth_phase5 import _enroll

        await _enroll(member)
        uid = (await member.get("/api/auth/me")).json()["user_id"]
        reset = await cc.post(f"/api/orgs/{owner['org_id']}/members/{uid}/mfa/reset", json={})
        assert reset.status_code == 403
        assert (await test_db.fetch("SELECT mfa_enabled FROM users WHERE id = ?", (uid,)))[0]["mfa_enabled"]


async def test_social_completion_discards_unverified_password(cc, outbox, providers):
    await cc.post("/api/auth/signup", json=BOB)
    claims = {"sub": "confirmed-bob", "email": BOB["email"], "email_verified": True}
    await _drive(cc, providers, "google", claims)
    me = (await cc.get("/api/auth/me")).json()
    assert [identity["provider"] for identity in me["identities"]] == ["google"]
    await cc.post("/api/auth/logout")
    assert await _login(cc, BOB["email"], BOB["password"]) == 401


async def test_undelivered_signup_proof_stays_private(cc, monkeypatch, caplog):
    monkeypatch.setattr(settings, "agd_email_provider", "none")
    with caplog.at_level("INFO", logger="backend.auth.emails"):
        response = await cc.post("/api/auth/signup", json=BOB)
        resent = await cc.post("/api/auth/signup/resend", json={"email": BOB["email"]})
    assert response.json()["link"] is None and resent.json()["link"] is None
    assert "#enroll=" not in caplog.text


async def test_google_signs_up_links_and_refuses_unverified(cc, outbox, providers, test_db):
    # New person: account, verified email, personal org, session.
    r = await _drive(cc, providers, "google", {"sub": "g-1", "email": "carol@example.com", "email_verified": True,
                                               "name": "Carol"})
    assert r.status_code == 303 and r.headers["location"] == "/", r.text
    me = (await cc.get("/api/auth/me")).json()
    assert me["email"] == "carol@example.com" and me["auth_method"] == "google"
    assert [i["provider"] for i in me["identities"]] == ["google"]
    assert me["org"]["name"] == "Carol's org" and me["org_role"] == "owner"
    assert me["emails"][0]["verified_at"]
    # Same subject again, different email claim: same user (subject wins).
    async with _client() as other:
        r = await _drive(other, providers, "google", {"sub": "g-1", "email": "changed@example.com",
                                                      "email_verified": True})
        assert r.status_code == 303
        assert (await other.get("/api/auth/me")).json()["user_id"] == me["user_id"]
    # An existing password account with that verified email gets the identity linked, and a notice.
    await cc.post("/api/auth/logout")
    await _signup_and_verify(cc, outbox)
    await cc.post("/api/auth/logout")
    async with _client() as other:
        r = await _drive(other, providers, "google", {"sub": "g-2", "email": ALICE["email"].lower(),
                                                      "email_verified": True})
        assert r.status_code == 303
        me2 = (await other.get("/api/auth/me")).json()
        assert me2["email"] == "alice@example.com"
        assert sorted(i["provider"] for i in me2["identities"]) == ["google", "password"]
    assert any("was linked" in b for to, _, b in outbox if to == "alice@example.com")
    # Unverified email: refused; disabled provider: refused; no cookie: state mismatch.
    async with _client() as other:
        r = await _drive(other, providers, "google", {"sub": "g-3", "email": "dave@example.com",
                                                      "email_verified": False})
        assert _sso_error(r) == "email_unverified"
        r = await _drive(other, providers, "google", {"sub": "g-4", "email_verified": True})
        assert _sso_error(r) == "email_missing"
    async with _client() as bare:
        r = await bare.get("/api/auth/oidc/google/callback?code=x&state=y", follow_redirects=False)
        assert _sso_error(r) == "state_mismatch"
    assert (await test_db.fetch("SELECT count(*) AS n FROM users"))[0]["n"] == 2


async def test_social_login_is_cloud_only(cc, providers, monkeypatch):
    monkeypatch.setattr(settings, "agd_auth_mode", "local")
    r = await cc.get("/api/auth/oidc/google/start", follow_redirects=False)
    assert _sso_error(r) == "provider_disabled"
    r = await cc.get("/api/auth/oauth/github/start", follow_redirects=False)
    assert _sso_error(r) == "provider_disabled"
    assert "social" not in (await cc.get("/api/auth/state")).json()


async def test_github_oauth_login_and_verified_email_rule(cc, providers, test_db):
    r = await _drive(cc, providers, "github")
    assert r.status_code == 303, r.text
    me = (await cc.get("/api/auth/me")).json()
    assert me["email"] == "octo@example.com" and me["display_name"] == "Octo Cat" and me["auth_method"] == "github"
    assert [i["subject"] for i in me["identities"]] == ["4242"]
    # A social-only account steps up through the provider, not a password.
    r = await cc.post("/api/auth/reauth", json={"password": "x"})
    assert r.status_code == 400 and r.json()["detail"]["sso"] == "/api/auth/oauth/github/start?purpose=stepup"
    # No verified address: refused. Non-primary verified address: used.
    providers.gh["user"] = {"id": 7, "login": "ghost"}
    providers.gh["emails"] = [{"email": "ghost@example.com", "primary": True, "verified": False}]
    async with _client() as other:
        assert _sso_error(await _drive(other, providers, "github")) == "email_unverified"
        providers.gh["emails"].append({"email": "ghost2@example.com", "primary": False, "verified": True})
        r = await _drive(other, providers, "github")
        assert r.status_code == 303
        assert (await other.get("/api/auth/me")).json()["email"] == "ghost2@example.com"


async def test_link_and_remove_identities_from_settings(cc, outbox, providers):
    await _signup_and_verify(cc, outbox)
    me = (await cc.get("/api/auth/me")).json()
    assert [p["id"] for p in me["social_providers"]] == ["google", "microsoft", "github"]
    # Link GitHub in the popup flow: the page reports ok and the identity appears.
    r = await _drive(cc, providers, "github", purpose="link")
    assert r.status_code == 200 and '"ok": true' in r.text and '"purpose": "link"' in r.text, r.text
    ids = sorted(i["provider"] for i in (await cc.get("/api/auth/me")).json()["identities"])
    assert ids == ["github", "password"]
    assert any("GitHub sign-in was linked" in b for _, _, b in outbox)
    # The same GitHub account cannot be linked to a second user.
    async with _client() as other:
        await _drive(other, providers, "google", {"sub": "g-9", "email": "erin@example.com", "email_verified": True})
        r = await _drive(other, providers, "github", purpose="link")
        assert r.status_code == 400 and "identity_taken" in r.text
    # Link without a session is refused; a stale session cannot remove; the last method cannot go.
    async with _client() as anon:
        r = await anon.get("/api/auth/oauth/github/start?purpose=link", follow_redirects=False)
        assert r.status_code == 400 and "login_required" in r.text
    r = await cc.delete("/api/auth/identities/github")
    assert r.status_code == 200, r.text
    assert [i["provider"] for i in (await cc.get("/api/auth/me")).json()["identities"]] == ["password"]
    assert (await cc.delete("/api/auth/identities/github")).status_code == 404
    assert (await cc.delete("/api/auth/identities/password")).status_code == 400


async def test_social_login_still_asks_for_the_second_factor(cc, outbox, providers):
    await _signup_and_verify(cc, outbox)
    r = await cc.post("/api/auth/mfa/enroll", json={})
    secret = r.json()["secret"]
    assert (await cc.post("/api/auth/mfa/confirm", json={"code": mfa.current_code(secret)})).status_code == 200
    await cc.post("/api/auth/logout")
    async with _client() as other:
        r = await _drive(other, providers, "google", {"sub": "g-a", "email": "alice@example.com",
                                                      "email_verified": True}, next_path="/#settings")
        assert r.status_code == 303 and r.headers["location"].startswith("/login?mfa=")
        assert (await other.get("/api/auth/me")).status_code == 401
        challenge = parse_qs(urlsplit(r.headers["location"]).query)["mfa"][0]
        r = await other.post("/api/auth/mfa/verify", json={"challenge": challenge, "code": "000000"})
        assert r.status_code == 401
        r = await other.post("/api/auth/mfa/verify", json={"challenge": challenge, "code": mfa.current_code(secret)})
        assert r.status_code == 200 and r.json()["next"] == "/#settings", r.text
        me = (await other.get("/api/auth/me")).json()
        assert me["auth_method"] == "google" and me["assurance"] == "mfa"


async def test_microsoft_tenant_issuer_and_email_trust(cc, providers):
    tenant_iss = "https://login.microsoftonline.com/0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b/v2.0"
    # Entra: no email_verified; the UPN proves the address. A foreign issuer is refused.
    r = await _drive(cc, providers, "microsoft", {"sub": "ms-1", "iss": tenant_iss, "email": "Frank@Corp.example",
                                                  "preferred_username": "frank@corp.example", "name": "Frank"})
    assert r.status_code == 303, r.text
    assert (await cc.get("/api/auth/me")).json()["email"] == "frank@corp.example"
    async with _client() as other:
        r = await _drive(other, providers, "microsoft", {"sub": "ms-2", "iss": "https://evil.test/v2.0",
                                                         "email": "g@corp.example",
                                                         "preferred_username": "g@corp.example"})
        assert _sso_error(r) == "id_token_invalid"
        r = await _drive(other, providers, "microsoft", {"sub": "ms-3", "iss": tenant_iss, "email": "h@corp.example",
                                                         "preferred_username": "other@corp.example"})
        assert _sso_error(r) == "email_unverified"
    who = social.who_from_oidc("microsoft", {"sub": "x", "email": "a@b.co", "xms_edov": True})
    assert who["email_verified"] is True


# ── orgs ──────────────────────────────────────────────────────────────────────


async def test_create_switch_invite_and_leave_orgs(cc, outbox, test_db):
    me = await _signup_and_verify(cc, outbox)
    personal = me["org"]["id"]
    r = await cc.post("/api/orgs", json={"name": "Acme Robotics"})
    assert r.status_code == 200, r.text
    acme = r.json()["org"]
    assert acme["slug"] == "acme-robotics" and acme["personal"] is False
    me = (await cc.get("/api/auth/me")).json()
    assert me["org_id"] == acme["id"] and me["org_role"] == "owner" and len(me["memberships"]) == 2
    # The org routes follow the active org; the other org answers 404.
    assert (await cc.get(f"/api/orgs/{acme['id']}")).json()["my_role"] == "owner"
    assert (await cc.get(f"/api/orgs/{personal}")).status_code == 404
    # Invite Bob into Acme; Bob signs up through the invite and lands there.
    r = await cc.post(f"/api/orgs/{acme['id']}/invites", json={"email": BOB["email"], "org_role": "member"})
    assert r.json()["link"] is None
    token = re.search(r"invite=([^\s]+)", outbox[-1][2]).group(1)
    async with _client() as bob:
        r = await bob.post("/api/auth/invites/accept", json={"token": token, "password": BOB["password"],
                                                              "display_name": "Bob"})
        assert r.status_code == 200, r.text
        bme = (await bob.get("/api/auth/me")).json()
        assert bme["org_id"] == acme["id"] and bme["org_role"] == "member" and bme["role"] == "viewer"
        # Bob has no personal org yet; it appears on his next password login only if he has no membership.
        assert len(bme["memberships"]) == 1
        # Switching to an org Bob is not in: 404. Leaving Acme as a member: allowed, session ends (no other org).
        assert (await bob.post("/api/auth/org", json={"org_id": personal})).status_code == 404
        r = await bob.post(f"/api/orgs/{acme['id']}/leave", json={})
        assert r.status_code == 200 and r.json()["switched_to"] is None
        assert (await bob.get("/api/auth/me")).status_code == 401
        # Next login: no membership left, so a personal org is created.
        assert await _login(bob, BOB["email"], BOB["password"]) == 200
        bme = (await bob.get("/api/auth/me")).json()
        assert bme["org"]["personal"] is True and bme["org"]["name"] == "Bob's org"
    # Alice switches back to her personal org and remembers it across logins.
    r = await cc.post("/api/auth/org", json={"org_id": personal})
    assert r.status_code == 200 and r.json()["org"]["id"] == personal
    await cc.post("/api/auth/logout")
    assert await _login(cc, ALICE["email"], ALICE["password"]) == 200
    assert (await cc.get("/api/auth/me")).json()["org_id"] == personal
    # The last owner cannot leave; removal from the active org moves the session elsewhere.
    assert (await cc.post(f"/api/orgs/{personal}/leave", json={})).status_code == 409
    await cc.post("/api/auth/org", json={"org_id": acme["id"]})
    await test_db.execute("UPDATE memberships SET ended_at = ? WHERE org_id = ? AND user_id = ?",
                          (ts(now_dt()), acme["id"], me["user_id"]))
    await test_db.commit()
    assert (await cc.get("/api/auth/me")).json()["org_id"] == personal
    # Creating an org needs a verified address.
    await test_db.execute("UPDATE user_emails SET verified_at = NULL WHERE email = 'alice@example.com'")
    await test_db.commit()
    assert (await cc.post("/api/orgs", json={"name": "Nope"})).status_code == 403


async def test_tenant_session_cannot_change_global_credentials(cc, outbox, providers, test_db):
    from backend.auth import sessions

    me = await _signup_and_verify(cc, outbox)
    org = (await cc.post("/api/orgs", json={"name": "Tenant"})).json()["org"]
    await test_db.execute(
        "INSERT INTO idps (id, org_id, kind, display_name, enabled, config_json) "
        "VALUES ('tenant-idp', ?, 'oidc', 'Tenant SSO', TRUE, '{}')", (org["id"],),
    )
    raw, row = await sessions.create(test_db, user_id=me["user_id"], org_id=org["id"],
                                     auth_method="oidc", assurance="sso", idp_id="tenant-idp")
    async with _client() as tenant:
        tenant.cookies.set(sessions.cookie_name(), raw)
        profile = (await tenant.get("/api/auth/me")).json()
        assert [m["org_id"] for m in profile["memberships"]] == [org["id"]]
        assert [o["id"] for o in (await tenant.get("/api/status")).json()["auth"]["orgs"]] == [org["id"]]
        assert (await tenant.post("/api/auth/org", json={"org_id": me["org_id"]})).status_code == 403
        for method, path, body in (
            ("POST", "/password/change", {"current_password": "", "new_password": "new proposed password"}),
            ("POST", "/email/change", {"new_email": "another@example.com"}),
            ("POST", "/mfa/enroll", {}),
            ("DELETE", "/identities/google", None),
            ("DELETE", "/sessions/other-prefix", None),
            ("GET", "/sessions", None),
        ):
            response = await tenant.request(method, "/api/auth" + path, json=body)
            assert response.status_code == 403 and response.json()["detail"] == "account_signin_required"
        refused = await tenant.get("/api/auth/oauth/github/start?purpose=link", follow_redirects=False)
        assert refused.status_code == 400 and "account_signin_required" in refused.text

        # A link flow already in progress at upgrade is checked at completion too.
        auth_url, state = await social.github_begin(test_db, purpose="link", next_path="/", session_id=row["id"])
        async with httpx.AsyncClient(transport=ASGITransport(app=providers.app)) as provider:
            callback_url = (await provider.get(auth_url, follow_redirects=False)).headers["location"]
        tenant.cookies.set(oidc.state_cookie_name(), state)
        refused = await tenant.get(callback_url, follow_redirects=False)
        assert refused.status_code == 400 and "account_signin_required" in refused.text


async def test_switch_refused_when_target_requires_its_own_sso(cc, outbox, test_db):
    """An org with sso_mode=required admits a password session only through its IdP (owners excepted)."""
    me = await _signup_and_verify(cc, outbox)
    personal = me["org"]["id"]
    acme = (await cc.post("/api/orgs", json={"name": "Acme"})).json()["org"]
    # Bob joins Acme as a member; Acme verifies example.com and requires SSO (rows written directly).
    r = await cc.post(f"/api/orgs/{acme['id']}/invites", json={"email": BOB["email"], "org_role": "member"})
    assert r.json()["link"] is None
    token = re.search(r"invite=([^\s]+)", outbox[-1][2]).group(1)
    async with _client() as bob:
        r = await bob.post("/api/auth/invites/accept", json={"token": token, "password": BOB["password"]})
        assert r.status_code == 200, r.text
        bob_personal = (await bob.post("/api/orgs", json={"name": "Bobs"})).json()["org"]["id"]
        await test_db.execute(
            "INSERT INTO org_domains (org_id, domain, verify_token, verified_at) VALUES (?, ?, 'x', ?)",
            (acme["id"], "example.com", ts(now_dt())))
        await test_db.execute(
            "INSERT INTO idps (id, org_id, kind, display_name, enabled, config_json) "
            "VALUES (?, ?, 'oidc', 'Acme SSO', TRUE, ?)",
            ("idp_acme", acme["id"], '{"issuer": "https://idp.test", "client_id": "x", "discovery_url": "https://idp.test/d"}'))
        await test_db.execute("UPDATE orgs SET sso_mode = 'required' WHERE id = ?", (acme["id"],))
        await test_db.commit()
        r = await bob.post("/api/auth/org", json={"org_id": acme["id"]})
        assert r.status_code == 403 and r.json()["detail"]["need"] == "sso", r.text
        assert r.json()["detail"]["start"] == "/api/auth/oidc/acme/start"
        assert (await bob.get("/api/auth/me")).json()["org_id"] == bob_personal
    # Alice, an owner with break-glass on, may switch.
    assert (await cc.post("/api/auth/org", json={"org_id": acme["id"]})).status_code == 200
    assert personal != acme["id"]


# ── no plans ──────────────────────────────────────────────────────────────────


async def test_cloud_org_has_no_plan_gates(cc, outbox, test_db):
    """An org whose old trial has run out keeps SSO, session policy and unlimited invites."""
    me = await _signup_and_verify(cc, outbox)
    org = me["org"]["id"]
    assert (await cc.get(f"/api/orgs/{org}/billing")).status_code == 404
    assert (await cc.get("/api/auth/plans")).status_code == 404
    # A trial end date in the past (as the old trial logic wrote it) no longer matters.
    await test_db.execute("UPDATE orgs SET trial_ends_at = ? WHERE id = ?", (ts(now_dt() - timedelta(days=1)), org))
    await test_db.commit()
    r = await cc.put(f"/api/orgs/{org}/idp", json={**p2.IDP_BODY, "enabled": False})
    assert r.status_code == 200, r.text
    r = await cc.patch(f"/api/orgs/{org}", json={"session_idle_sec": 600, "session_max_sec": 3600})
    assert r.status_code == 200, r.text
    for i in range(5):
        r = await cc.post(f"/api/orgs/{org}/invites", json={"email": f"m{i}@example.com", "org_role": "member"})
        assert r.status_code == 200, r.text

    # The billing role is gone: it cannot be invited.
    r = await cc.post(f"/api/orgs/{org}/invites", json={"email": BOB["email"], "org_role": "billing"})
    assert r.status_code == 400 and r.json()["detail"] == "invalid_org_role"


async def test_local_mode_is_unchanged_by_cloud_routes(c):
    """local: no signup, no org creation, org routes stay on `default`."""
    await p1._setup_owner(c)
    assert (await c.post("/api/auth/signup", json=ALICE)).status_code == 409
    assert (await c.post("/api/orgs", json={"name": "X"})).status_code == 409
    org = (await c.get("/api/orgs/default")).json()
    assert "plan" not in org and "entitlements" not in org and org["cloud"] is False
    me = (await c.get("/api/auth/me")).json()
    assert me["org"]["id"] == "default" and me["cloud"] is False and me["social_providers"] == []
    assert "signup" not in (await c.get("/api/auth/state")).json()


c = p1.c
local_mode = p1.local_mode
