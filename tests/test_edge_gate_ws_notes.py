"""Edge mode with AGD_REQUIRE_AUTH: the event stream and the notes vault need an identity.

Both were reachable by any caller that could reach the port. /ws carried every
broadcast event; /api/notes read, wrote and archived vault files.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from backend.auth import mode
from backend.config import settings

TOKEN = "s3cr3t-admin"


@pytest.fixture()
def gate(monkeypatch):
    def _set(on: bool) -> None:
        mode.reset_warnings()
        monkeypatch.setattr(settings, "agd_auth_mode", "edge")
        monkeypatch.setattr(settings, "agd_require_auth", on)
        monkeypatch.setattr(settings, "agd_admin_token", TOKEN)

    return _set


# ── /ws ───────────────────────────────────────────────────────────────────────


def _ws_opens(headers: dict[str, str] | None = None) -> int | None:
    """None when the upgrade is accepted, else the close code."""
    from backend.main import app

    try:
        with TestClient(app).websocket_connect("/ws", headers=headers or {}):
            return None
    except WebSocketDisconnect as exc:
        return exc.code


def test_ws_refuses_an_anonymous_upgrade_when_the_gate_is_on(gate):
    gate(True)
    assert _ws_opens() == 4401
    assert _ws_opens({"Authorization": "Bearer wrong"}) == 4401


@pytest.mark.parametrize("headers", [{"X-Forwarded-User": "ops@example.com"},
                                     {"Cf-Access-Authenticated-User-Email": "ops@example.com"},
                                     {"Authorization": f"Bearer {TOKEN}"}])
def test_ws_accepts_an_edge_identity_or_the_admin_bearer(gate, headers):
    gate(True)
    assert _ws_opens(headers) is None


def test_ws_stays_open_when_the_gate_is_off(gate):
    gate(False)
    assert _ws_opens() is None


# ── /api/notes ────────────────────────────────────────────────────────────────


@pytest.fixture()
def notes(tmp_data_dir):
    from backend.modules.notes import storage

    with patch.object(storage, "VAULT_DIR", tmp_data_dir / "notes"):
        yield


EDGE = {"X-Forwarded-User": "ops@example.com"}
READS = [("GET", "/api/notes/tree"), ("GET", "/api/notes/search?q=x"), ("GET", "/api/notes/tags"),
         ("GET", "/api/notes/user/a.md"), ("GET", "/api/notes/user/a.md/backlinks")]
WRITES = [("PUT", "/api/notes/user/a.md"), ("POST", "/api/notes/user/a.md/append"),
          ("DELETE", "/api/notes/user/a.md"), ("POST", "/api/notes/reindex")]


async def _call(client, method, path, headers=None):
    body = {"json": {"content": "# A"}} if method in ("PUT", "POST") and not path.endswith("/reindex") else {}
    return await client.request(method, path, headers=headers or {}, **body)


@pytest.mark.parametrize("method,path", READS + WRITES)
async def test_notes_refuse_an_anonymous_caller_when_the_gate_is_on(client, notes, gate, method, path):
    gate(True)
    r = await _call(client, method, path)
    assert r.status_code == 401, (method, path, r.status_code, r.text[:80])


async def test_notes_serve_a_listed_edge_admin_and_the_admin_bearer(client, notes, gate, monkeypatch):
    gate(True)
    monkeypatch.setattr(settings, "agd_edge_admins", EDGE["X-Forwarded-User"])
    assert (await _call(client, "PUT", "/api/notes/user/a.md", EDGE)).status_code == 200
    assert (await _call(client, "GET", "/api/notes/tree", {"Authorization": f"Bearer {TOKEN}"})).status_code == 200


async def test_notes_require_install_authority_even_with_the_gate_off(client, notes, gate):
    gate(False)
    assert (await _call(client, "PUT", "/api/notes/user/a.md")).status_code == 403
    assert (await _call(client, "GET", "/api/notes/tree")).status_code == 403


@pytest.mark.parametrize("method,path", READS + WRITES)
async def test_ordinary_edge_identity_cannot_access_the_install_vault(client, notes, gate, method, path):
    gate(True)
    assert (await _call(client, method, path, EDGE)).status_code == 403
