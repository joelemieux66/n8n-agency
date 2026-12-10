"""Login spec phase 0: migration 015, bootstrap import, auth mode, CORS origins, identity shape."""

from __future__ import annotations

import json

import pytest

from backend.auth import bootstrap, cors, mode, store
from backend.config import settings

AUTH_TABLES = {
    "users", "user_emails", "identities", "orgs", "memberships", "org_domains", "idps", "invites",
    "sessions", "auth_tokens", "saml_assertion_ids", "recovery_codes", "api_keys", "login_attempts",
}


async def _columns(db, table: str) -> set[str]:
    rows = await db.fetch(
        "SELECT column_name FROM information_schema.columns WHERE table_schema = 'public' AND table_name = ?",
        (table,),
    )
    return {r["column_name"] for r in rows}


# ── migration ─────────────────────────────────────────────────────────────────


async def test_015_creates_account_schema(test_db):
    rows = await test_db.fetch("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
    present = {r["tablename"] for r in rows}
    assert AUTH_TABLES <= present
    assert "username" not in await _columns(test_db, "users")
    assert "auth_method" in await _columns(test_db, "sessions")
    assert "owner_user_id" in await _columns(test_db, "api_keys")


async def test_015_seeds_default_org(test_db):
    await store.ensure_org(test_db, "default", "Default")  # TRUNCATE emptied it
    org = await store.get_org(test_db, "default")
    assert org and org["slug"] == "default" and org["sso_mode"] == "off"


async def test_015_refuses_to_drop_a_populated_legacy_table(test_db):
    """A legacy `sessions` with rows aborts the migration; emptied, it is replaced."""
    from backend.db import run_migrations

    # 017 adds columns to sessions, so it must replay with 015 once the table is rebuilt.
    await test_db.execute("DELETE FROM schema_migrations WHERE version IN ('015', '017')")
    await test_db.execute("DROP TABLE sessions")
    await test_db.execute(
        "CREATE TABLE sessions (id TEXT PRIMARY KEY, refresh_token_hash TEXT NOT NULL, user_id TEXT NOT NULL)"
    )
    await test_db.execute("INSERT INTO sessions (id, refresh_token_hash, user_id) VALUES ('s1', 'h', 'u')")
    await test_db.commit()
    with pytest.raises(Exception) as exc:
        await run_migrations(test_db)
    assert "legacy sessions table holds 1 rows" in str(exc.value)

    await test_db.execute("DELETE FROM sessions")
    await test_db.commit()
    assert await run_migrations(test_db) == ["015", "017"]
    assert "auth_method" in await _columns(test_db, "sessions")
    assert "idp_name_id" in await _columns(test_db, "sessions")


# ── store ─────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "raw, want",
    [(" Alice@Example.COM ", "alice@example.com"), ("a+x@d.com", "a+x@d.com")],
)
def test_normalize_email(raw, want):
    assert store.normalize_email(raw) == want


@pytest.mark.parametrize("raw", ["", "alice", "@d.com", "a@", "a@b@c", "a b@c.com"])
def test_normalize_email_rejects(raw):
    with pytest.raises(store.InvalidEmail):
        store.normalize_email(raw)


async def test_email_is_one_user_across_primary_and_alias(test_db):
    uid = await store.create_user(test_db, display_name="A", email="a@x.com", verified=True)
    await store.add_email(test_db, uid, "old@x.com", kind="primary")  # becomes alias: primary exists
    emails = await store.emails_of(test_db, uid)
    assert {(e["email"], e["kind"]) for e in emails} == {("a@x.com", "primary"), ("old@x.com", "alias")}
    assert (await store.user_by_email(test_db, "OLD@x.com"))["id"] == uid
    other = await store.create_user(test_db, display_name="B", email="b@x.com")
    await store.add_email(test_db, other, "a@x.com")  # taken: ON CONFLICT DO NOTHING
    assert (await store.user_by_email(test_db, "a@x.com"))["id"] == uid


async def test_membership_keeps_existing_roles(test_db):
    await store.ensure_org(test_db, "default", "Default")
    uid = await store.create_user(test_db, email="m@x.com")
    await store.ensure_membership(test_db, "default", uid, "member", {"*": "viewer"})
    await store.ensure_membership(test_db, "default", uid, "owner", {"*": "admin"})
    m = await store.membership(test_db, "default", uid)
    assert m["org_role"] == "member" and m["workspace_roles"] == {"*": "viewer"}
    with pytest.raises(ValueError):
        await store.ensure_membership(test_db, "default", uid, "god")


# ── bootstrap ─────────────────────────────────────────────────────────────────


async def test_bootstrap_imports_json_stores_and_edge_admins(test_db, tmp_data_dir, monkeypatch):
    (tmp_data_dir / "users.json").write_text(json.dumps([
        {"username": "Admin@Example.com", "display_name": "Admin", "role": "admin",
         "password_hash": "ab" * 32, "salt": "s4lt"},
        {"username": "legacy-bob", "role": "viewer", "password_hash": "cd" * 32, "salt": "x"},
    ]))
    (tmp_data_dir / "api_keys.json").write_text(json.dumps([
        {"id": "k1", "name": "ha", "scope": "read", "created_at": "2026-01-01T00:00:00+00:00", "key_hash": "h" * 64},
    ]))
    from backend.modules.public_api import api_keys as ak
    monkeypatch.setattr(ak, "_API_KEYS_FILE", tmp_data_dir / "api_keys.json")
    monkeypatch.setattr(settings, "agd_edge_admins", "Boss@Example.com, not-an-email")

    first = await bootstrap.bootstrap(test_db)
    assert first["users"] == {"seen": 2, "no_email": 1}
    assert first["api_keys"] == 1 and first["edge_admins"] == 1

    admin = await store.user_by_email(test_db, "admin@example.com")
    assert admin["id"] == store.legacy_user_id("Admin@Example.com")
    assert await store.password_hash_of(test_db, admin["id"]) == "pbkdf2_sha256$100000$s4lt$" + "ab" * 32
    m = await store.membership(test_db, "default", admin["id"])
    assert m["org_role"] == "admin" and m["workspace_roles"] == {"*": "admin"}

    bob = await store.get_user(test_db, store.legacy_user_id("legacy-bob"))
    assert bob["display_name"] == "legacy-bob" and await store.emails_of(test_db, bob["id"]) == []
    assert (await store.membership(test_db, "default", bob["id"]))["workspace_roles"] == {"*": "viewer"}

    boss = await store.user_by_email(test_db, "boss@example.com")
    assert (await store.membership(test_db, "default", boss["id"]))["org_role"] == "owner"
    assert await store.identities_of(test_db, boss["id"]) == []
    assert (await store.emails_of(test_db, boss["id"]))[0]["verified_at"]

    keys = await test_db.fetch("SELECT id, org_id, scopes_json FROM api_keys")
    assert [(k["id"], k["org_id"], k["scopes_json"]) for k in keys] == [("k1", "default", '["read"]')]

    second = await bootstrap.bootstrap(test_db)
    assert second == first
    assert len(await test_db.fetch("SELECT 1 FROM users")) == 3
    assert len(await test_db.fetch("SELECT 1 FROM memberships")) == 3
    assert len(await test_db.fetch("SELECT 1 FROM identities")) == 2


async def test_bootstrap_with_nothing_to_import(test_db, tmp_data_dir, monkeypatch):
    monkeypatch.setattr(settings, "agd_edge_admins", "")
    out = await bootstrap.bootstrap(test_db)
    assert out == {"org": "default", "workspaces": {"imported": 0, "orgs": 0}, "users": {"seen": 0, "no_email": 0},
                   "api_keys": 0, "edge_admins": 0, "stale_signups": 0}
    assert await store.get_org(test_db, "default")


# ── mode ──────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("configured, want", [("", ""), ("EDGE", "edge"), ("local", "local"), ("bogus", "")])
def test_mode_configured(monkeypatch, configured, want):
    mode.reset_warnings()
    monkeypatch.setattr(settings, "agd_auth_mode", configured)
    assert mode.configured() == want


@pytest.mark.parametrize("configured, want", [("", "edge"), ("edge", "edge"), ("local", "local"), ("cloud", "cloud")])
def test_mode_effective(monkeypatch, configured, want):
    mode.reset_warnings()
    monkeypatch.setattr(settings, "agd_auth_mode", configured)
    assert mode.effective() == want


# ── cors ──────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "public_url, extra, want",
    [
        ("", "", []),
        ("https://agd.example.com/", "", ["https://agd.example.com"]),
        ("http://10.99.0.15:3100/api", " https://Ops.Example.com , http://localhost:3000",
         ["http://10.99.0.15:3100", "https://ops.example.com", "http://localhost:3000"]),
        ("https://agd.example.com", "https://agd.example.com, agd.example.com", ["https://agd.example.com"]),
    ],
)
def test_allowed_origins(monkeypatch, public_url, extra, want):
    monkeypatch.setattr(settings, "agd_public_url", public_url)
    monkeypatch.setattr(settings, "agd_cors_extra_origins", extra)
    assert cors.allowed_origins() == want


async def test_cors_is_not_wildcard(client):
    resp = await client.options(
        "/api/status",
        headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"},
    )
    assert resp.headers.get("access-control-allow-origin") != "*"
    assert resp.headers.get("access-control-allow-origin") != "https://evil.example"


# ── identity shape ────────────────────────────────────────────────────────────


async def test_current_user_carries_org_shape(monkeypatch):
    from backend import auth_gate
    from tests.test_roles import _req

    monkeypatch.setattr(settings, "agd_require_auth", True)
    monkeypatch.setattr(settings, "agd_admin_token", "tok")
    monkeypatch.setattr(settings, "agd_edge_admins", "boss@example.com")

    owner = await auth_gate.current_user(_req({"Authorization": "Bearer tok"}))
    assert owner["org_id"] == "default" and owner["org_role"] == "owner" and owner["auth_method"] == "token"
    boss = await auth_gate.current_user(_req({"Cf-Access-Authenticated-User-Email": "Boss@example.com"}))
    assert boss["org_role"] == "owner" and boss["workspace_role"] == "admin"
    member = await auth_gate.current_user(_req({"X-Forwarded-User": "someone@example.com"}))
    assert member["org_role"] == "member" and member["role"] == member["workspace_role"] == "operator"
    assert await auth_gate.current_user(_req()) is None
