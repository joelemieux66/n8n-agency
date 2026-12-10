"""Authorization at the installed fleet routers, using already authenticated principals."""

from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from backend import config
from backend.modules.backups import router as backups
from backend.modules.backups import service
from backend.modules.docker_mgr import client as docker
from backend.modules.docker_mgr import router as containers
from backend.modules.k8s_mgr import router as kubernetes
from backend.modules.vault import router as vault


@pytest.fixture
def fleet_client(monkeypatch):
    monkeypatch.setattr(config.settings, "agd_auth_mode", "cloud")

    def build(org="default", org_role="member", workspace_roles=None):
        app = FastAPI()

        @app.middleware("http")
        async def authenticated_session(request, call_next):
            request.scope["agd_session"] = {
                "org_id": org,
                "membership": {"org_role": org_role, "workspace_roles": workspace_roles or {}},
                "user": {"id": "user"}, "emails": [], "session": {"id": "session", "auth_method": "password"},
            }
            return await call_next(request)

        for router in (containers, kubernetes, vault, backups):
            app.include_router(router)
        return AsyncClient(transport=ASGITransport(app=app), base_url="https://test")

    return build


@pytest.mark.parametrize("org,role,workspace_roles", [
    ("default", "member", {"*": "viewer"}),
    ("default", "member", {"client-a": "admin"}),
    ("foreign", "owner", {}),
])
async def test_fleet_resources_require_installation_admin(fleet_client, org, role, workspace_roles):
    async with fleet_client(org, role, workspace_roles) as client:
        requests = [
            ("GET", "/api/containers/sample/inspect"),
            ("GET", "/api/containers/sample/logs"),
            ("DELETE", "/api/containers/sample"),
            ("POST", "/api/containers/sample/restart"),
            ("POST", "/api/containers/deploy"),
            ("GET", "/api/k8s/clusters"),
            ("GET", "/api/vault/credentials"),
            ("POST", "/api/vault/services"),
            ("DELETE", "/api/vault/services/sample"),
            ("POST", "/api/vault/bootstrap"),
            ("POST", "/api/vault/refs"),
            ("GET", "/api/backups/settings"),
            ("PUT", "/api/backups/settings"),
            ("POST", "/api/backups/test-remote"),
            ("POST", "/api/backups/run"),
        ]
        for method, path in requests:
            response = await client.request(method, path)
            assert response.status_code == 403, (method, path, response.text)


async def test_installation_admin_inspect_returns_only_public_fields(fleet_client, monkeypatch):
    monkeypatch.setattr(docker, "inspect_container", AsyncMock(return_value={
        "Id": "abc", "Name": "/postgres", "Created": "today", "Image": "digest", "RestartCount": 0,
        "Config": {"Env": ["SAMPLE=synthetic"], "Cmd": ["synthetic"], "Labels": {"secret": "synthetic"}},
        "Args": ["synthetic"], "State": {"Status": "running", "Health": {"Log": ["synthetic"]}},
    }))
    async with fleet_client(org_role="admin") as client:
        response = await client.get("/api/containers/abc/inspect")
    assert response.status_code == 200
    assert response.json() == {"Id": "abc", "Name": "/postgres", "Created": "today", "Image": "digest",
                               "RestartCount": 0, "State": {"Status": "running"}}


async def test_workspace_operator_can_only_manage_own_snapshots(fleet_client, monkeypatch, tmp_data_dir):
    config.set_workspace_cache([
        {"id": "client-a", "org_id": "default", "name": "Client A"},
        {"id": "client-b", "org_id": "default", "name": "Client B"},
        {"id": "client-c", "org_id": "another-org", "name": "Client C"},
    ])
    config.save_config({"instances": [
        {"id": f"instance-{k}", "workspace_id": f"client-{k}", "name": k} for k in "abc"
    ]})
    monkeypatch.setattr(service, "BACKUPS_DIR", tmp_data_dir / "backups")
    for key in ("a", "b", "c", "orphan"):
        service._write_snapshot(f"instance-{key}", key, "20260101T000000Z", [], False)

    async with fleet_client(workspace_roles={"client-a": "operator"}) as client:
        listing = await client.get("/api/backups")
        assert listing.status_code == 200
        assert [i["instance_id"] for i in listing.json()["instances"]] == ["instance-a"]
        for scope in ("all", "client-a"):
            for key in ("b", "c", "orphan"):
                path = f"/api/backups/instance-{key}/20260101T000000Z.json?workspace={scope}"
                assert (await client.get(path)).status_code == 404
                assert (await client.delete(path)).status_code == 404
        own = "/api/backups/instance-a/20260101T000000Z.json"
        assert (await client.get(own)).status_code == 200
        assert (await client.delete(own)).status_code == 200
