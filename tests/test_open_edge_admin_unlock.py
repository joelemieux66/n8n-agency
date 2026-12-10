"""An open edge install (gate off): what the auth state tells the UI, and what a refused route says.

Installation administration needs the AGD_ADMIN_TOKEN bearer there. The UI
offers an unlock from two booleans; the token itself is never in a response.
"""

import pytest

from backend import roles
from backend.config import settings

TOKEN = "open-edge-admin-token-value"


@pytest.fixture()
def open_edge(monkeypatch):
    def _set(token: str = "") -> None:
        monkeypatch.setattr(settings, "agd_auth_mode", "edge")
        monkeypatch.setattr(settings, "agd_require_auth", False)
        monkeypatch.setattr(settings, "agd_admin_token", token)

    return _set


async def test_auth_state_says_whether_the_admin_token_is_configured(client, open_edge):
    open_edge("")
    state = (await client.get("/api/auth/state")).json()
    assert state["open_edge"] is True
    assert state["admin_token_configured"] is False
    assert state["install_admin"] is False

    open_edge(TOKEN)
    response = await client.get("/api/auth/state")
    state = response.json()
    assert state["open_edge"] is True
    assert state["admin_token_configured"] is True
    assert state["install_admin"] is False
    assert TOKEN not in response.text


async def test_auth_state_confirms_the_bearer_and_never_echoes_it(client, open_edge):
    open_edge(TOKEN)
    good = await client.get("/api/auth/state", headers={"Authorization": f"Bearer {TOKEN}"})
    assert good.json()["install_admin"] is True
    assert TOKEN not in good.text
    wrong = await client.get("/api/auth/state", headers={"Authorization": "Bearer not-the-token"})
    assert wrong.json()["install_admin"] is False
    assert "not-the-token" not in wrong.text


async def test_status_auth_block_carries_the_same_booleans(client, open_edge):
    open_edge(TOKEN)
    auth = (await client.get("/api/status")).json()["auth"]
    assert auth["open_edge"] is True and auth["admin_token_configured"] is True and auth["install_admin"] is False
    unlocked = (await client.get("/api/status", headers={"Authorization": f"Bearer {TOKEN}"})).json()["auth"]
    assert unlocked["install_admin"] is True


async def test_gated_edge_and_local_mode_do_not_say_whether_a_token_is_set(client, monkeypatch):
    monkeypatch.setattr(settings, "agd_auth_mode", "edge")
    monkeypatch.setattr(settings, "agd_require_auth", True)
    monkeypatch.setattr(settings, "agd_admin_token", TOKEN)
    state = (await client.get("/api/auth/state")).json()
    assert state["open_edge"] is False and "admin_token_configured" not in state

    monkeypatch.setattr(settings, "agd_auth_mode", "local")
    state = (await client.get("/api/auth/state")).json()
    assert state["open_edge"] is False and "admin_token_configured" not in state


# The routes the first-run wizard and the admin views call first.
ADMIN_ROUTES = [
    ("GET", "/api/containers/status"),
    ("GET", "/api/mcp/servers"),
    ("GET", "/api/backups/settings"),
    ("POST", "/api/admin/setup-complete"),
    ("POST", "/api/admin/secrets"),
]


@pytest.mark.parametrize("method,path", ADMIN_ROUTES)
async def test_refusal_without_a_configured_token_names_both_ways_forward(client, open_edge, method, path):
    open_edge("")
    response = await client.request(method, path, json={} if method == "POST" else None)
    assert response.status_code == 403, response.text
    detail = response.json()["detail"]
    assert detail.startswith(roles.INSTALL_ADMIN_DETAIL)
    assert "AGD_ADMIN_TOKEN is not set" in detail
    assert "AGD_AUTH_MODE=local" in detail


@pytest.mark.parametrize("method,path", ADMIN_ROUTES)
async def test_refusal_with_a_configured_token_asks_for_the_bearer(client, open_edge, method, path):
    open_edge(TOKEN)
    response = await client.request(method, path, json={} if method == "POST" else None)
    assert response.status_code == 403, response.text
    detail = response.json()["detail"]
    assert detail.startswith(roles.INSTALL_ADMIN_DETAIL)
    assert "send the AGD_ADMIN_TOKEN bearer" in detail and "AGD_AUTH_MODE=local" in detail
    assert TOKEN not in detail


async def test_a_wrong_bearer_is_told_so_without_either_value(client, open_edge):
    open_edge(TOKEN)
    response = await client.post("/api/admin/setup-complete", json={},
                                 headers={"Authorization": "Bearer a-wrong-guess"})
    assert response.status_code == 403
    detail = response.json()["detail"]
    assert detail.startswith(roles.INSTALL_ADMIN_DETAIL)
    assert "not the configured AGD_ADMIN_TOKEN" in detail
    assert TOKEN not in detail and "a-wrong-guess" not in detail


async def test_the_bearer_opens_the_refused_routes(client, open_edge):
    open_edge(TOKEN)
    headers = {"Authorization": f"Bearer {TOKEN}"}
    assert (await client.post("/api/admin/setup-complete", json={}, headers=headers)).status_code == 200
    assert (await client.get("/api/backups/settings", headers=headers)).status_code == 200
    assert (await client.get("/api/mcp/servers", headers=headers)).status_code == 200


async def test_operator_read_without_an_identity_names_the_ways_forward(client, open_edge):
    """`require_install_role` below admin: an open install has no installation identity."""
    open_edge("")
    response = await client.get("/api/admin/secrets")
    assert response.status_code == 403
    detail = response.json()["detail"]
    assert detail.startswith(roles.INSTALL_IDENTITY_DETAIL)
    assert "AGD_ADMIN_TOKEN is not set" in detail and "AGD_AUTH_MODE=local" in detail


async def test_other_modes_keep_the_short_detail(client, monkeypatch):
    monkeypatch.setattr(settings, "agd_auth_mode", "edge")
    monkeypatch.setattr(settings, "agd_require_auth", True)
    monkeypatch.setattr(settings, "agd_admin_token", TOKEN)
    monkeypatch.setattr(settings, "agd_edge_admins", "")
    response = await client.get("/api/backups/settings", headers={"X-Forwarded-User": "ops@example.com"})
    assert response.status_code == 403
    assert response.json()["detail"] == roles.INSTALL_ADMIN_DETAIL
