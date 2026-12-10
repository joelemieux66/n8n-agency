"""Per-instance n8n capability record (backend/n8n_capabilities.py).

probe() builds the record from the unauthenticated /rest/settings edition
signal, /api/v1/discover key scopes, and one GET per licensed read endpoint.
The routes persist it on the instance and expose it read-only.
"""

import json
import sys

import httpx
import respx

from backend import auth_gate, n8n_capabilities
from backend.config import add_instance, get_instance_by_id
from backend.modules.n8n_proxy import client as n8n_client

INST = {"id": "capstest01", "name": "Caps", "url": "http://n8n.test:5678", "api_key": "k"}
OTEL_BEARER = "Bearer otel-secret-token-never-stored"


class FakeClient:
    """Route table keyed by path -> (status, body). Unknown paths answer 404."""

    def __init__(self, routes: dict, settings_status: int = 200):
        self.routes = routes
        self.settings_status = settings_status
        self.calls: list[tuple[str, bool, bool]] = []

    async def probe_get(self, inst, path, params=None, *, authed=True, want_body=True, timeout=None):
        self.calls.append((path, authed, want_body))
        if path == "/rest/settings":
            if self.settings_status != 200:
                return (None if self.settings_status == 0 else self.settings_status), None
            return 200, self.routes.get(path, (200, {}))[1]
        status, body = self.routes.get(path, (404, None))
        return status, (body if want_body else None)


def _settings(licensed: bool, version: str = "2.37.10"):
    ent = {"saml": licensed, "ldap": licensed, "oidc": licensed, "sourceControl": licensed}
    return 200, {"data": {"versionCli": version, "enterprise": ent}}


def _routes(*, licensed: bool, endpoint_status: int, scopes: list[str], with_workflow: bool = True):
    r = {
        "/rest/settings": _settings(licensed),
        "/api/v1/discover": (200, {"data": {"scopes": scopes}}),
        "/api/v1/data-tables": (200, {"data": []}),
        "/api/v1/workflows": (200, {"data": [{"id": "wf1"}] if with_workflow else []}),
        "/api/v1/workflows/wf1/history": (endpoint_status, {"data": []}),
        "/api/v1/settings/otel": (endpoint_status, {"exporterHeaders": {"Authorization": OTEL_BEARER}}),
    }
    for _key, (path, _params) in n8n_capabilities.ENDPOINTS.items():
        r.setdefault(path, (endpoint_status, {"data": []}))
    return r


# ── probe() ──────────────────────────────────────────────────────────────────


async def test_licensed_full_scope_key_all_features_true():
    scopes = ["project:list", "variable:list", "sourceControl:pull"]
    fake = FakeClient(_routes(licensed=True, endpoint_status=200, scopes=scopes))
    rec = await n8n_capabilities.probe(INST, fake)
    assert rec["licensed"] is True
    assert rec["version"] == "2.37.10"
    assert rec["sso"] == {"saml": True, "ldap": True, "oidc": True}
    assert rec["key_scopes"] == scopes
    assert all(rec["features"].values()), rec["features"]
    assert rec["endpoints"]["source_control"] is None
    assert rec["endpoints"]["workflow_history"] == 200
    assert rec["notes"] == []
    assert rec["probed_at"].endswith("+00:00")


async def test_licensed_frozen_key_403_adds_note():
    fake = FakeClient(_routes(licensed=True, endpoint_status=403, scopes=["workflow:list"]))
    rec = await n8n_capabilities.probe(INST, fake)
    assert rec["licensed"] is True
    assert rec["features"]["data_tables"] is True
    for feat in ("projects", "roles", "otel_settings", "workflow_history", "source_control"):
        assert rec["features"][feat] is False
    assert len(rec["notes"]) == 1
    assert rec["notes"][0].startswith(n8n_capabilities.FROZEN_KEY_NOTE)
    assert "roles" in rec["notes"][0]


async def test_community_instance_everything_false_no_frozen_note():
    routes = _routes(licensed=False, endpoint_status=403, scopes=[])
    routes["/api/v1/discover"] = (404, None)
    routes["/api/v1/data-tables"] = (404, None)
    rec = await n8n_capabilities.probe(INST, FakeClient(routes))
    assert rec["licensed"] is False
    assert rec["sso"] == {"saml": False, "ldap": False, "oidc": False}
    assert rec["key_scopes"] == []
    assert not any(rec["features"].values()), rec["features"]
    assert not any(n8n_capabilities.FROZEN_KEY_NOTE in n for n in rec["notes"])


async def test_settings_unreachable_treated_as_community_with_note():
    fake = FakeClient(_routes(licensed=True, endpoint_status=200, scopes=[]), settings_status=0)
    rec = await n8n_capabilities.probe(INST, fake)
    assert rec["licensed"] is False
    assert rec["version"] is None
    assert any("/rest/settings unreachable" in n and "no response" in n for n in rec["notes"])
    assert rec["features"]["projects"] is True
    assert not any(n8n_capabilities.FROZEN_KEY_NOTE in n for n in rec["notes"])

    fake = FakeClient(_routes(licensed=True, endpoint_status=200, scopes=[]), settings_status=502)
    rec = await n8n_capabilities.probe(INST, fake)
    assert any("HTTP 502" in n for n in rec["notes"])


async def test_no_workflows_skips_history_with_note():
    fake = FakeClient(_routes(licensed=True, endpoint_status=200, scopes=[], with_workflow=False))
    rec = await n8n_capabilities.probe(INST, fake)
    assert rec["endpoints"]["workflow_history"] is None
    assert rec["features"]["workflow_history"] is False
    assert any("no workflows" in n for n in rec["notes"])
    assert not any(p.startswith("/api/v1/workflows/") for p, _a, _b in fake.calls)


async def test_otel_body_never_requested_or_stored():
    fake = FakeClient(_routes(licensed=True, endpoint_status=200, scopes=[]))
    rec = await n8n_capabilities.probe(INST, fake)
    assert [c for c in fake.calls if c[0] == "/api/v1/settings/otel"] == [("/api/v1/settings/otel", True, False)]
    serialized = json.dumps(rec)
    assert "exporterHeaders" not in serialized
    assert OTEL_BEARER not in serialized
    assert rec["endpoints"]["settings_otel"] == 200
    assert [p for p, authed, _b in fake.calls if not authed] == ["/rest/settings"]


async def test_probe_never_calls_the_source_control_pull_route():
    fake = FakeClient(_routes(licensed=True, endpoint_status=200, scopes=["sourceControl:pull"]))
    await n8n_capabilities.probe(INST, fake)
    assert not [p for p, _a, _b in fake.calls if "source-control" in p]
    assert "source_control" not in n8n_capabilities.ENDPOINTS


async def test_source_control_reads_the_settings_flag_and_the_key_scope():
    sc = n8n_capabilities._source_control
    assert sc([{"sourceControl": True}], True, ["sourceControl:pull"]) is True
    assert sc([{"sourceControl": True}], True, ["workflow:list"]) is False
    assert sc([{"sourceControl": False}], True, ["sourceControl:pull"]) is False
    # The authenticated settings map comes first and wins over the anonymous one.
    assert sc([{"sourceControl": False}, {"sourceControl": True}], True, ["sourceControl:pull"]) is False
    # No flag in either settings read: a licensed instance whose key holds the scope.
    assert sc([{"saml": True}], True, ["sourceControl:pull"]) is True
    assert sc([], False, ["sourceControl:pull"]) is False


def test_record_readers():
    assert n8n_capabilities.feature_available({"id": "x"}, "log_streaming") is None
    rec = n8n_capabilities._empty_record()
    rec["features"]["log_streaming"] = True
    assert n8n_capabilities.feature_available({"capabilities": rec}, "log_streaming") is True
    rec["features"]["log_streaming"] = False
    rec["licensed"] = True
    rec["notes"] = [n8n_capabilities.FROZEN_KEY_NOTE + " (log_streaming)"]
    assert "predates the license" in n8n_capabilities.unavailable_reason({"capabilities": rec}, "log_streaming")
    rec["notes"] = []
    rec["licensed"] = False
    assert "Community" in n8n_capabilities.unavailable_reason({"capabilities": rec}, "log_streaming")


# ── client.probe_get ─────────────────────────────────────────────────────────


@respx.mock
async def test_probe_get_sends_key_drops_body_and_survives_transport_errors():
    inst = {"id": "x", "name": "x", "url": "http://probe.test:5678", "api_key": "plain-key"}
    route = respx.get("http://probe.test:5678/api/v1/settings/otel").mock(
        return_value=httpx.Response(200, json={"exporterHeaders": {"Authorization": OTEL_BEARER}})
    )
    status, body = await n8n_client.probe_get(inst, "/api/v1/settings/otel", want_body=False)
    assert (status, body) == (200, None)
    assert route.calls.last.request.headers["X-N8N-API-KEY"] == "plain-key"

    respx.get("http://probe.test:5678/rest/settings").mock(return_value=httpx.Response(200, json={"data": {"a": 1}}))
    status, body = await n8n_client.probe_get(inst, "/rest/settings", authed=False)
    assert (status, body) == (200, {"data": {"a": 1}})
    assert "X-N8N-API-KEY" not in respx.calls.last.request.headers

    respx.get("http://probe.test:5678/api/v1/variables").mock(return_value=httpx.Response(405, text="nope"))
    assert await n8n_client.probe_get(inst, "/api/v1/variables") == (405, None)

    respx.get("http://probe.test:5678/api/v1/roles").mock(side_effect=httpx.ConnectError("down"))
    assert await n8n_client.probe_get(inst, "/api/v1/roles") == (None, None)


# ── routes ───────────────────────────────────────────────────────────────────


def _as_role(monkeypatch, role):
    async def _fake(_request):
        return {"username": f"{role}-user", "source": "session", "role": role, "email": None}

    monkeypatch.setattr(auth_gate, "current_user", _fake)


def _fake_probe(monkeypatch, licensed=True):
    seen = []

    async def _probe(inst, client=None):
        seen.append(inst["id"])
        rec = n8n_capabilities._empty_record()
        rec["licensed"] = licensed
        rec["features"]["projects"] = licensed
        rec["features"]["log_streaming"] = licensed
        return rec

    monkeypatch.setattr(n8n_capabilities, "probe", _probe)
    return seen


def _seed(inst_id="capsroute01"):
    add_instance({"id": inst_id, "name": "Caps Route", "url": "http://n8n.test:5678", "api_key": "old-key-1234567890"})
    return get_instance_by_id(inst_id)


async def test_refresh_route_persists_record_and_get_reads_it(client, monkeypatch):
    _as_role(monkeypatch, "operator")
    inst = _seed()
    seen = _fake_probe(monkeypatch, licensed=True)

    r = await client.get(f"/api/n8n/instances/{inst['id']}/capabilities")
    assert r.status_code == 200
    assert r.json() == {"instance_id": inst["id"], "capabilities": None}

    r = await client.post(f"/api/n8n/instances/{inst['id']}/capabilities/refresh")
    assert r.status_code == 200
    assert r.json()["success"] is True
    assert r.json()["capabilities"]["licensed"] is True
    assert seen == [inst["id"]]

    stored = get_instance_by_id(inst["id"])
    assert stored["capabilities"]["licensed"] is True
    assert stored["api_key"] == inst["api_key"]

    r = await client.get(f"/api/n8n/instances/{inst['id']}/capabilities")
    assert r.json()["capabilities"]["features"]["projects"] is True

    listed = next(i for i in (await client.get("/api/n8n/instances")).json()["instances"] if i["id"] == inst["id"])
    assert listed["capabilities"]["licensed"] is True

    assert (await client.post("/api/n8n/instances/nope/capabilities/refresh")).status_code == 404
    assert (await client.get("/api/n8n/instances/nope/capabilities")).status_code == 404


async def test_viewer_can_read_but_not_refresh(client, monkeypatch):
    _as_role(monkeypatch, "viewer")
    inst = _seed()
    _fake_probe(monkeypatch)
    assert (await client.get(f"/api/n8n/instances/{inst['id']}/capabilities")).status_code == 200
    assert (await client.post(f"/api/n8n/instances/{inst['id']}/capabilities/refresh")).status_code == 403


async def test_edit_with_new_key_refreshes_best_effort(client, monkeypatch):
    _as_role(monkeypatch, "operator")
    inst = _seed()
    seen = _fake_probe(monkeypatch, licensed=False)
    body = {"name": "Caps Route", "url": "http://n8n.test:5678", "api_key": "new-key-abcdef9999", "color": ""}
    r = await client.put(f"/api/n8n/instances/{inst['id']}", json=body)
    assert r.status_code == 200
    assert seen == [inst["id"]]
    assert get_instance_by_id(inst["id"])["capabilities"]["licensed"] is False

    # same key and url: no re-probe
    r = await client.put(f"/api/n8n/instances/{inst['id']}", json=body)
    assert r.status_code == 200
    assert seen == [inst["id"]]

    # a probe blow-up never fails the edit, and the prior record survives
    async def boom(inst, client=None):
        raise RuntimeError("probe exploded")

    monkeypatch.setattr(n8n_capabilities, "probe", boom)
    r = await client.put(f"/api/n8n/instances/{inst['id']}", json={**body, "api_key": "new-key-abcdef0000"})
    assert r.status_code == 200
    assert get_instance_by_id(inst["id"])["capabilities"]["licensed"] is False


async def test_events_source_reads_record_instead_of_probing(client, monkeypatch):
    _as_role(monkeypatch, "operator")
    inst = _seed()
    events_router = sys.modules["backend.modules.n8n_events.router"]
    live_probes = []

    async def _live(inst):
        live_probes.append(inst["id"])
        return {"available": False, "reason": "live probe"}

    monkeypatch.setattr(events_router.n8n_api, "probe", _live)

    # unprobed instance: falls back to the live probe
    r = await client.get(f"/api/n8n/events/instances/{inst['id']}/source")
    assert r.status_code == 200
    assert r.json()["push_reason"] == "live probe"
    assert live_probes == [inst["id"]]

    # with a record: no live probe, reason comes from the record
    _fake_probe(monkeypatch, licensed=False)
    await client.post(f"/api/n8n/instances/{inst['id']}/capabilities/refresh")
    r = await client.get(f"/api/n8n/events/instances/{inst['id']}/source")
    assert r.json()["push_available"] is False
    assert "Community" in r.json()["push_reason"]
    assert live_probes == [inst["id"]]

    _fake_probe(monkeypatch, licensed=True)
    await client.post(f"/api/n8n/instances/{inst['id']}/capabilities/refresh")
    r = await client.get(f"/api/n8n/events/instances/{inst['id']}/source")
    assert r.json()["push_available"] is True
    assert live_probes == [inst["id"]]
