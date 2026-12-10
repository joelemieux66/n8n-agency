"""Instance record fields (runtime, topology, deploy_ref), the topology route,
and the Docker bundle probe behind it."""

from __future__ import annotations

import pytest

from backend import n8n_topology as nt
from backend.modules.docker_mgr import client as docker
from backend.modules.docker_mgr import topology_probe

QUEUE = nt.to_dict(nt.Topology(mode="queue", workers=2, redis=nt.RedisRef(kind="private"), version="2.25.6"))


def _add(inst_id="inst_t1", **over):
    from backend.config import add_instance

    rec = {"id": inst_id, "name": "n8n-1", "url": "http://localhost:5678", "api_key": "k", "color": ""}
    rec.update(over)
    add_instance(rec)
    return rec


@pytest.mark.asyncio
async def test_list_carries_runtime_and_summary(client, tmp_data_dir):
    _add("a")
    _add("b", runtime="docker", topology=QUEUE, deploy_ref={"bundle_id": "x"})
    rows = {r["id"]: r for r in (await client.get("/api/n8n/instances")).json()["instances"]}
    assert rows["a"]["runtime"] == "external" and rows["a"]["topology"] is None and rows["a"]["topology_summary"] == ""
    assert rows["b"]["runtime"] == "docker"
    assert rows["b"]["topology_summary"] == "queue · 2 workers · runners · postgres (private) · redis (private)"
    assert rows["b"]["deploy_ref"] == {"bundle_id": "x"}


@pytest.mark.asyncio
async def test_topology_route_returns_stored(client, tmp_data_dir):
    _add("s", runtime="kubernetes", topology=QUEUE)
    body = (await client.get("/api/n8n/instances/s/topology")).json()
    assert body["source"] == "stored" and body["runtime"] == "kubernetes"
    assert nt.from_dict(body["topology"]) == nt.from_dict(QUEUE)


@pytest.mark.asyncio
async def test_topology_route_derives_from_bundle_and_persists(client, tmp_data_dir, monkeypatch):
    _add("d")
    calls = []

    async def fake_probe(inst, extra_hosts=None):
        calls.append(inst["id"])
        return nt.Topology(version="2.25.6"), {"bundle_id": "b1", "template": "n8n", "instance": "n8n-1"}

    monkeypatch.setattr(topology_probe, "derive_for_instance", fake_probe)
    first = (await client.get("/api/n8n/instances/d/topology")).json()
    assert first["source"] == "derived" and first["runtime"] == "docker"
    assert first["deploy_ref"]["bundle_id"] == "b1" and first["topology"]["version"] == "2.25.6"
    second = (await client.get("/api/n8n/instances/d/topology")).json()
    assert second["source"] == "stored" and calls == ["d"]
    # refresh re-probes a docker instance
    await client.get("/api/n8n/instances/d/topology?refresh=true")
    assert calls == ["d", "d"]
    from backend.config import get_instances

    rec = next(i for i in get_instances() if i["id"] == "d")
    assert rec["runtime"] == "docker" and rec["topology"]["version"] == "2.25.6"


@pytest.mark.asyncio
async def test_topology_route_404s_without_bundle(client, tmp_data_dir, monkeypatch):
    _add("n")

    async def nothing(inst, extra_hosts=None):
        return None

    monkeypatch.setattr(topology_probe, "derive_for_instance", nothing)
    assert (await client.get("/api/n8n/instances/n/topology")).status_code == 404
    assert (await client.get("/api/n8n/instances/missing/topology")).status_code == 404


@pytest.mark.asyncio
async def test_create_and_edit_validate_topology(install_admin_client, tmp_data_dir, monkeypatch):
    client = install_admin_client  # naming a cluster release is installation administration
    from backend.modules.n8n_proxy import client as n8n

    async def ok(url, key):
        return {"connected": True}

    monkeypatch.setattr(n8n, "test_connection_with", ok)
    base = {"name": "x", "url": "http://n8n.example", "api_key": "k"}
    bad = await client.post("/api/n8n/instances", json={**base, "topology": {"mode": "queue"}})
    assert bad.status_code == 400 and "Redis" in str(bad.json()["detail"]["problems"])
    bad_rt = await client.post("/api/n8n/instances", json={**base, "runtime": "vmware"})
    assert bad_rt.status_code == 400
    good = await client.post("/api/n8n/instances", json={**base, "runtime": "kubernetes", "topology": QUEUE,
                                                          "deploy_ref": {"cluster_id": "c", "release": "n8n"}})
    inst_id = good.json()["instance"]["id"]
    rows = {r["id"]: r for r in (await client.get("/api/n8n/instances")).json()["instances"]}
    assert rows[inst_id]["runtime"] == "kubernetes" and rows[inst_id]["deploy_ref"]["release"] == "n8n"
    # PUT without topology keys keeps the stored values.
    put = await client.put(f"/api/n8n/instances/{inst_id}", json={**base, "name": "renamed"})
    assert put.status_code == 200
    rows = {r["id"]: r for r in (await client.get("/api/n8n/instances")).json()["instances"]}
    assert rows[inst_id]["name"] == "renamed" and rows[inst_id]["runtime"] == "kubernetes"
    assert rows[inst_id]["topology_summary"].startswith("queue")


# ── probe ────────────────────────────────────────────────────────────────────


def _inspect(name, member, image="n8nio/n8n:2.25.6", env=(), cmd=None, host_port=None, service=""):
    labels = {"ageniusdesk.bundle.member": member, "ageniusdesk.template": "n8n", "ageniusdesk.bundle": "b1"}
    if service:
        labels["com.docker.compose.service"] = service
    info = {"Name": f"/{name}", "Config": {"Image": image, "Env": list(env), "Cmd": cmd, "Labels": labels},
            "HostConfig": {"PortBindings": {}}}
    if host_port:
        info["HostConfig"]["PortBindings"] = {"5678/tcp": [{"HostPort": str(host_port)}]}
    return info


@pytest.mark.asyncio
async def test_probe_matches_main_by_host_port_and_reads_members(monkeypatch):
    listed = [
        {"id_full": "m", "name": "agd-n8n-n8n-1-n8n", "labels": {
            "ageniusdesk.template": "n8n", "ageniusdesk.bundle": "b1", "ageniusdesk.bundle.member": "n8n",
            "ageniusdesk.instance": "n8n-1"}},
        {"id_full": "w1", "name": "agd-n8n-n8n-1-worker-1", "labels": {
            "ageniusdesk.template": "n8n", "ageniusdesk.bundle": "b1", "ageniusdesk.bundle.member": "worker-1"}},
        {"id_full": "pg", "name": "agd-n8n-n8n-1-postgres", "labels": {
            "ageniusdesk.template": "n8n", "ageniusdesk.bundle": "b1", "ageniusdesk.bundle.member": "postgres"}},
        {"id_full": "other", "name": "unrelated", "labels": {}},
    ]
    infos = {
        "m": _inspect("agd-n8n-n8n-1-n8n", "n8n", host_port=5678, env=(
            "EXECUTIONS_MODE=queue", "DB_TYPE=postgresdb", "DB_POSTGRESDB_HOST=postgres", "QUEUE_BULL_REDIS_HOST=redis",
            "N8N_RUNNERS_ENABLED=true")),
        "w1": _inspect("agd-n8n-n8n-1-worker-1", "worker-1", cmd=["worker", "--concurrency=5"]),
        "pg": _inspect("agd-n8n-n8n-1-postgres", "postgres", image="postgres:16"),
    }

    async def list_containers(all=True):
        return listed

    async def inspect(cid):
        return infos[cid]

    monkeypatch.setattr(docker, "list_containers", list_containers)
    monkeypatch.setattr(docker, "inspect_container", inspect)

    found = await topology_probe.derive_for_instance({"url": "http://localhost:5678"})
    assert found is not None
    topo, ref = found
    assert topo.mode == "queue" and topo.workers == 1 and topo.worker_concurrency == 5 and topo.runners
    assert topo.database.kind == "private" and topo.version == "2.25.6"
    assert ref == {"bundle_id": "b1", "template": "n8n", "instance": "n8n-1", "container": "agd-n8n-n8n-1-n8n"}

    # Wrong port: no match. Host alias: matched by port. Compose hostname: matched by service URL.
    assert await topology_probe.derive_for_instance({"url": "http://localhost:5999"}) is None
    assert await topology_probe.derive_for_instance({"url": "http://devbox:5678"}, {"devbox"}) is not None
    infos["m"] = _inspect("agd-n8n-n8n-1-n8n", "n8n", host_port=5678, service="n8n-prod")
    assert await topology_probe.derive_for_instance({"url": "http://n8n-prod:5678"}) is not None


@pytest.mark.asyncio
async def test_probe_returns_none_when_docker_is_down(monkeypatch):
    async def boom(all=True):
        raise RuntimeError("no docker")

    monkeypatch.setattr(docker, "list_containers", boom)
    assert await topology_probe.derive_for_instance({"url": "http://localhost:5678"}) is None
