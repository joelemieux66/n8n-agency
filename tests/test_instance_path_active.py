"""The literal `active` on an `instance_id` path: the guard resolves it, then holds the real id to the org."""

import pytest
from fastapi import Depends, FastAPI
from httpx import ASGITransport, AsyncClient

from backend import config, workspaces
from backend.workspaces import instance_path_guard


@pytest.fixture
def alerts_client(monkeypatch, test_db):
    """The alerts router behind the guard, with a signed-in member of org `default`."""
    monkeypatch.setattr(config.settings, "agd_auth_mode", "local")
    config.set_workspace_cache([
        {"id": "client-a", "org_id": "default", "name": "Client A"},
        {"id": "client-c", "org_id": "another-org", "name": "Client C"},
    ])
    config.save_config({"instances": [
        {"id": f"instance-{k}", "workspace_id": f"client-{k}", "name": k, "url": f"http://{k}.example", "api_key": "k"}
        for k in "ac"
    ]})

    def build(selected):
        from backend.modules.alerts.router import router

        app = FastAPI(dependencies=[Depends(instance_path_guard)])
        membership = {"org_role": "owner", "workspace_roles": {}}

        @app.middleware("http")
        async def signed_in(request, call_next):
            request.scope["agd_session"] = {
                "org_id": "default", "membership": membership,
                "user": {"id": "user"}, "emails": [], "session": {"id": "session", "auth_method": "password"},
            }
            workspaces.set_org("default", membership)
            with config.use_instance(config.get_instance_by_id(selected) if selected else {}):
                return await call_next(request)

        app.include_router(router)
        return AsyncClient(transport=ASGITransport(app=app), base_url="https://test")

    yield build
    config.set_workspace_cache(None)


async def test_active_resolves_to_the_selected_instance(alerts_client):
    async with alerts_client("instance-a") as client:
        settings = await client.get("/api/alerts/workflows/active/wf1/settings")
        opened = await client.get("/api/alerts/workflows/active/wf1/open")
    assert settings.status_code == 200, settings.text
    assert opened.status_code == 200, opened.text


async def test_active_that_resolves_to_another_org_is_not_found(alerts_client):
    async with alerts_client("instance-c") as client:
        response = await client.get("/api/alerts/workflows/active/wf1/settings")
    assert response.status_code == 404


async def test_active_with_nothing_selected_is_not_found(alerts_client):
    async with alerts_client(None) as client:
        response = await client.get("/api/alerts/workflows/active/wf1/settings")
    assert response.status_code == 404


async def test_a_real_id_stays_held_to_the_org(alerts_client):
    async with alerts_client("instance-a") as client:
        mine = await client.get("/api/alerts/workflows/instance-a/wf1/settings")
        foreign = await client.get("/api/alerts/workflows/instance-c/wf1/settings")
        unknown = await client.get("/api/alerts/workflows/nope/wf1/settings")
    assert mine.status_code == 200, mine.text
    assert foreign.status_code == 404
    assert unknown.status_code == 404
