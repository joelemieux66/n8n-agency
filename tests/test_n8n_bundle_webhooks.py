"""Docker webhook split (spec 2026-09-07, phase 5): webhook-N processors behind a
Caddy proxy that owns the host port; main and the processors stay on the bundle network."""

from __future__ import annotations

import pytest

from backend import n8n_topology as nt
from backend.modules.docker_mgr import bundle as bundle_mod
from backend.modules.docker_mgr import client as docker
from backend.modules.docker_mgr import templates, topology_probe


@pytest.fixture(autouse=True)
def _no_disk(monkeypatch):
    monkeypatch.setattr(templates.template_state, "update_field", lambda *a, **k: None)
    monkeypatch.setattr(templates.template_state, "load", lambda *a, **k: {})


def build(**over):
    f = {"instance_name": "w-1", "port": 5690, "username": "admin", "password": "hunter2hunter2",
         "timezone": "UTC", "n8n_version": "2.36.5", "runners_auth_token": "tok",
         "db_password": "pgpass", "encryption_key": "enc"}
    f.update(over)
    return {s.name: s for s in templates._build_n8n(f)}


def env_of(spec):
    return dict(e.split("=", 1) for e in spec.config["Env"])


def test_webhook_processors_add_a_proxy_that_owns_the_port():
    by = build(workers=2, webhook_processors=2)
    assert "webhook-1" in by and "webhook-2" in by and "proxy" in by

    proxy = by["proxy"]
    assert proxy.role == "primary" and proxy.expose_port == 5690
    assert proxy.config["HostConfig"]["PortBindings"] == {"80/tcp": [{"HostIp": "127.0.0.1", "HostPort": "5690"}]}
    assert proxy.config["Image"] == "caddy:2-alpine" and proxy.config["Cmd"][:2] == ["caddy", "run"]
    assert proxy.depends_on == ["n8n", "webhook-1", "webhook-2"]
    assert proxy.init["binds"] == ["agd-n8n-w-1-caddy:/config"] and "/config/Caddyfile" in proxy.init["cmd"][0]
    assert proxy.healthcheck["test"][-1].endswith("http://localhost:80/healthz || exit 1")

    main = by["n8n"]
    assert main.role == "service" and main.expose_port is None
    assert "PortBindings" not in main.config["HostConfig"]
    assert env_of(main)["N8N_DISABLE_PRODUCTION_MAIN_PROCESS"] == "true"

    for i in (1, 2):
        wh = by[f"webhook-{i}"]
        assert wh.config["Cmd"] == ["webhook"] and wh.role == "service"
        e = env_of(wh)
        assert e["EXECUTIONS_MODE"] == "queue" and e["QUEUE_HEALTH_CHECK_ACTIVE"] == "true"
        assert "N8N_DISABLE_PRODUCTION_MAIN_PROCESS" not in e
        assert e["N8N_ENCRYPTION_KEY"] == env_of(main)["N8N_ENCRYPTION_KEY"]
        assert wh.depends_on == ["n8n", "redis"]
    # Webhook processors enqueue; Code nodes run on workers, so no runners sidecar for them.
    assert not any(n.startswith("runners-webhook") for n in by)

    specs = bundle_mod.normalise_build_result(list(by.values()), fallback_name="w-1")
    bundle_mod.validate_bundle(specs)
    order = [s.name for s in bundle_mod.topological_sort(specs)]
    assert order.index("proxy") > order.index("webhook-2") > order.index("n8n")
    assert sum(1 for s in specs if s.role == "primary") == 1


def test_caddyfile_routes_production_webhooks_only():
    text = templates.caddyfile(2)
    assert "@webhooks path /webhook/* /webhook-waiting/* /form/* /form-waiting/* /mcp/*" in text
    assert "reverse_proxy @webhooks webhook-1:5678 webhook-2:5678" in text
    assert "reverse_proxy n8n:5678" in text and text.count("flush_interval -1") == 2
    assert "/webhook-test" not in text and "'" not in text  # the seed wraps it in single quotes


def test_zero_processors_leaves_the_bundle_unchanged():
    by = build(workers=1)
    assert "proxy" not in by and not any(n.startswith("webhook") for n in by)
    assert by["n8n"].role == "primary" and by["n8n"].expose_port == 5690
    assert "N8N_DISABLE_PRODUCTION_MAIN_PROCESS" not in env_of(by["n8n"])
    # Standalone ignores the field: processors need queue mode.
    by = build(workers=0, webhook_processors=2)
    assert "proxy" not in by


def test_round_trip_and_template_field():
    by = build(workers=1, webhook_processors=1)
    members = [nt.Member(name=s.name, image=s.config.get("Image", ""), env=tuple(s.config.get("Env") or []),
                         cmd=tuple(s.config.get("Cmd") or [])) for s in by.values()]
    t = nt.from_members(members)
    assert t.webhook_processors == 1 and t.workers == 1 and t.mode == "queue"
    assert "1 webhook" in t.summary()
    field = next(f for f in templates.N8N.fields if f.id == "webhook_processors")
    assert field.group == "advanced" and field.default == 0


async def test_probe_matches_the_proxy_port(monkeypatch):
    def labelled(member, extra=None):
        return {"ageniusdesk.template": "n8n", "ageniusdesk.bundle": "b9", "ageniusdesk.bundle.member": member,
                **(extra or {})}

    listed = [
        {"id_full": "m", "name": "agd-w-1-n8n", "labels": labelled("n8n", {"ageniusdesk.instance": "w-1"})},
        {"id_full": "p", "name": "agd-w-1-proxy", "labels": labelled("proxy")},
        {"id_full": "h", "name": "agd-w-1-webhook-1", "labels": labelled("webhook-1")},
    ]

    def info(name, member, image, env=(), cmd=None, port=None):
        d = {"Name": f"/{name}", "Config": {"Image": image, "Env": list(env), "Cmd": cmd, "Labels": labelled(member)},
             "HostConfig": {"PortBindings": {}}}
        if port:
            d["HostConfig"]["PortBindings"] = {"80/tcp": [{"HostPort": str(port)}]}
        return d

    infos = {
        "m": info("agd-w-1-n8n", "n8n", "n8nio/n8n:2.36.5",
                  env=("EXECUTIONS_MODE=queue", "DB_TYPE=postgresdb", "DB_POSTGRESDB_HOST=postgres",
                       "QUEUE_BULL_REDIS_HOST=redis", "N8N_DISABLE_PRODUCTION_MAIN_PROCESS=true")),
        "p": info("agd-w-1-proxy", "proxy", "caddy:2-alpine", port=5690),
        "h": info("agd-w-1-webhook-1", "webhook-1", "n8nio/n8n:2.36.5", cmd=["webhook"]),
    }

    async def list_containers(all=True):
        return listed

    async def inspect(cid):
        return infos[cid]

    monkeypatch.setattr(docker, "list_containers", list_containers)
    monkeypatch.setattr(docker, "inspect_container", inspect)
    found = await topology_probe.derive_for_instance({"url": "http://localhost:5690"})
    assert found is not None
    topo, ref = found
    assert topo.webhook_processors == 1 and ref["bundle_id"] == "b9" and ref["container"] == "agd-w-1-n8n"
    assert await topology_probe.derive_for_instance({"url": "http://localhost:5678"}) is None
