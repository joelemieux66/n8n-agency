"""An open edge install (gate off): organisation administration needs the admin token.

A caller with no identity is a member of `default` there, not an owner. Reads of
the org record still work; every route that needs an owner or admin answers 403
with the sentence the UI turns into the admin token unlock.
"""

import pytest

from backend.config import settings
from backend.roles import INSTALL_ADMIN_DETAIL

TOKEN = "open-edge-admin-token-value"
BEARER = {"Authorization": f"Bearer {TOKEN}"}

ADMIN_ROUTES = [
    ("GET", "/api/orgs/default/members", None),
    ("GET", "/api/orgs/default/invites", None),
    ("POST", "/api/orgs/default/invites", {"email": "new@example.com", "org_role": "admin"}),
    ("GET", "/api/orgs/default/domains", None),
    ("POST", "/api/orgs/default/domains", {"domain": "example.com"}),
    ("GET", "/api/orgs/default/idp", None),
    ("DELETE", "/api/orgs/default/idp", None),
    ("GET", "/api/orgs/default/api-keys", None),
    ("POST", "/api/orgs/default/api-keys", {"name": "k", "role": "admin"}),
    ("GET", "/api/orgs/default/ingest-tokens", None),
    ("POST", "/api/orgs/default/ingest-tokens", {"name": "t"}),
    ("PATCH", "/api/orgs/default", {"name": "Renamed"}),
]


@pytest.fixture()
def open_edge(monkeypatch):
    monkeypatch.setattr(settings, "agd_auth_mode", "edge")
    monkeypatch.setattr(settings, "agd_require_auth", False)
    monkeypatch.setattr(settings, "agd_admin_token", TOKEN)


async def test_a_caller_with_no_identity_is_a_member_of_the_default_org(client, open_edge):
    r = await client.get("/api/orgs/default")
    assert r.status_code == 200
    assert r.json()["my_role"] == "member"


@pytest.mark.parametrize("method,path,body", ADMIN_ROUTES)
async def test_org_administration_is_refused_without_the_admin_token(client, open_edge, method, path, body):
    r = await client.request(method, path, json=body)
    assert r.status_code == 403, r.text
    detail = r.json()["detail"]
    assert detail.startswith(INSTALL_ADMIN_DETAIL)
    assert "AGD_ADMIN_TOKEN" in detail and TOKEN not in detail


async def test_a_listed_edge_name_in_a_header_is_still_a_member(client, open_edge, monkeypatch):
    """AGD_EDGE_ADMINS has no effect while the gate is off: the header is whatever the caller typed."""
    monkeypatch.setattr(settings, "agd_edge_admins", "boss@example.com")
    spoofed = {"X-Forwarded-User": "boss@example.com"}
    assert (await client.get("/api/orgs/default", headers=spoofed)).json()["my_role"] == "member"
    r = await client.post("/api/orgs/default/api-keys", json={"name": "k", "role": "admin"}, headers=spoofed)
    assert r.status_code == 403 and r.json()["detail"].startswith(INSTALL_ADMIN_DETAIL)
    for header in ("X-Forwarded-User", "Cf-Access-Authenticated-User-Email"):
        r = await client.get("/api/orgs/default/members", headers={header: "boss@example.com"})
        assert r.status_code == 403, header


async def test_the_admin_token_is_the_owner(client, open_edge):
    assert (await client.get("/api/orgs/default", headers=BEARER)).json()["my_role"] == "owner"
    for path in ("/api/orgs/default/members", "/api/orgs/default/api-keys", "/api/orgs/default/ingest-tokens"):
        assert (await client.get(path, headers=BEARER)).status_code == 200, path


async def test_a_wrong_bearer_stays_a_member(client, open_edge):
    wrong = {"Authorization": "Bearer not-the-token"}
    assert (await client.get("/api/orgs/default", headers=wrong)).json()["my_role"] == "member"
    r = await client.get("/api/orgs/default/members", headers=wrong)
    assert r.status_code == 403 and "not-the-token" not in r.text


async def test_a_gated_edge_member_keeps_the_plain_refusal(client, monkeypatch):
    monkeypatch.setattr(settings, "agd_auth_mode", "edge")
    monkeypatch.setattr(settings, "agd_require_auth", True)
    monkeypatch.setattr(settings, "agd_edge_admins", "boss@example.com")
    r = await client.get("/api/orgs/default/members", headers={"X-Forwarded-User": "someone@example.com"})
    assert r.status_code == 403 and r.json()["detail"] == "org_role_required"
