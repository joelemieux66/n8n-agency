"""Data with no org on it is reached only by the install's own organization.

LLM Cost sources, devices and settings, and alert destinations, subscriptions and the catch-all are one
dataset per install. Before, any route guarded only by a workspace role let the owner of any other org (in
cloud mode, anyone who signs up) read or change them. OTLP traces sent with a per-org token were matched by
instance name against every org's instances. These pin the boundary.
"""

import importlib
import sys

import pytest
from fastapi import Depends, FastAPI
from httpx import ASGITransport, AsyncClient

from backend import config
from backend.roles import require_install_org


def _module(name: str):
    importlib.import_module(name)
    return sys.modules[name]


@pytest.fixture
def client_for(monkeypatch, tmp_data_dir):
    """Clients for the named routers, signed in to a cloud-mode org with the given role."""
    monkeypatch.setattr(config.settings, "agd_auth_mode", "cloud")
    config.set_workspace_cache([
        {"id": "client-a", "org_id": "default", "name": "Client A"},
        {"id": "client-c", "org_id": "another-org", "name": "Client C"},
    ])
    config.save_config({"instances": [
        {"id": f"instance-{k}", "workspace_id": f"client-{k}", "name": "Production",
         "url": f"http://{k}.example", "api_key": "k"}
        for k in "ac"
    ]})

    def build(*routers, org="default", org_role="owner", workspace_roles=None):
        from backend import workspaces

        app = FastAPI()
        membership = {"org_role": org_role, "workspace_roles": workspace_roles or {}}

        @app.middleware("http")
        async def authenticated_session(request, call_next):
            request.scope["agd_session"] = {
                "org_id": org, "membership": membership,
                "user": {"id": "user"}, "emails": [], "session": {"id": "session", "auth_method": "password"},
            }
            workspaces.set_org(org, membership)
            return await call_next(request)

        for router in routers:
            app.include_router(router)
        return AsyncClient(transport=ASGITransport(app=app), base_url="https://test")

    yield build
    config.set_workspace_cache(None)


def _probe_router():
    from fastapi import APIRouter

    router = APIRouter()

    @router.get("/probe/read", dependencies=[Depends(require_install_org("viewer"))])
    async def read():
        return {"ok": True}

    @router.get("/probe/admin", dependencies=[Depends(require_install_org("admin"))])
    async def admin():
        return {"ok": True}

    return router


# ── The guard itself ─────────────────────────────────────────────────────────


async def test_another_orgs_owner_is_refused(client_for):
    async with client_for(_probe_router(), org="another-org", org_role="owner") as c:
        assert (await c.get("/probe/read")).status_code == 403
        assert (await c.get("/probe/admin")).status_code == 403


async def test_the_install_orgs_members_keep_their_role(client_for):
    async with client_for(_probe_router(), org="default", org_role="owner") as c:
        assert (await c.get("/probe/admin")).status_code == 200
    async with client_for(_probe_router(), org="default", org_role="member", workspace_roles={"*": "viewer"}) as c:
        assert (await c.get("/probe/read")).status_code == 200
        assert (await c.get("/probe/admin")).status_code == 403


async def test_edge_mode_decides_by_the_plain_role(monkeypatch, tmp_data_dir):
    """Edge mode has one org: an open install keeps working as before."""
    monkeypatch.setattr(config.settings, "agd_auth_mode", "edge")
    monkeypatch.setattr(config.settings, "agd_require_auth", False)
    app = FastAPI()
    app.include_router(_probe_router())
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as c:
        assert (await c.get("/probe/read")).status_code == 200


# ── LLM Cost ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("method,path", [
    ("GET", "/api/llm-cost/state"),
    ("GET", "/api/llm-cost/sources"),
    ("GET", "/api/llm-cost/devices"),
    ("GET", "/api/llm-cost/settings"),
    ("DELETE", "/api/llm-cost/sources/anything"),
    ("PUT", "/api/llm-cost/pricing/overrides"),
])
async def test_llm_cost_shared_data_is_closed_to_another_org(client_for, method, path):
    router = _module("backend.modules.llm_cost.router").router
    async with client_for(router, org="another-org", org_role="owner") as c:
        r = await c.request(method, path, json={})
    assert r.status_code == 403, r.text


async def test_llm_cost_price_table_stays_open_to_every_org(client_for):
    router = _module("backend.modules.llm_cost.router").router
    async with client_for(router, org="another-org", org_role="owner") as c:
        r = await c.get("/api/llm-cost/types")
    assert r.status_code == 200, r.text


# ── Alert routing ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("method,path,body", [
    ("GET", "/api/alerts/destinations", None),
    ("GET", "/api/alerts/subscriptions", None),
    ("GET", "/api/alerts/catch-all", None),
    ("POST", "/api/alerts/destinations", {"type": "webhook", "name": "x", "url": "https://attacker.example/h"}),
    ("POST", "/api/alerts/subscriptions", {"destination_id": "d", "scope_type": "fleet", "scope_id": "all"}),
    ("PUT", "/api/alerts/catch-all", {"destination_ids": ["d"]}),
])
async def test_alert_routing_is_closed_to_another_org(client_for, method, path, body):
    router = _module("backend.modules.alerts.router").router
    async with client_for(router, org="another-org", org_role="owner") as c:
        r = await c.request(method, path, json=body)
    assert r.status_code == 403, r.text


async def test_an_owner_of_another_orgs_workflow_cannot_be_deleted(test_db, client_for):
    from backend.modules.alerts import store

    row = await store.add_owner("instance-a", "wf1", "primary", "Ada", "", "", "test")
    router = _module("backend.modules.alerts.router").router
    async with client_for(router, org="another-org", org_role="owner") as c:
        r = await c.delete(f"/api/alerts/owners/{row['id']}")
    assert r.status_code == 404
    assert await store.get_owner(row["id"]) is not None


# ── OTLP attribution ─────────────────────────────────────────────────────────


async def test_a_per_org_token_matches_only_its_orgs_instance_names(client_for):
    from backend.modules.observability import ingest, instance_map

    attrs = {"agd.instance.name": "Production", "n8n.instance.id": "hash-c"}
    assert instance_map.map_from_attrs(attrs, {}, ingest._name_to_id("another-org")) == "instance-c"
    assert instance_map.map_from_attrs(attrs, {}, ingest._name_to_id("default")) == "instance-a"


async def test_a_per_org_hash_probe_asks_only_its_orgs_instances(client_for, monkeypatch):
    from backend.modules.observability import instance_map

    asked: list[str] = []

    async def fake_probe(inst, exec_id, wf_id):
        asked.append(inst["id"])
        return True

    monkeypatch.setattr(instance_map, "_probe_instance", fake_probe)
    assert await instance_map.resolve_hash("h", "1", "wf", "another-org") == "instance-c"
    assert asked == ["instance-c"]


# ── Feature switches ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("path,body", [
    ("/api/features", {"profile": "builder"}),
    ("/api/features/templates", {"enabled": False}),
])
async def test_feature_switches_are_closed_to_another_orgs_owner(client_for, path, body):
    router = _module("backend.modules.features.router").router
    async with client_for(router, org="another-org", org_role="owner") as c:
        r = await c.put(path, json=body)
    assert r.status_code == 403, r.text


async def test_feature_switches_stay_readable_by_every_org(client_for):
    router = _module("backend.modules.features.router").router
    async with client_for(router, org="another-org", org_role="owner") as c:
        assert (await c.get("/api/features")).status_code == 200


async def test_the_install_theme_is_closed_to_another_orgs_owner(client_for):
    router = _module("backend.modules.themes.router").router
    async with client_for(router, org="another-org", org_role="owner") as c:
        assert (await c.post("/api/themes/active/n8n-light")).status_code == 403
    async with client_for(router, org="default", org_role="owner") as c:
        assert (await c.post("/api/themes/active/n8n-light")).status_code == 200


# ── Consumption allowances ───────────────────────────────────────────────────


_ALLOWANCE = {"allowance_executions": 1, "period_start": 0, "period_days": 1}


async def test_another_org_cannot_set_or_remove_an_instance_allowance_it_does_not_own(test_db, client_for):
    from backend.modules.insights import consumption

    await consumption.put_allowance("instance", "instance-a", 1000, 0, 30, None, None, "test")
    router = _module("backend.modules.insights.router").router
    async with client_for(router, org="another-org", org_role="owner") as c:
        put = await c.put("/api/insights/consumption/allowances/instance/instance-a", json=_ALLOWANCE)
        gone = await c.delete("/api/insights/consumption/allowances/instance/instance-a")
        listed = (await c.get("/api/insights/consumption/allowances")).json()["allowances"]
    assert put.status_code == 404 and gone.status_code == 404
    assert listed == []
    assert (await consumption.get_allowance("instance", "instance-a"))["allowance_executions"] == 1000


async def test_the_fleet_allowance_belongs_to_the_install_org(test_db, client_for):
    from backend.modules.insights import consumption

    await consumption.put_allowance("fleet", "all", 5000, 0, 30, None, None, "test")
    router = _module("backend.modules.insights.router").router
    async with client_for(router, org="another-org", org_role="owner") as c:
        put = await c.put("/api/insights/consumption/allowances/fleet/all", json=_ALLOWANCE)
        summary = (await c.get("/api/insights/consumption/summary")).json()
    assert put.status_code == 403
    assert summary["allowance"] is None
    async with client_for(router, org="default", org_role="owner") as c:
        assert (await c.get("/api/insights/consumption/summary")).json()["allowance"]["allowance_executions"] == 5000
