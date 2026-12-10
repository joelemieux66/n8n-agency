"""Login spec phase 1: local mode end to end over HTTP.

Setup, login, CSRF, step-up, password change and reset, legacy rehash,
lockout, invites, members, API keys, edge-mode parity.
"""

from __future__ import annotations

import re

import pytest
from httpx import ASGITransport, AsyncClient

from backend.auth import api_keys, limits, mode, passwords, sessions, store
from backend.auth import bootstrap as auth_bootstrap
from backend.config import settings

ORIGIN = "http://test"
OWNER = {"email": "Owner@Example.com", "password": "correct horse battery", "display_name": "Owner", "org_name": "Acme"}


@pytest.fixture()
def local_mode(monkeypatch):
    mode.reset_warnings()
    limits.reset_ip_limits()
    monkeypatch.setattr(settings, "agd_auth_mode", "local")
    monkeypatch.setattr(settings, "agd_hibp_check", False)
    monkeypatch.setattr(settings, "agd_admin_token", "")
    monkeypatch.setattr(settings, "agd_edge_admins", "")
    monkeypatch.setattr(settings, "agd_public_url", "")


@pytest.fixture()
def outbox(monkeypatch):
    """Capture outgoing mail instead of sending it."""
    sent: list[tuple[str, str, str]] = []

    async def fake_send(to, subject, body):
        sent.append((to, subject, body))
        return True

    from backend.auth import emails

    monkeypatch.setattr(emails, "send", fake_send)
    return sent


def _client():
    from backend.main import app

    return AsyncClient(transport=ASGITransport(app=app), base_url=ORIGIN, headers={"Origin": ORIGIN})


@pytest.fixture()
async def c(local_mode, tmp_data_dir, test_db):
    """A browser-like client (keeps cookies, sends Origin) against a migrated, empty database."""
    await auth_bootstrap.bootstrap(test_db)
    async with _client() as client:
        yield client


async def _login(client, email: str, password: str) -> int:
    return (await client.post("/api/auth/login", json={"email": email, "password": password})).status_code


async def _setup_owner(client) -> dict:
    r = await client.post("/api/auth/setup", json=OWNER)
    assert r.status_code == 200, r.text
    return r.json()


# ── setup and the login gate ──────────────────────────────────────────────────


async def test_fresh_install_needs_setup_and_gates_everything(c):
    state = (await c.get("/api/auth/state")).json()
    assert state == {"mode": "local", "needs_setup": True, "authenticated": False, "user": None,
                     "email_provider": "none", "open_edge": False, "install_admin": False}
    assert (await c.get("/", follow_redirects=False)).status_code == 303
    r = await c.get("/api/status")
    assert r.status_code == 401 and r.json()["detail"] == "login_required"
    assert (await c.get("/api/n8n/instances")).status_code == 401
    assert (await c.get("/login")).status_code == 200


async def test_setup_creates_owner_and_session(c, test_db):
    body = await _setup_owner(c)
    assert c.cookies.get("agd_session")
    state = (await c.get("/api/auth/state")).json()
    assert state["needs_setup"] is False and state["authenticated"] is True
    assert state["user"]["email"] == "owner@example.com" and state["user"]["org_role"] == "owner"
    status = (await c.get("/api/status")).json()
    assert status["auth"]["mode"] == "local" and status["auth"]["user"]["role"] == "admin"
    me = (await c.get("/api/auth/me")).json()
    assert me["fresh"] is True and me["display_name"] == "Owner"
    assert [i["provider"] for i in me["identities"]] == ["password"]
    assert (await store.get_org(test_db, "default"))["name"] == "Acme"
    assert (await c.get("/", follow_redirects=False)).status_code == 200
    # A second setup is refused; a weak password is refused before anything is written.
    assert (await c.post("/api/auth/setup", json=OWNER)).status_code == 409
    assert body["user_id"] == me["user_id"]


async def test_setup_rejects_short_password_and_bad_email(c):
    r = await c.post("/api/auth/setup", json={**OWNER, "password": "short"})
    assert r.status_code == 400 and r.json()["detail"]["reason"] == "too_short"
    r = await c.post("/api/auth/setup", json={**OWNER, "email": "nope"})
    assert r.status_code == 400 and r.json()["detail"] == "invalid_email"
    assert (await c.get("/api/auth/state")).json()["needs_setup"] is True


async def test_csrf_requires_matching_origin(c):
    await _setup_owner(c)
    r = await c.patch("/api/auth/me", json={"display_name": "X"}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403 and r.json()["detail"] == "csrf_origin_mismatch"
    r = await c.patch("/api/auth/me", json={"display_name": "X"}, headers={"Origin": ""})
    assert r.status_code == 403
    assert (await c.patch("/api/auth/me", json={"display_name": "Fine"})).status_code == 200
    assert (await c.get("/api/auth/me")).json()["display_name"] == "Fine"


# ── login, logout, lockout ────────────────────────────────────────────────────


async def test_login_logout_cycle(c):
    await _setup_owner(c)
    await c.post("/api/auth/logout")
    assert (await c.get("/api/auth/state")).json()["authenticated"] is False
    assert (await c.get("/api/status")).status_code == 401
    assert (await c.post("/api/auth/lookup", json={"email": OWNER["email"]})).json() == {"method": "password"}
    r = await c.post("/api/auth/login", json={"email": OWNER["email"], "password": "wrong password here"})
    assert r.status_code == 401 and r.json()["detail"] == "invalid_credentials"
    r = await c.post("/api/auth/login", json={"email": "nobody@example.com", "password": "wrong password here"})
    assert r.status_code == 401 and r.json()["detail"] == "invalid_credentials"
    r = await c.post("/api/auth/login", json={"email": "  OWNER@example.com ", "password": OWNER["password"]})
    assert r.status_code == 200
    assert (await c.get("/api/status")).status_code == 200


async def test_lockout_after_five_failures(c, test_db):
    await _setup_owner(c)
    await c.post("/api/auth/logout")
    for _ in range(5):
        await c.post("/api/auth/login", json={"email": OWNER["email"], "password": "wrong password here"})
    assert await limits.locked_until(test_db, "owner@example.com")
    r = await c.post("/api/auth/login", json={"email": OWNER["email"], "password": OWNER["password"]})
    assert r.status_code == 401  # right password, locked account, same answer
    await test_db.execute("DELETE FROM login_attempts")
    await test_db.commit()
    assert await _login(c, OWNER["email"], OWNER["password"]) == 200


async def test_ip_rate_limit(c, monkeypatch):
    monkeypatch.setattr(settings, "agd_login_ip_rate", 3)
    limits.reset_ip_limits()
    for _ in range(3):
        await c.post("/api/auth/login", json={"email": "a@b.co", "password": "wrong password here"})
    r = await c.post("/api/auth/login", json={"email": "a@b.co", "password": "wrong password here"})
    assert r.status_code == 429


# ── passwords ─────────────────────────────────────────────────────────────────


async def test_password_change_needs_fresh_session_and_revokes_others(c, test_db):
    await _setup_owner(c)
    async with _client() as other:
        assert await _login(other, OWNER["email"], OWNER["password"]) == 200
        assert (await other.get("/api/auth/me")).status_code == 200
        # Stale session: step-up required, then re-auth restores freshness.
        await test_db.execute("UPDATE sessions SET fresh_until = '2000-01-01 00:00:00'")
        await test_db.commit()
        body = {"current_password": OWNER["password"], "new_password": "a brand new passphrase"}
        r = await c.post("/api/auth/password/change", json=body)
        assert r.status_code == 403 and r.json()["detail"]["detail"] == "step_up_required"
        assert (await c.post("/api/auth/reauth", json={"password": OWNER["password"]})).status_code == 200
        r = await c.post("/api/auth/password/change", json=body)
        assert r.status_code == 200 and r.json()["sessions_revoked"] == 1
        assert (await other.get("/api/auth/me")).status_code == 401
    assert (await c.get("/api/auth/me")).status_code == 200
    await c.post("/api/auth/logout")
    assert await _login(c, OWNER["email"], OWNER["password"]) == 401
    assert await _login(c, OWNER["email"], "a brand new passphrase") == 200


async def test_password_reset_delivery_failure_keeps_token_private(c, monkeypatch, caplog):
    await _setup_owner(c)
    monkeypatch.setattr(settings, "agd_email_provider", "none")
    with caplog.at_level("INFO", logger="backend.auth.emails"):
        response = await c.post("/api/auth/password/forgot", json={"email": OWNER["email"]})
    assert response.json() == {"ok": True}
    assert "reset=" not in caplog.text


async def test_password_reset_by_email(c, outbox, test_db):
    await _setup_owner(c)
    await c.post("/api/auth/logout")
    assert (await c.post("/api/auth/password/forgot", json={"email": "unknown@example.com"})).status_code == 202
    assert outbox == []
    assert (await c.post("/api/auth/password/forgot", json={"email": OWNER["email"]})).status_code == 202
    to, _, body = outbox[-1]
    assert to == "owner@example.com" and "/login#reset=" in body
    token = re.search(r"reset=([A-Za-z0-9_\-]+)", body).group(1)
    r = await c.post("/api/auth/password/reset", json={"token": token, "new_password": "short"})
    assert r.status_code == 400  # token consumed? no: weak password is checked after consume, so request a new one
    assert (await c.post("/api/auth/password/forgot", json={"email": OWNER["email"]})).status_code == 202
    token = re.search(r"reset=([A-Za-z0-9_\-]+)", outbox[-1][2]).group(1)
    r = await c.post("/api/auth/password/reset", json={"token": token, "new_password": "reset passphrase ok"})
    assert r.status_code == 200
    r = await c.post("/api/auth/password/reset", json={"token": token, "new_password": "reset passphrase ok"})
    assert r.status_code == 400
    assert await _login(c, OWNER["email"], "reset passphrase ok") == 200


async def test_legacy_pbkdf2_hash_is_rehashed_on_login(c, test_db):
    await _setup_owner(c)
    uid = await store.create_user(test_db, display_name="Legacy", email="legacy@example.com", verified=True)
    import hashlib

    legacy = hashlib.pbkdf2_hmac("sha256", b"legacy passphrase ok", b"s4lt", 100_000).hex()
    await store.set_password_identity(test_db, uid, auth_bootstrap.legacy_hash("s4lt", legacy))
    await store.ensure_membership(test_db, "default", uid, "member", {"*": "operator"})
    await test_db.commit()
    async with _client() as legacy_client:
        assert await _login(legacy_client, "legacy@example.com", "legacy passphrase ok") == 200
        assert (await legacy_client.get("/api/status")).json()["auth"]["user"]["role"] == "operator"
    assert (await store.password_hash_of(test_db, uid)).startswith("$argon2id$")
    stored = await store.password_hash_of(test_db, uid)
    assert passwords.verify_password(stored, "legacy passphrase ok") == (True, False)


# ── invites, members, roles ───────────────────────────────────────────────────


async def test_invite_accept_roles_and_removal(c, outbox, test_db):
    await _setup_owner(c)
    r = await c.post("/api/orgs/default/invites", json={"email": "New@Example.com", "org_role": "member",
                                                        "workspace_roles": {"*": "viewer"}})
    assert r.status_code == 200 and r.json()["emailed"] is True
    link = r.json()["link"]
    token = link.split("invite=", 1)[1]
    assert (await c.get("/api/orgs/default/invites")).json()["invites"][0]["email"] == "new@example.com"
    assert "/login#invite=" in link
    preview = (await c.post("/api/auth/invites/preview", json={"token": token})).json()
    assert preview == {"email": "new@example.com", "org_name": "Acme", "org_role": "member", "account_exists": False}

    async with _client() as member:
        r = await member.post("/api/auth/invites/accept", json={"token": token, "password": "member passphrase ok",
                                                                 "display_name": "New Person"})
        assert r.status_code == 200, r.text
        reuse = await member.post("/api/auth/invites/accept", json={"token": token, "password": "x" * 12})
        assert reuse.status_code == 404
        status = (await member.get("/api/status")).json()
        assert status["auth"]["user"]["org_role"] == "member" and status["auth"]["user"]["role"] == "viewer"
        assert (await member.get("/api/orgs/default/members")).status_code == 403
        assert (await member.get("/api/features")).status_code == 200
        assert (await member.put("/api/features", json={"profile": "builder"})).status_code == 403

        members = (await c.get("/api/orgs/default/members")).json()["members"]
        new = next(m for m in members if m["email"] == "new@example.com")
        assert new["workspace_roles"] == {"*": "viewer"} and new["has_password"] is True
        r = await c.patch(f"/api/orgs/default/members/{new['user_id']}", json={"workspace_roles": {"*": "operator"}})
        assert r.status_code == 200
        assert (await member.get("/api/status")).json()["auth"]["user"]["role"] == "operator"
        r = await c.patch(f"/api/orgs/default/members/{new['user_id']}", json={"org_role": "admin"})
        assert r.status_code == 200
        assert (await member.get("/api/orgs/default/members")).status_code == 200
        # The member (now admin) cannot touch the owner; the owner cannot demote the last owner.
        owner_id = (await c.get("/api/auth/me")).json()["user_id"]
        demote = {"org_role": "member"}
        assert (await member.patch(f"/api/orgs/default/members/{owner_id}", json=demote)).status_code == 403
        assert (await c.patch(f"/api/orgs/default/members/{owner_id}", json=demote)).status_code == 409
        assert (await c.delete(f"/api/orgs/default/members/{owner_id}")).status_code == 409

        r = await c.delete(f"/api/orgs/default/members/{new['user_id']}")
        assert r.status_code == 200 and r.json()["sessions_revoked"] == 1
        assert (await member.get("/api/auth/me")).status_code == 401
        r = await member.post("/api/auth/login", json={"email": "new@example.com", "password": "member passphrase ok"})
        assert r.status_code == 403 and r.json()["detail"] == "no_membership"


async def test_invite_for_existing_account_needs_that_session(c, test_db):
    await _setup_owner(c)
    uid = await store.create_user(test_db, display_name="Ex", email="ex@example.com", verified=True)
    await store.set_password_identity(test_db, uid, passwords.hash_password("existing passphrase ok"))
    await test_db.commit()
    inv = (await c.post("/api/orgs/default/invites", json={"email": "ex@example.com"})).json()
    token = inv["link"].split("invite=")[1]
    assert (await c.get(f"/api/auth/invites/{token}")).json()["account_exists"] is True
    async with _client() as ex:
        assert (await ex.post("/api/auth/invites/accept", json={"token": token})).status_code == 401
        assert await _login(ex, "ex@example.com", "existing passphrase ok") == 403
        assert (await ex.post("/api/auth/invites/accept", json={"token": token})).status_code == 401
    # The owner's own session cannot accept someone else's invite.
    assert (await c.post("/api/auth/invites/accept", json={"token": token})).status_code == 401


# ── api keys ──────────────────────────────────────────────────────────────────


async def test_api_keys_live_in_the_table(c, test_db):
    await _setup_owner(c)
    r = await c.post("/api/orgs/default/api-keys", json={"name": "ha", "scopes": ["read"]})
    assert r.status_code == 200
    raw, key_id = r.json()["key"], r.json()["id"]
    assert raw.startswith("agd_") and "key_hash" not in r.json()
    listed = (await c.get("/api/admin/api-keys")).json()["api_keys"]
    assert [k["id"] for k in listed] == [key_id] and listed[0]["scopes"] == ["read"]
    async with _client() as anon:
        assert (await anon.get("/api/v1/agents", headers={"X-API-Key": raw})).status_code == 200
        assert (await anon.get("/api/v1/agents", headers={"X-API-Key": "agd_nope"})).status_code == 401
        assert (await anon.post("/api/v1/agents/error-triage/runs", json={"prompt": "x"},
                                headers={"X-API-Key": raw})).status_code == 403
    assert (await c.delete(f"/api/orgs/default/api-keys/{key_id}")).json() == {"success": True}
    async with _client() as anon:
        assert (await anon.get("/api/v1/agents", headers={"X-API-Key": raw})).status_code == 401
    rec = await api_keys.verify(test_db, raw)
    assert rec is None


# ── edge-mode parity ──────────────────────────────────────────────────────────


async def test_edge_mode_keeps_the_old_posture(client, monkeypatch):
    mode.reset_warnings()
    monkeypatch.setattr(settings, "agd_auth_mode", "")
    monkeypatch.setattr(settings, "agd_require_auth", False)
    state = (await client.get("/api/auth/state")).json()
    assert state["mode"] == "edge" and state["needs_setup"] is False
    assert (await client.post("/api/auth/login", json={"email": "a@b.co", "password": "x" * 12})).status_code == 409
    assert (await client.post("/api/auth/setup", json=OWNER)).status_code == 409
    status = (await client.get("/api/status")).json()
    assert status["auth"] == {"mode": "edge", "cloud": False, "user": None, "orgs": [], "open_edge": True,
                              "install_admin": False, "admin_token_configured": bool(settings.agd_admin_token)}
    # Account endpoints answer 409, never the 401 login_required that redirects the SPA to /login.
    me = await client.get("/api/auth/me")
    assert me.status_code == 409 and me.json()["detail"] == "auth_mode_edge"
    assert (await client.get("/", follow_redirects=False)).status_code == 200


async def test_edge_headers_grant_nothing_in_local_mode(c):
    await _setup_owner(c)
    async with _client() as anon:
        r = await anon.get("/api/status", headers={"Cf-Access-Authenticated-User-Email": "boss@example.com"})
        assert r.status_code == 401


def test_session_cookie_name_follows_scheme(monkeypatch):
    monkeypatch.setattr(settings, "agd_public_url", "https://agd.example.com")
    assert sessions.cookie_name() == "__Host-agd_session" and sessions.cookie_kwargs(1)["secure"] is True
    monkeypatch.setattr(settings, "agd_public_url", "")
    assert sessions.cookie_name() == "agd_session" and sessions.cookie_kwargs(1)["secure"] is False
