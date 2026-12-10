"""Adopting an n8n compose project the dashboard did not deploy (docker_mgr/topology_probe.py)."""

from __future__ import annotations

from backend.modules.docker_mgr import client as docker
from backend.modules.docker_mgr import topology_probe


def _inspect(name, image, service, env=(), cmd=None, host_port=None, project="n8n-compose"):
    labels = {"com.docker.compose.project": project, "com.docker.compose.service": service}
    info = {"Name": f"/{name}", "Config": {"Image": image, "Env": list(env), "Cmd": cmd, "Labels": labels},
            "HostConfig": {"PortBindings": {}}}
    if host_port:
        info["HostConfig"]["PortBindings"] = {"5678/tcp": [{"HostPort": str(host_port)}]}
    return info


MAIN_ENV = ("EXECUTIONS_MODE=queue", "DB_TYPE=postgresdb", "DB_POSTGRESDB_HOST=postgres", "DB_POSTGRESDB_USER=n8n",
            "QUEUE_BULL_REDIS_HOST=redis", "N8N_RUNNERS_ENABLED=true", "EXECUTIONS_DATA_MAX_AGE=72")


def _fleet():
    listed = [
        {"id_full": "m", "name": "n8n-compose-n8n-1", "image": "docker.n8n.io/n8nio/n8n:2.36.5",
         "labels": {"com.docker.compose.project": "n8n-compose", "com.docker.compose.service": "n8n"}},
        {"id_full": "w1", "name": "n8n-compose-n8n-worker-1", "image": "docker.n8n.io/n8nio/n8n:2.36.5",
         "labels": {"com.docker.compose.project": "n8n-compose", "com.docker.compose.service": "n8n-worker"}},
        {"id_full": "w2", "name": "n8n-compose-n8n-worker-2", "image": "docker.n8n.io/n8nio/n8n:2.36.5",
         "labels": {"com.docker.compose.project": "n8n-compose", "com.docker.compose.service": "n8n-worker"}},
        {"id_full": "r", "name": "n8n-compose-runners-1", "image": "docker.n8n.io/n8nio/runners:2.36.5",
         "labels": {"com.docker.compose.project": "n8n-compose", "com.docker.compose.service": "runners"}},
        {"id_full": "pg", "name": "n8n-compose-postgres-1", "image": "postgres:18",
         "labels": {"com.docker.compose.project": "n8n-compose", "com.docker.compose.service": "postgres"}},
        {"id_full": "rd", "name": "n8n-compose-redis-1", "image": "redis:7-alpine",
         "labels": {"com.docker.compose.project": "n8n-compose", "com.docker.compose.service": "redis"}},
        {"id_full": "x", "name": "grafana", "image": "grafana/grafana",
         "labels": {"com.docker.compose.project": "obs"}},
        {"id_full": "b", "name": "agd-bundle", "image": "n8nio/n8n:2.0.0",
         "labels": {"ageniusdesk.bundle": "b1", "ageniusdesk.template": "n8n", "ageniusdesk.bundle.member": "n8n"}},
    ]
    infos = {
        "m": _inspect("n8n-compose-n8n-1", "docker.n8n.io/n8nio/n8n:2.36.5", "n8n", env=MAIN_ENV, host_port=5678),
        "w1": _inspect("n8n-compose-n8n-worker-1", "docker.n8n.io/n8nio/n8n:2.36.5", "n8n-worker",
                       cmd=["worker", "--concurrency=8"]),
        "w2": _inspect("n8n-compose-n8n-worker-2", "docker.n8n.io/n8nio/n8n:2.36.5", "n8n-worker",
                       cmd=["worker", "--concurrency=8"]),
        "r": _inspect("n8n-compose-runners-1", "docker.n8n.io/n8nio/runners:2.36.5", "runners"),
        "pg": _inspect("n8n-compose-postgres-1", "postgres:18", "postgres"),
        "rd": _inspect("n8n-compose-redis-1", "redis:7-alpine", "redis"),
        "x": _inspect("grafana", "grafana/grafana", "grafana", project="obs"),
        "b": {"Name": "/agd-bundle", "Config": {"Image": "n8nio/n8n:2.0.0", "Env": [], "Labels": {
            "ageniusdesk.bundle": "b1", "ageniusdesk.template": "n8n", "ageniusdesk.bundle.member": "n8n"}},
              "HostConfig": {"PortBindings": {"5678/tcp": [{"HostPort": "5999"}]}}},
    }
    return listed, infos


async def test_compose_project_is_adopted_by_host_port(monkeypatch):
    listed, infos = _fleet()

    async def list_containers(all=True):
        return listed

    async def inspect(cid):
        return infos[cid]

    monkeypatch.setattr(docker, "list_containers", list_containers)
    monkeypatch.setattr(docker, "inspect_container", inspect)

    found = await topology_probe.derive_for_instance({"url": "http://localhost:5678"})
    assert found is not None
    topo, ref = found
    assert topo.mode == "queue" and topo.workers == 2 and topo.worker_concurrency == 8 and topo.runners
    assert topo.database.kind == "private" and topo.redis.kind == "private" and topo.version == "2.36.5"
    assert topo.executions.prune_max_age_hours == 72
    assert ref == {"compose_project": "n8n-compose", "service": "n8n", "container": "n8n-compose-n8n-1",
                   "adopted": True}

    # The dashboard's own bundle still wins its port; an unknown port matches nothing.
    topo_b, ref_b = await topology_probe.derive_for_instance({"url": "http://localhost:5999"})
    assert ref_b["bundle_id"] == "b1" and topo_b.version == "2.0.0"
    assert await topology_probe.derive_for_instance({"url": "http://localhost:5000"}) is None


def test_compose_members_naming():
    members = topology_probe.compose_members([
        _inspect("a", "n8nio/n8n", "n8n", cmd=["webhook"]),
        _inspect("b", "n8nio/n8n:1.2", "n8n"),
        _inspect("c", "ghcr.io/x/n8n@sha256:abc", "n8n", cmd=["worker"]),
        _inspect("d", "n8nio/runners", "runners"),
        _inspect("e", "bitnami/postgresql:16", "db"),
        _inspect("f", "valkey/valkey", "cache"),
        _inspect("g", "caddy:2", "proxy"),
    ])
    assert [m.name for m in members] == ["webhook-1", "n8n", "worker-1", "runners", "postgres", "redis", "proxy"]
