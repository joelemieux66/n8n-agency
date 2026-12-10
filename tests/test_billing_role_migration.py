"""Migration 023: the billing org role leaves the database.

Memberships become member with no workspace roles, open invites are revoked,
IdP group rules that map to billing become member with no workspace roles.
An owner in a group whose rule mapped to billing still signs in through SSO.
"""

from __future__ import annotations

import json

from backend.auth import store
from backend.db import run_migrations
from tests import test_auth_phase1 as p1
from tests import test_auth_phase2 as p2

OWNER, _client, _setup_owner = p1.OWNER, p1._client, p1._setup_owner
local_mode, outbox, c = p1.local_mode, p1.outbox, p1.c  # fixtures re-registered for this module
idp, txt = p2.idp, p2.txt
DOMAIN = p2.DOMAIN

RULES = [{"group": "finance", "org_role": "billing", "workspace_roles": {"*": "admin"}},
         {"group": "ops", "org_role": "member", "workspace_roles": {"*": "operator"}},
         {"group": "billing", "org_role": "admin", "workspace_roles": {}}]


async def _store_rules(db, rules) -> None:
    """Write rules the way the release before the migration could, past today's validation."""
    await db.execute("UPDATE idps SET group_role_map_json = ? WHERE org_id = 'default'", (json.dumps(rules),))
    await db.commit()


async def _replay_023(db) -> list[str]:
    await db.execute("DELETE FROM schema_migrations WHERE version = '023'")
    await db.commit()
    return await run_migrations(db)


async def _member(db, email: str, org_role: str, ws: dict, managed_by: str) -> str:
    uid = await store.create_user(db, display_name=email, email=email, verified=True)
    await store.ensure_membership(db, "default", uid, "member", {})
    await db.execute(
        "UPDATE memberships SET org_role = ?, workspace_roles_json = ?, managed_by = ? WHERE user_id = ?",
        (org_role, json.dumps(ws), managed_by, uid),
    )
    return uid


async def test_023_moves_billing_rows_to_member_without_workspace_roles(c, idp, txt, test_db):
    await _setup_owner(c)
    await p2._claim_domain(c, txt)
    await p2._put_idp(c)
    await _store_rules(test_db, RULES)
    by_rule = await _member(test_db, f"fin@{DOMAIN}", "billing", {"*": "admin"}, "idp")
    by_admin = await _member(test_db, f"books@{DOMAIN}", "billing", {}, "admin")
    ops = await _member(test_db, f"ops@{DOMAIN}", "member", {"*": "operator"}, "idp")
    tokens = {}
    for email in ("open@x.test", "kept@x.test", "used@x.test"):
        r = await c.post("/api/orgs/default/invites", json={"email": email, "org_role": "member"})
        assert r.status_code == 200, r.text
        tokens[email] = r.json()["link"].split("invite=")[1]
    await test_db.execute("UPDATE invites SET org_role = 'billing' WHERE email IN ('open@x.test', 'used@x.test')")
    await test_db.execute("UPDATE invites SET accepted_at = agd_now() WHERE email = 'used@x.test'")
    await test_db.commit()

    assert await _replay_023(test_db) == ["023"]

    rows = {r["user_id"]: dict(r) for r in await test_db.fetch("SELECT * FROM memberships")}
    assert (rows[by_rule]["org_role"], rows[by_rule]["workspace_roles_json"], rows[by_rule]["managed_by"]) == \
        ("member", "{}", "idp")
    assert (rows[by_admin]["org_role"], rows[by_admin]["workspace_roles_json"], rows[by_admin]["managed_by"]) == \
        ("member", "{}", "admin")
    assert json.loads(rows[ops]["workspace_roles_json"]) == {"*": "operator"}
    assert sorted(r["org_role"] for r in rows.values()) == ["member", "member", "member", "owner"]

    inv = {r["email"]: dict(r) for r in await test_db.fetch(
        "SELECT email, accepted_at, revoked_at FROM invites WHERE revoked_at IS NULL OR org_role = 'billing'")}
    assert inv["open@x.test"]["revoked_at"] and inv["kept@x.test"]["revoked_at"] is None
    assert inv["used@x.test"]["revoked_at"] is None and inv["used@x.test"]["accepted_at"]
    assert (await c.get(f"/api/auth/invites/{tokens['open@x.test']}")).status_code == 404
    assert (await c.get(f"/api/auth/invites/{tokens['kept@x.test']}")).status_code == 200

    rules = (await c.get("/api/orgs/default/idp")).json()["idp"]["group_role_map"]
    assert rules == [{"group": "finance", "org_role": "member", "workspace_roles": {}}, RULES[1], RULES[2]]
    # The stored rules pass today's validation, so the provider form saves them back unchanged.
    await p2._put_idp(c, group_role_map=rules)

    # The admin-managed row can be changed; the IdP-managed one follows its rule.
    r = await c.patch(f"/api/orgs/default/members/{by_admin}", json={"workspace_roles": {"*": "viewer"}})
    assert r.status_code == 200, r.text
    # A login through the migrated rule lands as a member with no workspace role.
    async with _client() as fin:
        r = await p2._drive(c, idp, {"sub": "fin-1", "email": f"fin@{DOMAIN}", "groups": ["finance", "ops"]},
                            client=fin)
        assert r.status_code == 303, r.text
        me = (await fin.get("/api/auth/me")).json()
        assert me["org_role"] == "member" and me["role"] == ""
        assert (await fin.get("/api/notes/tree")).status_code == 403
        assert (await fin.get("/api/orgs/default/members")).status_code == 403

    # Replaying it changes nothing.
    before = await test_db.fetch("SELECT group_role_map_json FROM idps")
    assert await _replay_023(test_db) == ["023"]
    assert await test_db.fetch("SELECT group_role_map_json FROM idps") == before
    assert not await test_db.fetch("SELECT 1 FROM memberships WHERE org_role = 'billing'")


async def test_sole_owner_in_a_billing_mapped_group_still_signs_in(c, idp, txt, test_db):
    """sso_mode=required, break-glass off, the only owner sits in the group the stored rule sends to billing."""
    await p2._make_required(c, txt, idp)
    assert (await c.patch("/api/orgs/default", json={"sso_breakglass_owners": False})).status_code == 200
    await _store_rules(test_db, RULES)
    claims = {"sub": "owner-sub", "email": OWNER["email"].lower(), "groups": ["finance"]}

    # Before the migration has run: the stored rule neither refuses the owner nor changes the role.
    async with _client() as owner:
        r = await p2._drive(c, idp, claims, client=owner)
        assert r.status_code == 303 and owner.cookies.get("agd_session"), r.text
        assert (await owner.get("/api/auth/me")).json()["org_role"] == "owner"

    assert await _replay_023(test_db) == ["023"]
    async with _client() as owner:
        r = await p2._drive(c, idp, claims, client=owner)
        assert r.status_code == 303 and owner.cookies.get("agd_session"), r.text
        me = (await owner.get("/api/auth/me")).json()
        assert me["org_role"] == "owner" and me["role"] == "admin"
        # The owner can reach the provider settings to change the mapping.
        got = (await owner.get("/api/orgs/default/idp")).json()["idp"]["group_role_map"]
        assert got[0] == {"group": "finance", "org_role": "member", "workspace_roles": {}}
    row = (await test_db.fetch("SELECT org_role, managed_by FROM memberships WHERE org_role = 'owner'"))[0]
    assert row["managed_by"] == "admin"
