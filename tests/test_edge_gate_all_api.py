"""Edge mode with AGD_REQUIRE_AUTH: every /api/* path needs an identity, not only the gated routers.

Routers with no dependency (status, errors, messages, insights, workspaces,
themes, knowledge, vault, second brain, assistant) answered an anonymous caller.
The check now sits in the session middleware, with the same open paths as the
accounts modes.
"""

from __future__ import annotations

import pytest

from backend.auth import middleware, mode
from backend.config import settings

TOKEN = "s3cr3t-admin"
EDGE = {"X-Forwarded-User": "ops@example.com"}
BEARER = {"Authorization": f"Bearer {TOKEN}"}

INSTALL_READS = {"/api/vault/status", "/api/second-brain/stats", "/api/assistant/config", "/api/knowledge/sources"}

# Answered 200 with no identity on 2026-11-23.
WAS_OPEN = ["/api/knowledge/sources", "/api/vault/status", "/api/themes", "/api/second-brain/stats",
            "/api/messages", "/api/errors", "/api/insights", "/api/assistant/config", "/api/workspaces",
            "/api/status"]
WRITES = [("POST", "/api/workspaces"), ("DELETE", "/api/errors"), ("POST", "/api/assistant/config"),
          ("POST", "/api/themes/active"), ("POST", "/api/knowledge/sources"), ("POST", "/api/errors/sync"),
          ("DELETE", "/api/messages"), ("POST", "/api/telemetry/event"), ("PUT", "/api/no-such-route")]
# Paths that carry their own check or must answer without an identity.
OPEN = [("GET", "/api/auth/state"), ("POST", "/api/errors/webhook"), ("POST", "/api/messages/webhook"),
        ("POST", "/api/otel/v1/traces"), ("POST", "/api/llm-cost/ingest"), ("GET", "/api/v1/workflows"),
        ("POST", "/api/n8n/events/ingest/x"), ("POST", "/api/mcp-dashboard")]


@pytest.fixture()
def gate(monkeypatch):
    def _set(on: bool) -> None:
        mode.reset_warnings()
        monkeypatch.setattr(settings, "agd_auth_mode", "edge")
        monkeypatch.setattr(settings, "agd_require_auth", on)
        monkeypatch.setattr(settings, "agd_admin_token", TOKEN)

    return _set


def _refused(r) -> bool:
    return r.status_code == 401 and r.json().get("detail") == "Authentication required"


@pytest.mark.parametrize("path", WAS_OPEN)
async def test_reads_refuse_an_anonymous_caller(client, gate, path):
    gate(True)
    r = await client.get(path)
    assert _refused(r), (path, r.status_code, r.text[:80])
    assert _refused(await client.get(path, headers={"Authorization": "Bearer wrong"}))


@pytest.mark.parametrize("method,path", WRITES)
async def test_writes_refuse_an_anonymous_caller(client, gate, method, path):
    gate(True)
    r = await client.request(method, path, json={})
    assert _refused(r), (method, path, r.status_code, r.text[:80])


@pytest.mark.parametrize("path", WAS_OPEN)
@pytest.mark.parametrize("headers", [EDGE, {"Cf-Access-Authenticated-User-Email": "ops@example.com"}, BEARER])
async def test_reads_serve_an_edge_identity_and_the_admin_bearer(client, gate, path, headers):
    gate(True)
    r = await client.get(path, headers=headers)
    expected = 403 if path in INSTALL_READS and headers != BEARER else 200
    assert r.status_code == expected, (path, r.status_code, r.text[:80])


@pytest.mark.parametrize("path", WAS_OPEN)
async def test_reads_stay_open_when_the_gate_is_off(client, gate, path):
    gate(False)
    r = await client.get(path)
    expected = 403 if path in INSTALL_READS else 200
    assert r.status_code == expected, (path, r.status_code, r.text[:80])


@pytest.mark.parametrize("method,path", OPEN)
async def test_open_paths_are_not_refused_by_the_gate(client, gate, method, path):
    gate(True)
    r = await client.request(method, path, json={})
    assert not _refused(r), (method, path, r.text[:80])


async def test_every_documented_api_route_refuses_an_anonymous_caller(client, gate):
    from backend.main import app

    gate(True)
    seen = 0
    for path, item in app.openapi()["paths"].items():
        if not path.startswith("/api/") or middleware.is_open(path):
            continue
        url = path.replace("{", "").replace("}", "")
        for method in item:
            if method in ("get", "post", "put", "patch", "delete"):
                r = await client.request(method.upper(), url)
                assert _refused(r), (method, path, r.status_code)
                seen += 1
    assert seen > 300


async def test_a_cors_preflight_and_the_app_shell_pass(client, gate):
    gate(True)
    r = await client.options("/api/status", headers={"Origin": "http://x.test", "Access-Control-Request-Method": "GET"})
    assert not _refused(r)
    assert (await client.get("/")).status_code == 200
    assert (await client.get("/js/app.js")).status_code == 200


async def test_a_host_self_call_with_the_internal_token_passes(client, gate):
    from backend.modules._runtime import identity

    gate(True)
    r = await client.get("/api/status", headers=identity.internal_headers("viewer"))
    assert r.status_code == 200


async def test_local_mode_keeps_its_own_answer(client, monkeypatch):
    mode.reset_warnings()
    monkeypatch.setattr(settings, "agd_auth_mode", "local")
    monkeypatch.setattr(settings, "agd_require_auth", True)
    r = await client.get("/api/status", headers=EDGE)
    assert r.status_code == 401 and r.json()["detail"] == "login_required"
