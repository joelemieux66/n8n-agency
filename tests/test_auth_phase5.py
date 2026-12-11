"""Login spec phase 5: TOTP MFA, recovery codes, `mfa_required`, admin reset.

Enrollment and confirmation, the login challenge, recovery codes (single
use, regenerate), lockout on the second step, step-up with a code, the org
policy that admits only enrolled or SSO sessions, and an owner clearing a
member's factor.
"""

from __future__ import annotations

from datetime import timedelta

from backend.auth import mfa, passwords, sessions, store
from backend.auth.sessions import now_dt, ts
from tests import test_auth_phase1 as p1

OWNER, _client, _login, _setup_owner = p1.OWNER, p1._client, p1._login, p1._setup_owner
local_mode, outbox, c = p1.local_mode, p1.outbox, p1.c  # fixtures re-registered for this module

MEMBER = {"email": "mia@example.com", "password": "mia passphrase long enough", "name": "Mia"}


async def _enroll(client) -> tuple[str, list[str]]:
    """Enroll the client's user; returns (secret, recovery codes)."""
    r = await client.post("/api/auth/mfa/enroll", json={})
    assert r.status_code == 200, r.text
    secret = r.json()["secret"]
    r = await client.post("/api/auth/mfa/confirm", json={"code": mfa.current_code(secret)})
    assert r.status_code == 200, r.text
    return secret, r.json()["recovery_codes"]


async def _login_mfa(client, email: str, password: str, code: str):
    r = await client.post("/api/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200 and r.json().get("mfa_required") is True, r.text
    return await client.post("/api/auth/mfa/verify", json={"challenge": r.json()["challenge"], "code": code})


async def _make_member(test_db, org_role: str = "admin") -> str:
    uid = await store.create_user(test_db, display_name=MEMBER["name"], email=MEMBER["email"], verified=True)
    await store.set_password_identity(test_db, uid, passwords.hash_password(MEMBER["password"]))
    await store.ensure_membership(test_db, store.DEFAULT_ORG, uid, org_role, {"*": "viewer"})
    await test_db.commit()
    return uid


async def _stale(test_db, client) -> None:
    cookie = client.cookies.get(sessions.cookie_name())
    await test_db.execute("UPDATE sessions SET fresh_until = ? WHERE id = ?",
                          (ts(now_dt() - timedelta(minutes=1)), sessions._hash(cookie)))


async def test_mfa_enroll_confirm_login_recovery_and_disable(c, outbox, test_db):
    await _setup_owner(c)
    email, pw = OWNER["email"].lower(), OWNER["password"]
    r = await c.post("/api/auth/mfa/enroll", json={})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["otpauth_uri"].startswith("otpauth://totp/") and body["qr_svg"].startswith("<svg")
    assert "PRIVATE" not in body["qr_svg"] and len(body["secret"]) == 32
    secret = body["secret"]
    assert (await c.get("/api/auth/me")).json()["mfa_enabled"] is False
    # The secret is stored encrypted, not in the clear.
    uid = (await c.get("/api/auth/me")).json()["user_id"]
    row = (await test_db.fetch("SELECT mfa_secret_enc FROM users WHERE id = ?", (uid,)))[0]
    assert row["mfa_secret_enc"].startswith("fernet:") and secret not in row["mfa_secret_enc"]
    r = await c.post("/api/auth/mfa/confirm", json={"code": "000000"})
    assert r.status_code == 400 and r.json()["detail"] == "invalid_code"
    # A second password session exists before confirmation; confirming signs it out.
    async with _client() as other:
        assert await _login(other, email, pw) == 200
        assert (await other.get("/api/auth/me")).status_code == 200
        r = await c.post("/api/auth/mfa/confirm", json={"code": mfa.current_code(secret)})
        assert r.status_code == 200, r.text
        codes = r.json()["recovery_codes"]
        assert len(codes) == 10 and r.json()["sessions_revoked"] == 1
        assert (await other.get("/api/auth/me")).status_code == 401
    me = (await c.get("/api/auth/me")).json()
    assert me["mfa_enabled"] is True and me["assurance"] == "mfa" and me["recovery_codes_left"] == 10
    assert any("Two-factor authentication was turned on" in b for _, _, b in outbox)
    assert (await c.post("/api/auth/mfa/confirm", json={"code": mfa.current_code(secret)})).status_code == 409
    # Password login now stops at a challenge.
    async with _client() as b:
        r = await b.post("/api/auth/login", json={"email": email, "password": pw})
        assert r.status_code == 200 and r.json()["mfa_required"] is True and r.json()["challenge"]
        assert (await b.get("/api/auth/me")).status_code == 401
        challenge = r.json()["challenge"]
        r = await b.post("/api/auth/mfa/verify", json={"challenge": challenge, "code": "123456"})
        assert r.status_code == 401 and r.json()["detail"] == "invalid_code"
        r = await b.post("/api/auth/mfa/verify", json={"challenge": challenge, "code": mfa.current_code(secret)})
        assert r.status_code == 200 and r.json()["method"] == "totp", r.text
        me = (await b.get("/api/auth/me")).json()
        assert me["assurance"] == "mfa" and me["auth_method"] == "password" and me["fresh"] is True
        # The challenge is single use.
        r = await b.post("/api/auth/mfa/verify", json={"challenge": challenge, "code": mfa.current_code(secret)})
        assert r.status_code == 401 and r.json()["detail"] == "challenge_expired"
    # Recovery codes work once each and are announced by email.
    async with _client() as b:
        r = await _login_mfa(b, email, pw, codes[0].upper())
        assert r.status_code == 200 and r.json()["method"] == "recovery"
        assert (await b.get("/api/auth/me")).json()["recovery_codes_left"] == 9
    assert any("A recovery code was used" in b and "9 remain" in b for _, _, b in outbox)
    async with _client() as b:
        assert (await _login_mfa(b, email, pw, codes[0])).status_code == 401
    # Regenerating needs a code and invalidates the old set.
    r = await c.post("/api/auth/mfa/recovery/regenerate", json={"code": "nope"})
    assert r.status_code == 401
    r = await c.post("/api/auth/mfa/recovery/regenerate", json={"code": mfa.current_code(secret)})
    assert r.status_code == 200 and len(r.json()["recovery_codes"]) == 10
    fresh_codes = r.json()["recovery_codes"]
    async with _client() as b:
        assert (await _login_mfa(b, email, pw, codes[1])).status_code == 401
    # Disabling needs a code (recovery counts) and reopens plain password login.
    assert (await c.post("/api/auth/mfa/disable", json={"code": "000000"})).status_code == 401
    r = await c.post("/api/auth/mfa/disable", json={"code": fresh_codes[0]})
    assert r.status_code == 200, r.text
    me = (await c.get("/api/auth/me")).json()
    assert me["mfa_enabled"] is False and me["assurance"] == "password" and me["recovery_codes_left"] == 0
    assert any("turned off" in b for _, _, b in outbox)
    async with _client() as b:
        r = await b.post("/api/auth/login", json={"email": email, "password": pw})
        assert r.status_code == 200 and r.json()["ok"] is True and "challenge" not in r.json()


async def test_mfa_needs_fresh_session_locks_out_and_gates_step_up(c, test_db):
    await _setup_owner(c)
    email, pw = OWNER["email"].lower(), OWNER["password"]
    await _stale(test_db, c)
    r = await c.post("/api/auth/mfa/enroll", json={})
    assert r.status_code == 403 and r.json()["detail"]["need"] == "fresh"
    assert (await c.post("/api/auth/reauth", json={"password": pw})).status_code == 200
    secret, _codes = await _enroll(c)
    # Five wrong codes lock the account; the right code is then refused too.
    async with _client() as b:
        r = await b.post("/api/auth/login", json={"email": email, "password": pw})
        challenge = r.json()["challenge"]
        for _ in range(5):
            r = await b.post("/api/auth/mfa/verify", json={"challenge": challenge, "code": "999999"})
            assert r.status_code == 401
        r = await b.post("/api/auth/mfa/verify", json={"challenge": challenge, "code": mfa.current_code(secret)})
        assert r.status_code == 401
    await test_db.execute("DELETE FROM login_attempts")
    await test_db.commit()
    # An expired challenge is refused.
    async with _client() as b:
        r = await b.post("/api/auth/login", json={"email": email, "password": pw})
        challenge = r.json()["challenge"]
        await test_db.execute("UPDATE auth_tokens SET expires_at = ? WHERE kind = 'mfa_challenge'",
                              (ts(now_dt() - timedelta(seconds=1)),))
        await test_db.commit()
        r = await b.post("/api/auth/mfa/verify", json={"challenge": challenge, "code": mfa.current_code(secret)})
        assert r.status_code == 401 and r.json()["detail"] == "challenge_expired"
    # Step-up for an enrolled user needs password and code.
    await _stale(test_db, c)
    assert (await c.get("/api/auth/me")).json()["fresh"] is False
    r = await c.post("/api/auth/reauth", json={"password": pw})
    assert r.status_code == 400 and r.json()["detail"] == "mfa_code_required"
    r = await c.post("/api/auth/reauth", json={"password": pw, "code": "000000"})
    assert r.status_code == 401
    r = await c.post("/api/auth/reauth", json={"password": pw, "code": mfa.current_code(secret)})
    assert r.status_code == 200
    me = (await c.get("/api/auth/me")).json()
    assert me["fresh"] is True and me["assurance"] == "mfa"


async def test_org_mfa_required_admits_enrolled_or_sso_and_owner_resets(c, outbox, test_db):
    await _setup_owner(c)
    uid = await _make_member(test_db, "admin")
    async with _client() as mia:
        assert await _login(mia, MEMBER["email"], MEMBER["password"]) == 200
        assert (await mia.get("/api/orgs/default")).status_code == 200
        # Only an enrolled owner with a fresh session turns the policy on.
        r = await mia.patch("/api/orgs/default", json={"mfa_required": True})
        assert r.status_code == 403
        r = await c.patch("/api/orgs/default", json={"mfa_required": True})
        assert r.status_code == 409 and r.json()["detail"] == "enroll_first"
        await _enroll(c)
        r = await c.patch("/api/orgs/default", json={"mfa_required": True})
        assert r.status_code == 200, r.text
        assert (await c.get("/api/orgs/default")).json()["mfa_required"] is True
        # The unenrolled member is held at the door, but can reach the auth routes to enroll.
        r = await mia.get("/api/orgs/default")
        assert r.status_code == 403 and r.json()["detail"] == "mfa_enrollment_required"
        me = (await mia.get("/api/auth/me")).json()
        assert me["mfa_enrollment_required"] is True
        # The app boots from these two in that state (frontend/js/app.js): status refused, auth state open.
        r = await mia.get("/api/status")
        assert r.status_code == 403 and r.json()["detail"] == "mfa_enrollment_required"
        state = (await mia.get("/api/auth/state")).json()
        assert state["mode"] == "local" and state["user"]["org_id"] == store.DEFAULT_ORG
        r = await mia.get("/settings/account", follow_redirects=False)
        assert r.status_code == 200 and 'src="/js/app.js?v=' in r.text
        secret, _ = await _enroll(mia)
        assert (await mia.get("/api/orgs/default")).status_code == 200
        assert (await mia.get("/api/auth/me")).json()["mfa_enrollment_required"] is False
    # An SSO session for an unenrolled user satisfies the policy.
    await mfa.disable(test_db, uid)
    await test_db.commit()
    from backend.auth import idps

    provider = await idps.upsert(
        test_db, store.DEFAULT_ORG, kind="oidc", display_name="Test IdP", config={}, attribute_map={},
        group_role_map=[], jit_provisioning=False, rp_logout=False, enabled=True,
    )
    raw, _ = await sessions.create(test_db, user_id=uid, org_id=store.DEFAULT_ORG, auth_method="oidc",
                                   assurance="sso", idp_id=provider["id"])
    await test_db.commit()
    async with _client() as sso_browser:
        sso_browser.cookies.set(sessions.cookie_name(), raw)
        assert (await sso_browser.get("/api/orgs/default")).status_code == 200
    # Owner reset: member enrolled again, loses the factor and the sessions, gets an email.
    async with _client() as mia:
        assert await _login(mia, MEMBER["email"], MEMBER["password"]) == 200
        secret, _ = await _enroll(mia)
        assert (await mia.get("/api/orgs/default")).status_code == 200
        owner_id = (await c.get("/api/auth/me")).json()["user_id"]
        assert (await c.post(f"/api/orgs/default/members/{owner_id}/mfa/reset", json={})).status_code == 409
        assert (await mia.post(f"/api/orgs/default/members/{uid}/mfa/reset", json={})).status_code == 403
        r = await c.post(f"/api/orgs/default/members/{uid}/mfa/reset", json={})
        assert r.status_code == 200 and r.json()["sessions_revoked"] == 1, r.text
        assert (await mia.get("/api/auth/me")).status_code == 401
    assert any(to == MEMBER["email"] and "reset two-factor" in body for to, _, body in outbox)
    members = (await c.get("/api/orgs/default/members")).json()["members"]
    assert next(m for m in members if m["user_id"] == uid)["mfa_enabled"] is False
    assert (await c.post(f"/api/orgs/default/members/{uid}/mfa/reset", json={})).status_code == 409
    # Back to password only: signed in, but held until enrolled again.
    async with _client() as mia:
        r = await mia.post("/api/auth/login", json={"email": MEMBER["email"], "password": MEMBER["password"]})
        assert r.status_code == 200 and r.json()["ok"] is True
        assert (await mia.get("/api/orgs/default")).json()["detail"] == "mfa_enrollment_required"
    # Turning the policy off needs a fresh owner session.
    await _stale(test_db, c)
    r = await c.patch("/api/orgs/default", json={"mfa_required": False})
    assert r.status_code == 403 and r.json()["detail"]["need"] == "fresh"


# ── attempt limits on signed-in routes ───────────────────────────────────────


async def test_wrong_step_up_passwords_lock_and_end_the_session(c, test_db):
    await _setup_owner(c)
    email, pw = OWNER["email"].lower(), OWNER["password"]
    await _stale(test_db, c)
    for _ in range(4):
        r = await c.post("/api/auth/reauth", json={"password": "a wrong guess"})
        assert r.status_code == 401 and r.json()["detail"] == "invalid_credentials"
    # The right password before the limit clears the count.
    assert (await c.post("/api/auth/reauth", json={"password": pw})).status_code == 200
    await _stale(test_db, c)
    for _ in range(5):
        assert (await c.post("/api/auth/reauth", json={"password": "a wrong guess"})).status_code == 401
    # The fifth failure ended the session: the right password no longer helps a stolen cookie.
    assert (await c.post("/api/auth/reauth", json={"password": pw})).status_code == 401
    assert (await c.get("/api/auth/me")).status_code == 401
    # Sign-in is counted apart: the owner signs in again, and step-up stays shut until the lock runs out.
    async with _client() as b:
        assert await _login(b, email, pw) == 200
        await _stale(test_db, b)
        r = await b.post("/api/auth/reauth", json={"password": pw})
        assert r.status_code == 429 and r.json()["detail"] == "too_many_attempts"
        await test_db.execute("DELETE FROM login_attempts")
        await test_db.commit()
        assert (await b.post("/api/auth/reauth", json={"password": pw})).status_code == 200


async def test_wrong_codes_and_passwords_on_account_routes_are_counted(c, test_db):
    await _setup_owner(c)
    pw = OWNER["password"]
    secret, _codes = await _enroll(c)
    change = {"current_password": "not the password", "new_password": "a brand new passphrase"}
    assert (await c.post("/api/auth/mfa/disable", json={"code": "000000"})).status_code == 401
    assert (await c.post("/api/auth/mfa/recovery/regenerate", json={"code": "000000"})).status_code == 401
    assert (await c.post("/api/auth/password/change", json=change)).status_code == 401
    await _stale(test_db, c)
    assert (await c.post("/api/auth/reauth", json={"password": pw, "code": "000000"})).status_code == 401
    rows = await test_db.fetch("SELECT email, ok FROM login_attempts WHERE email LIKE 'step-up:%'")
    assert len(rows) == 4 and not any(r["ok"] for r in rows)
    await test_db.execute("UPDATE sessions SET fresh_until = ?", (ts(now_dt() + timedelta(minutes=5)),))
    await test_db.commit()
    # The fifth failure locks every one of these routes and ends the session.
    assert (await c.post("/api/auth/mfa/disable", json={"code": "000000"})).status_code == 401
    assert (await c.get("/api/auth/me")).status_code == 401
    async with _client() as b:
        assert (await _login_mfa(b, OWNER["email"], pw, mfa.current_code(secret))).status_code == 200
        for path, body in (("/api/auth/mfa/disable", {"code": mfa.current_code(secret)}),
                           ("/api/auth/mfa/recovery/regenerate", {"code": mfa.current_code(secret)}),
                           ("/api/auth/password/change", {**change, "current_password": pw})):
            r = await b.post(path, json=body)
            assert r.status_code == 429, path
        assert (await b.get("/api/auth/me")).json()["mfa_enabled"] is True
