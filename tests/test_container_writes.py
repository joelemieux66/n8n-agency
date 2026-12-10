"""Container writes: the AGD_CONTAINERS_SCOPE limit, audit lines, and community templates built on parsed JSON
(issue #17)."""

from __future__ import annotations

import importlib
import importlib.util
import logging
import pathlib

import httpx
import pytest
import respx

from backend.config import settings
from backend.modules.docker_mgr import client as docker
from backend.modules.docker_mgr import deployer, templates

# The package attribute `router` is the APIRouter, so the module is imported by name.
containers_router = importlib.import_module("backend.modules.docker_mgr.router")

# The runtime package is put on sys.path of an agent subprocess, so it is loaded by file here.
_HANDLE_PATH = (pathlib.Path(__file__).resolve().parent.parent
                / "backend" / "modules" / "agents" / "runtime" / "agd_runtime" / "containers.py")
_spec = importlib.util.spec_from_file_location("agd_runtime_containers_under_test", _HANDLE_PATH)
handle_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(handle_mod)

MANAGED = {"Id": "m1", "Name": "/n8n-w-1", "Config": {"Labels": {"ageniusdesk.managed": "true",
                                                                 "ageniusdesk.template": "n8n"}}}
FOREIGN = {"Id": "f1", "Name": "/agdenterprise-postgres-1",
           "Config": {"Labels": {"com.docker.compose.project": "agdenterprise"}}}


@pytest.fixture
def fake_docker(monkeypatch):
    """Two containers: one this app deployed, one it did not. Records the writes that reach Docker."""
    calls: list[tuple] = []
    known = {"m1": MANAGED, "f1": FOREIGN}

    async def inspect_container(container_id):
        if container_id not in known:
            raise RuntimeError("Inspect failed: no such container")
        return known[container_id]

    async def destroy_container(container_id, remove_volumes=False):
        calls.append(("destroy", container_id, remove_volumes))
        return ["vol-a"] if remove_volumes else []

    async def container_action(container_id, action):
        calls.append(("action", container_id, action))

    async def get_recreate_config(container_id):
        return {"Image": "x"}, "n8n-w-1"

    async def ping():
        return True

    async def no_urls(container_id):
        return []

    async def recreate(deploy_id, config, name):
        calls.append(("recreate", name))

    monkeypatch.setattr(docker, "inspect_container", inspect_container)
    monkeypatch.setattr(docker, "destroy_container", destroy_container)
    monkeypatch.setattr(docker, "container_action", container_action)
    monkeypatch.setattr(docker, "get_recreate_config", get_recreate_config)
    monkeypatch.setattr(docker, "ping", ping)
    monkeypatch.setattr(containers_router, "_container_candidate_urls", no_urls)
    monkeypatch.setattr(deployer, "recreate", recreate)
    return calls


@pytest.fixture
def audit_lines(caplog):
    caplog.set_level(logging.WARNING, logger="agd.audit")
    return lambda: [r.getMessage() for r in caplog.records if r.name == "agd.audit"]


@pytest.mark.parametrize("method,path", [
    ("DELETE", "/api/containers/f1"),
    ("DELETE", "/api/containers/f1?remove_volumes=true"),
    ("POST", "/api/containers/f1/stop"),
    ("POST", "/api/containers/f1/restart"),
    ("POST", "/api/containers/f1/recreate"),
])
async def test_default_scope_refuses_a_container_this_app_did_not_deploy(install_admin_client, fake_docker,
                                                                        audit_lines, method, path):
    assert settings.agd_containers_scope == "managed"
    resp = await install_admin_client.request(method, path)
    assert resp.status_code == 403, resp.text
    assert "ageniusdesk" in resp.json()["detail"]
    assert fake_docker == []
    assert any(line.startswith("docker.container.refused") and "outcome=denied" in line for line in audit_lines())


async def test_scope_all_acts_on_any_container_and_audits_it(install_admin_client, fake_docker, audit_lines,
                                                              monkeypatch):
    monkeypatch.setattr(settings, "agd_containers_scope", "all")
    resp = await install_admin_client.post("/api/containers/f1/stop")
    assert resp.status_code == 200, resp.text
    assert fake_docker == [("action", "f1", "stop")]
    assert any(line.startswith("docker.container.action") for line in audit_lines())


@pytest.mark.parametrize("value,scope", [("all", "all"), (" ALL ", "all"), ("managed", "managed"),
                                         ("", "managed"), ("nonsense", "managed")])
async def test_status_reports_the_write_scope(install_admin_client, fake_docker, monkeypatch, value, scope):
    monkeypatch.setattr(settings, "agd_containers_scope", value)
    resp = await install_admin_client.get("/api/containers/status")
    assert resp.status_code == 200 and resp.json()["write_scope"] == scope


async def test_an_unknown_container_is_a_404(install_admin_client, fake_docker):
    assert (await install_admin_client.delete("/api/containers/nope")).status_code == 404
    assert (await install_admin_client.post("/api/containers/nope/stop")).status_code == 404
    assert fake_docker == []


async def test_reads_still_work_on_any_container(install_admin_client, fake_docker):
    resp = await install_admin_client.get("/api/containers/f1/inspect")
    assert resp.status_code == 200 and resp.json()["Name"] == "/agdenterprise-postgres-1"
    assert "Config" not in resp.json()


async def test_destroy_of_a_managed_container_is_audited(install_admin_client, fake_docker, audit_lines):
    resp = await install_admin_client.delete("/api/containers/m1?remove_volumes=true")
    assert resp.status_code == 200 and resp.json()["volumes_removed"] == ["vol-a"]
    assert fake_docker == [("destroy", "m1", True)]
    line = next(line for line in audit_lines() if line.startswith("docker.container.destroyed"))
    assert "outcome=ok" in line and '"name": "n8n-w-1"' in line and '"remove_volumes": true' in line


async def test_action_on_a_managed_container_is_audited(install_admin_client, fake_docker, audit_lines):
    resp = await install_admin_client.post("/api/containers/m1/restart")
    assert resp.status_code == 200
    assert fake_docker == [("action", "m1", "restart")]
    line = next(line for line in audit_lines() if line.startswith("docker.container.action"))
    assert '"action": "restart"' in line and "outcome=ok" in line


async def test_a_failed_action_is_audited_as_an_error(install_admin_client, fake_docker, audit_lines, monkeypatch):
    async def boom(container_id, action):
        raise RuntimeError("Action 'stop' failed: daemon said no")

    monkeypatch.setattr(docker, "container_action", boom)
    assert (await install_admin_client.post("/api/containers/m1/stop")).status_code == 500
    assert any(line.startswith("docker.container.action") and "outcome=error" in line for line in audit_lines())


async def test_recreate_of_a_managed_container_is_audited(install_admin_client, fake_docker, audit_lines):
    resp = await install_admin_client.post("/api/containers/m1/recreate")
    assert resp.status_code == 200 and resp.json()["container_name"] == "n8n-w-1"
    assert any(line.startswith("docker.container.recreate") for line in audit_lines())


async def test_deploy_is_audited_with_field_names_only(install_admin_client, fake_docker, audit_lines, monkeypatch):
    async def deploy(deploy_id, template_id, fields, public_host="localhost"):
        return None

    monkeypatch.setattr(deployer, "deploy", deploy)
    resp = await install_admin_client.post("/api/containers/deploy", json={
        "template_id": "redis", "fields": {"instance_name": "r-1", "port": 6379, "password": "hunter2hunter2"}})
    assert resp.status_code == 200
    line = next(line for line in audit_lines() if line.startswith("docker.deploy.started"))
    assert '"template": "redis"' in line and '"instance": "r-1"' in line and "password" in line
    assert "hunter2hunter2" not in line


async def test_bundle_destroy_and_recreate_are_audited(install_admin_client, fake_docker, audit_lines, monkeypatch):
    async def members(bundle_id):
        return [{"id_full": "m1", "name": "n8n-w-1"}] if bundle_id == "n8n:w-1" else []

    async def recreate_bundle(deploy_id, bundle_id, public_host="localhost"):
        return None

    class _NoNetwork:
        async def _query_json(self, *a, **k):
            return {}

    monkeypatch.setattr(containers_router, "_bundle_members", members)
    monkeypatch.setattr(deployer, "recreate_bundle", recreate_bundle)
    monkeypatch.setattr(docker, "_get_client", lambda: _NoNetwork())

    assert (await install_admin_client.post("/api/containers/bundle/n8n:w-1/recreate")).status_code == 200
    resp = await install_admin_client.delete("/api/containers/bundle/n8n:w-1")
    assert resp.status_code == 200 and resp.json()["removed"] == ["n8n-w-1"]
    lines = audit_lines()
    assert any(line.startswith("docker.bundle.recreate") for line in lines)
    assert any(line.startswith("docker.bundle.destroyed") and '"bundle": "n8n:w-1"' in line for line in lines)


# ── community templates ───────────────────────────────────────────────────────

KUMA = {
    "id": "kuma", "name": "Kuma", "volume_prefix": "agd-kuma",
    "fields": [{"id": "instance_name", "type": "text", "default": "k-1"},
               {"id": "port", "type": "number", "default": "3001"},
               {"id": "title", "type": "text", "default": ""}],
    "container_config": {"Image": "louislam/uptime-kuma:1", "Env": ["TITLE={title}"],
                         "HostConfig": {"PortBindings": {"3001/tcp": [{"HostPort": "{port}"}]},
                                        "Binds": ["{volume_name}:/app/data"]}},
    "volumes": ["{volume_name}"],
}
INJECT = 'x"], "HostConfig": {"Privileged": true, "Binds": ["/:/host"]}, "Cmd": ["'


@pytest.fixture(autouse=True)
def _no_disk(monkeypatch):
    monkeypatch.setattr(templates.template_state, "update_field", lambda *a, **k: None)
    monkeypatch.setattr(templates.template_state, "load", lambda *a, **k: {})


def test_a_field_value_cannot_change_the_structure_of_a_community_template():
    config, _ = templates._build_community(KUMA)({"instance_name": "k-1", "port": "3001", "title": INJECT})
    assert config["Env"] == [f"TITLE={INJECT}"]
    assert "Privileged" not in config["HostConfig"] and "Cmd" not in config
    assert config["HostConfig"]["Binds"] == ["agd-kuma-k-1:/app/data"]


@pytest.mark.parametrize("port", ['3001"}], "x": [{"y": "', "abc", "30 01", "3001.5"])
def test_a_number_field_must_be_a_whole_number(port):
    with pytest.raises(ValueError, match="whole number"):
        templates._build_community(KUMA)({"instance_name": "k-1", "port": port})


@pytest.mark.parametrize("port", ["0", "65536", "-1"])
def test_a_published_port_must_be_in_range(port):
    with pytest.raises(ValueError):
        templates._build_community(KUMA)({"instance_name": "k-1", "port": port})


def test_a_text_field_wired_to_a_port_is_still_checked():
    tmpl = {**KUMA, "fields": [{"id": "instance_name", "type": "text"}, {"id": "port", "type": "text"}]}
    with pytest.raises(ValueError, match="1 to 65535"):
        templates._build_community(tmpl)({"instance_name": "k-1", "port": "http"})


def test_a_community_bundle_is_built_on_parsed_json_too():
    tmpl = {"id": "duo", "name": "Duo",
            "fields": [{"id": "instance_name", "type": "text"}, {"id": "port", "type": "number"},
                       {"id": "motd", "type": "text"}],
            "containers": [{"name": "app", "role": "primary", "expose_port": "{port}",
                            "config": {"Image": "app:1", "Env": ["MOTD={motd}"],
                                       "HostConfig": {"PortBindings": {"8080/tcp": [{"HostPort": "{port}"}]}}}}]}
    specs = templates._build_community(tmpl)({"instance_name": "d-1", "port": 8080, "motd": INJECT})
    assert specs[0].config["Env"] == [f"MOTD={INJECT}"] and "Privileged" not in specs[0].config["HostConfig"]
    with pytest.raises(ValueError):
        templates._build_community(tmpl)({"instance_name": "d-1", "port": "80; rm", "motd": ""})


def test_the_shipped_example_template_still_builds():
    import json

    path = pathlib.Path(__file__).resolve().parent.parent / "docs" / "community-templates" / "example-uptime-kuma.json"
    template_def = json.loads(path.read_text())
    fields = {fd["id"]: fd.get("default", "") for fd in template_def.get("fields", [])}
    fields.setdefault("instance_name", "kuma-1")
    result = templates._build_community(template_def)(fields)
    assert result


# ── agents ContainerHandle ────────────────────────────────────────────────────


@respx.mock
async def test_container_handle_destroy_calls_the_delete_route():
    route = respx.delete("http://localhost:3000/api/containers/m1").mock(
        return_value=httpx.Response(200, json={"ok": True}))
    handle = handle_mod.ContainerHandle({"container_id": "m1", "allow": ["destroy"]})
    assert await handle.destroy() == {"ok": True}
    assert route.called


@respx.mock
async def test_container_handle_logs_reads_the_event_stream():
    body = 'data: "line one"\n\ndata: "line \\"two\\""\n\ndata: "__END__"\n\n'
    respx.get("http://localhost:3000/api/containers/m1/logs").mock(
        return_value=httpx.Response(200, text=body, headers={"content-type": "text/event-stream"}))
    handle = handle_mod.ContainerHandle({"container_id": "m1", "allow": ["logs"]})
    assert await handle.logs(tail=2) == 'line one\nline "two"'


async def test_container_handle_refuses_a_verb_outside_the_allow_list():
    handle = handle_mod.ContainerHandle({"container_id": "m1", "allow": ["logs"]})
    with pytest.raises(handle_mod.BindingDenied):
        await handle.destroy()
