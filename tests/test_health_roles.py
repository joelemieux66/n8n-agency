"""Per-role health rows (health/roles.py) for every runtime, and the instance health route."""

from __future__ import annotations

import contextlib

import pytest

from backend.config import add_instance
from backend.modules.docker_mgr import client as docker
from backend.modules.health import roles
from backend.modules.k8s_mgr import clusters, helm, kubeconfig


def _state(status="running", health="healthy", restarts=0):
    st = {"Status": status, "RestartCount": restarts}
    if health:
        st["Health"] = {"Status": health}
    return {"State": st}


def _fake_docker(monkeypatch, listed, infos):
    async def list_containers(all=True):
        return listed

    async def inspect(cid):
        return infos[cid]

    monkeypatch.setattr(docker, "list_containers", list_containers)
    monkeypatch.setattr(docker, "inspect_container", inspect)


def test_role_names():
    assert roles.role_of_member("n8n") == "main"
    assert roles.role_of_member("worker-2") == "worker"
    assert roles.role_of_member("runners-worker-1") == "runners"
    assert roles.role_of_member("webhook-1") == "webhook"
    assert roles.role_of_member("proxy") == "proxy"
    assert roles.role_of_member("grafana") == "other"


async def test_bundle_rows_from_container_state(monkeypatch):
    def c(cid, member):
        return {"id_full": cid, "name": f"agd-x-{member}",
                "labels": {"ageniusdesk.bundle": "b1", "ageniusdesk.bundle.member": member}}

    listed = [c("m", "n8n"), c("w1", "worker-1"), c("w2", "worker-2"), c("r", "runners"),
              c("rw1", "runners-worker-1"), c("pg", "postgres"), c("rd", "redis"),
              {"id_full": "o", "name": "other",
               "labels": {"ageniusdesk.bundle": "b2", "ageniusdesk.bundle.member": "n8n"}}]
    infos = {"m": _state(), "w1": _state(), "w2": _state(health="unhealthy", restarts=3), "r": _state(health=""),
             "rw1": _state(status="exited", health=""), "pg": _state(), "rd": _state()}
    _fake_docker(monkeypatch, listed, infos)

    out = await roles.collect({"id": "i1", "runtime": "docker", "deploy_ref": {"bundle_id": "b1"}})
    assert out["ok"] and out["source"] == "bundle" and out["healthy"] is False
    assert [(r["role"], r["ready"], r["desired"]) for r in out["roles"]] == [
        ("main", 1, 1), ("worker", 1, 2), ("runners", 1, 2), ("postgres", 1, 1), ("redis", 1, 1)]
    worker2 = next(m for m in out["roles"][1]["members"] if m["name"] == "worker-2")
    assert worker2["health"] == "unhealthy" and worker2["restarts"] == 3
    assert roles.summary(out["roles"]) == "main 1/1 · worker 1/2 · runners 1/2 · postgres 1/1 · redis 1/1"


async def test_compose_rows_use_service_names_and_images(monkeypatch):
    def c(cid, name, image, service):
        return {"id_full": cid, "name": name, "image": image,
                "labels": {"com.docker.compose.project": "flows", "com.docker.compose.service": service}}

    listed = [c("m", "flows-n8n-1", "docker.n8n.io/n8nio/n8n:2.36.5", "n8n"),
              c("w", "flows-n8n-worker-1", "docker.n8n.io/n8nio/n8n:2.36.5", "n8n-worker"),
              c("h", "flows-n8n-webhook-1", "n8nio/n8n:2.36.5", "n8n-webhook"),
              c("p", "flows-caddy-1", "caddy:2-alpine", "caddy"),
              c("pg", "flows-postgres-1", "postgres:18", "postgres"),
              c("g", "flows-grafana-1", "grafana/grafana", "grafana")]
    infos = {k: _state() for k in ("m", "w", "h", "p", "pg", "g")}
    _fake_docker(monkeypatch, listed, infos)
    out = await roles.collect({"id": "i2", "runtime": "docker", "deploy_ref": {"compose_project": "flows"}})
    assert out["source"] == "compose" and out["healthy"] is True
    assert [r["role"] for r in out["roles"]] == ["proxy", "main", "webhook", "worker", "postgres"]


async def test_kubernetes_rows_from_pods_then_deployments(monkeypatch, tmp_path):
    monkeypatch.setattr(clusters, "CLUSTERS_FILE", tmp_path / "clusters.json")
    clusters.add_cluster({"name": "Lab", "kubeconfig_ref": "$KUBE_LAB"})

    @contextlib.contextmanager
    def fake_session(cluster, **kw):
        yield object()

    pods = [{"name": "n8n-abc", "role": "main", "phase": "Running", "ready": True, "restarts": 0,
             "containers": [{"name": "n8n-main", "ready": True, "restarts": 0},
                            {"name": "task-runner", "ready": False, "restarts": 3}]},
            {"name": "n8n-worker-1", "role": "worker", "phase": "Running", "ready": True, "restarts": 1},
            {"name": "n8n-worker-2", "role": "worker", "phase": "Pending", "ready": False, "restarts": 0},
            {"name": "n8n-runner-x", "role": "runner", "phase": "Running", "ready": True, "restarts": 0}]
    work = {"deployments": [{"name": "n8n", "role": "main", "ready": 1, "desired": 1},
                            {"name": "n8n-worker", "role": "worker", "ready": 1, "desired": 2}],
            "pods": pods, "hosts": []}

    async def workloads(sess, ns):
        assert ns == "n8n-legacy"
        return work

    monkeypatch.setattr(kubeconfig, "session", fake_session)
    monkeypatch.setattr(helm, "workloads", workloads)
    ref = {"cluster_id": "lab", "namespace": "n8n-legacy", "release": "legacy"}
    out = await roles.collect({"id": "i3", "runtime": "kubernetes", "deploy_ref": ref})
    assert out["source"] == "kubernetes" and out["healthy"] is False
    assert [(r["role"], r["ready"], r["desired"]) for r in out["roles"]] == [("main", 1, 1), ("worker", 1, 2),
                                                                            ("runners", 1, 2)]
    sidecar = next(m for r in out["roles"] if r["role"] == "runners" for m in r["members"]
                   if m["name"] == "n8n-abc/task-runner")
    assert sidecar["ready"] is False and sidecar["restarts"] == 3
    work["pods"] = []
    out = await roles.collect({"id": "i3", "runtime": "kubernetes", "deploy_ref": ref})
    assert [(r["role"], r["ready"], r["desired"]) for r in out["roles"]] == [("main", 1, 1), ("worker", 1, 2)]

    out = await roles.collect({"id": "i4", "runtime": "kubernetes", "deploy_ref": {"cluster_id": "gone"}})
    assert out["ok"] is False and "not registered" in out["error"]


async def test_external_probe_and_docker_down(monkeypatch):
    async def up(url, timeout_s=5.0):
        return True, "HTTP 200"

    monkeypatch.setattr(roles, "probe_url", up)
    out = await roles.collect({"id": "i5", "url": "http://n8n.example:5678"})
    assert out["source"] == "url" and out["healthy"] and roles.summary(out["roles"]) == "main 1/1"

    async def boom(all=True):
        raise RuntimeError("no docker")

    monkeypatch.setattr(docker, "list_containers", boom)
    out = await roles.collect({"id": "i6", "runtime": "docker", "deploy_ref": {"bundle_id": "b1"}})
    assert out["ok"] is False and "no docker" in out["error"] and out["roles"] == []


async def test_probe_url_reports_transport_errors():
    ok, detail = await roles.probe_url("http://127.0.0.1:9", timeout_s=0.5)
    assert ok is False and detail


async def test_instance_health_route(client, tmp_data_dir, monkeypatch):
    add_instance({"id": "h1", "name": "H", "url": "http://n8n.example:5678", "api_key": "k"})

    async def up(url, timeout_s=5.0):
        assert url == "http://n8n.example:5678"
        return True, "HTTP 200"

    monkeypatch.setattr(roles, "probe_url", up)
    r = await client.get("/api/n8n/instances/h1/health")
    assert r.status_code == 200
    body = r.json()
    assert body["summary"] == "main 1/1" and body["healthy"] is True and body["runtime"] == "external"
    assert (await client.get("/api/n8n/instances/nope/health")).status_code == 404


async def test_batch_health_route_answers_many_instances_in_one_read(client, tmp_data_dir, monkeypatch):
    for i in range(3):
        add_instance({"id": f"b{i}", "name": f"B{i}", "url": f"http://n8n-{i}.example:5678", "api_key": "k"})
    seen: list[str] = []

    async def probe(url, timeout_s=5.0):
        seen.append(url)
        return (not url.startswith("http://n8n-2")), "HTTP 200"

    monkeypatch.setattr(roles, "probe_url", probe)
    r = await client.get("/api/n8n/instances-health?ids=b0,b1,b2,nope,b0")
    assert r.status_code == 200
    res = r.json()["results"]
    assert set(res) == {"b0", "b1", "b2"}, "unknown ids are left out, repeats probed once"
    assert len(seen) == 3
    assert res["b0"]["summary"] == "main 1/1" and res["b2"]["healthy"] is False
    assert (await client.get("/api/n8n/instances-health")).json() == {"results": {}}


@pytest.mark.parametrize("rows,expected", [
    ([], ""),
    ([{"role": "main", "ready": 1, "desired": 1}], "main 1/1"),
])
def test_summary(rows, expected):
    assert roles.summary(rows) == expected


@pytest.mark.parametrize(("name", "role"), [
    ("n8n-main-694894845-4z2x7", "main"),
    ("n8n-worker-86f7c77854-rw6kp", "worker"),
    ("postgres-75c84688f-hz626", "postgres"),
    ("redis-7c46f4654d-26l25", "redis"),
    ("cloudflared-5588444b4f-vzd89", "other"),
    ("n8n-ai-token-exporter-5db95c8fdc-6l94k", "other"),
    ("redis-exporter-6b9d7c5f4-x2k8p", "other"),
    ("postgres-exporter-7f8c9d6b5-q4w1z", "other"),
    ("legacy", "main"),
])
def test_unlabelled_pods_get_their_role_from_the_name(name, role):
    """A chart without app.kubernetes.io/component: data stores and sidecars are not counted as main."""
    from backend.modules.k8s_mgr.helm import _role_of

    assert _role_of({"metadata": {"name": name, "labels": {"app": name.split("-")[0]}}}) == role


def test_a_component_label_still_wins():
    from backend.modules.k8s_mgr.helm import _role_of

    assert _role_of({"metadata": {"name": "redis-thing", "labels": {"app.kubernetes.io/component": "main"}}}) == "main"
