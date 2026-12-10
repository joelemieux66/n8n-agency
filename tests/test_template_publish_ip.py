"""Template port bindings carry a host address: loopback by default, the `bind` field otherwise (issue #15)."""

from __future__ import annotations

import pytest

from backend.modules.docker_mgr import bundle as bundle_mod
from backend.modules.docker_mgr import deployer, templates

N8N = {"instance_name": "w-1", "port": 5690, "username": "admin", "password": "hunter2hunter2",
       "timezone": "UTC", "n8n_version": "2.36.5", "runners_auth_token": "tok",
       "db_password": "pgpass", "encryption_key": "enc"}
SANDBOX = {"instance_name": "sandbox-1", "port": 8088, "api_key": "ADMINKEY",
           "runner_registration_token": "REGTOKEN", "runner_api_key": "RUNNERKEY"}
FIELDS = {
    "n8n": N8N,
    "n8n-sandbox": SANDBOX,
    "postgres": {"instance_name": "pg-1", "port": 5432, "db_name": "app", "username": "postgres", "password": "pw"},
    "mongodb": {"instance_name": "m-1", "port": 27017, "db_name": "app", "username": "root", "password": "pw"},
    "redis": {"instance_name": "r-1", "port": 6379, "password": ""},
    "qdrant": {"instance_name": "q-1", "port": 6333},
    "ollama": {"instance_name": "o-1", "port": 11434},
    "flowise": {"instance_name": "f-1", "port": 3001, "username": "admin", "password": "pw"},
    "minio": {"instance_name": "s-1", "port": 9000, "console_port": 9001, "root_user": "minio",
              "root_password": "pw-pw-pw-pw"},
}


@pytest.fixture(autouse=True)
def _no_disk(monkeypatch):
    monkeypatch.setattr(templates.template_state, "update_field", lambda *a, **k: None)
    monkeypatch.setattr(templates.template_state, "load", lambda *a, **k: {})


def _fields(template: templates.Template, **over) -> dict:
    """Every field at its default, then the known-good values for that template."""
    f = {fd.id: fd.default for fd in template.fields if fd.id != "bind"}
    f.update(FIELDS[template.id])
    f.update(over)
    return f


def _bindings(template: templates.Template, fields: dict) -> list[dict]:
    """Every port binding entry a build publishes."""
    result = template.build(fields)
    configs = [s.config for s in result] if isinstance(result, list) else [result[0]]
    out: list[dict] = []
    for config in configs:
        for entries in ((config.get("HostConfig") or {}).get("PortBindings") or {}).values():
            out.extend(entries)
    return out


def test_every_builtin_template_is_covered():
    assert {t.id for t in templates.TEMPLATES} == set(FIELDS)


@pytest.mark.parametrize("template", templates.TEMPLATES, ids=lambda t: t.id)
def test_default_publish_address_is_loopback(template):
    entries = _bindings(template, _fields(template))
    assert entries, "the template publishes no port"
    assert all(e.get("HostIp") == "127.0.0.1" for e in entries), entries
    assert all(str(e.get("HostPort", "")).isdigit() for e in entries), entries


@pytest.mark.parametrize("template", templates.TEMPLATES, ids=lambda t: t.id)
def test_bind_field_opens_every_interface(template):
    entries = _bindings(template, _fields(template, bind="0.0.0.0"))
    assert entries and all(e.get("HostIp") == "0.0.0.0" for e in entries), entries


@pytest.mark.parametrize("template", templates.TEMPLATES, ids=lambda t: t.id)
def test_every_template_offers_the_bind_field(template):
    bind = next((fd for fd in template.fields if fd.id == "bind"), None)
    assert bind is not None and bind.default == "127.0.0.1" and bind.options == ["127.0.0.1", "0.0.0.0"]
    assert bind.required is False


def test_n8n_proxy_member_publishes_on_the_chosen_address():
    by = {s.name: s for s in templates._build_n8n({**N8N, "workers": 2, "webhook_processors": 1})}
    assert by["proxy"].config["HostConfig"]["PortBindings"] == {"80/tcp": [{"HostIp": "127.0.0.1", "HostPort": "5690"}]}
    assert "PortBindings" not in by["n8n"].config["HostConfig"]


@pytest.mark.parametrize("raw,expected", [
    (None, "127.0.0.1"), ("", "127.0.0.1"), ("  ", "127.0.0.1"), ("0.0.0.0", "0.0.0.0"), (" 0.0.0.0 ", "0.0.0.0"),
    ("10.99.0.5", "10.99.0.5"), ("::1", "::1"), ("localhost", "127.0.0.1"), ("0.0.0.0/0", "127.0.0.1"),
    ("example.com", "127.0.0.1"), ('0.0.0.0", "x": "', "127.0.0.1"),
])
def test_publish_ip_falls_back_to_loopback(raw, expected):
    assert templates.publish_ip_of({"bind": raw}) == expected
    if raw is None:
        assert templates.publish_ip_of({}) == expected


def test_apply_publish_ip_fills_only_missing_addresses():
    config = {"HostConfig": {"PortBindings": {
        "80/tcp": [{"HostPort": "8080"}],
        "81/tcp": [{"HostIp": "", "HostPort": "8081"}],
        "82/tcp": [{"HostIp": "10.0.0.2", "HostPort": "8082"}],
    }}}
    templates.apply_publish_ip(config, "127.0.0.1")
    got = config["HostConfig"]["PortBindings"]
    assert got["80/tcp"] == [{"HostPort": "8080", "HostIp": "127.0.0.1"}]
    assert got["81/tcp"] == [{"HostIp": "127.0.0.1", "HostPort": "8081"}]
    assert got["82/tcp"] == [{"HostIp": "10.0.0.2", "HostPort": "8082"}]
    templates.apply_publish_ip({}, "127.0.0.1")
    templates.apply_publish_ip({"HostConfig": {}}, "127.0.0.1")


# ── community templates ───────────────────────────────────────────────────────

SINGLE = {
    "id": "kuma", "name": "Kuma", "volume_prefix": "agd-kuma",
    "fields": [{"id": "instance_name", "type": "text", "default": "k-1"},
               {"id": "port", "type": "number", "default": "3001"}],
    "container_config": {"Image": "louislam/uptime-kuma:1",
                         "HostConfig": {"PortBindings": {"3001/tcp": [{"HostPort": "{port}"}]},
                                        "Binds": ["{volume_name}:/app/data"]}},
    "volumes": ["{volume_name}"],
}
BUNDLE = {
    "id": "duo", "name": "Duo",
    "fields": [{"id": "instance_name", "type": "text", "default": "d-1"},
               {"id": "port", "type": "number", "default": "8080"}],
    "containers": [
        {"name": "db", "config": {"Image": "postgres:16", "HostConfig": {}}},
        {"name": "app", "role": "primary", "expose_port": "{port}", "depends_on": ["db"],
         "config": {"Image": "app:1", "HostConfig": {"PortBindings": {"8080/tcp": [{"HostPort": "{port}"}]}}}},
    ],
}


def test_community_template_publishes_on_loopback_by_default():
    config, volumes = templates._build_community(SINGLE)({"instance_name": "k-1", "port": "3001"})
    assert config["HostConfig"]["PortBindings"] == {"3001/tcp": [{"HostPort": "3001", "HostIp": "127.0.0.1"}]}
    assert volumes == ["agd-kuma-k-1"]
    config, _ = templates._build_community(SINGLE)({"instance_name": "k-1", "port": "3001", "bind": "0.0.0.0"})
    assert config["HostConfig"]["PortBindings"]["3001/tcp"][0]["HostIp"] == "0.0.0.0"


def test_community_bundle_publishes_on_loopback_by_default():
    specs = templates._build_community(BUNDLE)({"instance_name": "d-1", "port": "8080"})
    assert isinstance(specs[0], bundle_mod.ContainerSpec)
    app = next(s for s in specs if s.name == "app")
    assert app.config["HostConfig"]["PortBindings"] == {"8080/tcp": [{"HostPort": "8080", "HostIp": "127.0.0.1"}]}
    assert app.expose_port == 8080


def test_a_community_template_that_names_its_own_address_keeps_it():
    tmpl = {**SINGLE, "container_config": {"Image": "x", "HostConfig": {"PortBindings": {
        "3001/tcp": [{"HostIp": "0.0.0.0", "HostPort": "{port}"}]}}}}
    config, _ = templates._build_community(tmpl)({"instance_name": "k-1", "port": "3001"})
    assert config["HostConfig"]["PortBindings"]["3001/tcp"][0]["HostIp"] == "0.0.0.0"


# ── deployer ──────────────────────────────────────────────────────────────────


def test_loopback_note_only_when_the_url_names_another_host():
    assert deployer._loopback_note({}, "localhost") == ""
    assert deployer._loopback_note({"bind": "127.0.0.1"}, "127.0.0.1") == ""
    assert deployer._loopback_note({"bind": "0.0.0.0"}, "10.99.0.5") == ""
    note = deployer._loopback_note({}, "10.99.0.5")
    assert "127.0.0.1" in note and "10.99.0.5" in note and "0.0.0.0" in note


async def test_recreate_keeps_the_address_of_a_bundle_deployed_before_the_bind_field(monkeypatch):
    seen: dict = {}

    async def fake_deploy_bundle(deploy_id, template, field_values, public_host="localhost"):
        seen.update(field_values)

    monkeypatch.setattr(deployer, "deploy_bundle", fake_deploy_bundle)
    monkeypatch.setattr(bundle_mod, "load_bundle_snapshot", lambda t, i: {"_fields": dict(N8N)})
    deploy_id = deployer.new_deploy_id()
    deployer.register(deploy_id)
    await deployer.recreate_bundle(deploy_id, bundle_mod.mint_bundle_id("n8n", "w-1"))
    assert seen["bind"] == "0.0.0.0"

    seen.clear()
    monkeypatch.setattr(bundle_mod, "load_bundle_snapshot", lambda t, i: {"_fields": {**N8N, "bind": "127.0.0.1"}})
    deploy_id = deployer.new_deploy_id()
    deployer.register(deploy_id)
    await deployer.recreate_bundle(deploy_id, bundle_mod.mint_bundle_id("n8n", "w-1"))
    assert seen["bind"] == "127.0.0.1"


async def test_a_new_deploy_stores_its_publish_address(monkeypatch):
    seen: dict = {}

    async def fake_deploy_bundle(deploy_id, template, field_values, public_host="localhost"):
        seen.update(field_values)

    monkeypatch.setattr(deployer, "deploy_bundle", fake_deploy_bundle)
    deploy_id = deployer.new_deploy_id()
    deployer.register(deploy_id)
    await deployer.deploy(deploy_id, "n8n", dict(N8N))
    assert seen["bind"] == "127.0.0.1"
