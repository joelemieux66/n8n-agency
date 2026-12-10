"""helm/kubectl driver with fake binaries, and the /api/k8s routes with the driver
stubbed (k8s_mgr). No cluster is touched."""

from __future__ import annotations

import asyncio
import json
import sys

import pytest

from backend import config as cfg
from backend.modules.docker_mgr import deployer as docker_deployer
from backend.modules.k8s_mgr import clusters, deployer, helm, kubeconfig

PY = sys.executable


def _sess(env=None):
    return kubeconfig.Session(kubeconfig_path="/tmp/kc", env={**kubeconfig.base_env(), **(env or {})}, context="")


# ── driver ───────────────────────────────────────────────────────────────────


async def test_run_streams_lines_and_returns_output():
    seen = []

    async def step(line):
        seen.append(line)

    out = await helm.run([PY, "-c", "import sys; print('a'); print('b', file=sys.stderr); print('c')"], _sess(),
                         step=step)
    # stderr is streamed to the operator but kept out of the returned output, so
    # `kubectl -o json` stays parseable when it warns (the k3s lab's version skew).
    assert out.splitlines() == ["a", "c"] and set(seen) == {"a", "b", "c"}
    with pytest.raises(helm.ToolError, match="boom-err"):
        await helm.run([PY, "-c", "import sys; print('boom-err', file=sys.stderr); raise SystemExit(2)"], _sess())


async def test_run_feeds_stdin_and_raises_on_failure():
    out = await helm.run([PY, "-c", "import sys; print(sys.stdin.read().upper())"], _sess(), stdin="kind: Secret")
    assert out.strip() == "KIND: SECRET"
    with pytest.raises(helm.ToolError, match="exited 3"):
        await helm.run([PY, "-c", "print('boom'); raise SystemExit(3)"], _sess())
    with pytest.raises(helm.ToolError, match="timed out"):
        await helm.run([PY, "-c", "import time; time.sleep(5)"], _sess(), timeout_s=1)


async def test_run_uses_the_scrubbed_environment(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "leak")
    out = await helm.run([PY, "-c", "import os; print('ANTHROPIC_API_KEY' in os.environ, 'KUBECONFIG' in os.environ)"],
                         _sess({"KUBECONFIG": "/tmp/kc"}))
    assert out.strip() == "False True"


async def test_can_i_and_workloads_parse_kubectl_output(monkeypatch):
    calls = []

    async def fake_run(argv, sess, *, stdin=None, step=None, timeout_s=0):
        calls.append(argv)
        if "can-i" in argv:
            return "yes\n" if "secrets" in argv else "no\n"
        if argv[-2:] == ["-o", "json"] and "deploy" in argv:
            main = {"metadata": {"name": "n8n", "labels": {"app.kubernetes.io/component": "main"}},
                    "spec": {"replicas": 1, "template": {"spec": {"containers": [{"image": "n8nio/n8n:2.36.5"}]}}},
                    "status": {"readyReplicas": 1}}
            return json.dumps({"items": [main,
                                         {"metadata": {"name": "n8n-worker"}, "spec": {"replicas": 2},
                                          "status": {"readyReplicas": 1}}]})
        if argv[-2:] == ["-o", "json"] and "statefulset" in argv:
            runner = {"metadata": {"name": "n8n-sandbox-privileged-runner",
                                   "labels": {"app.kubernetes.io/component": "privileged-runner"}},
                      "spec": {"replicas": 1}, "status": {"readyReplicas": 1}}
            return json.dumps({"items": [runner]})
        if "pods" in argv:
            return json.dumps({"items": [{"metadata": {"name": "n8n-worker-abc"}, "status": {
                "phase": "Running", "conditions": [{"type": "Ready", "status": "True"}],
                "containerStatuses": [{"name": "n8n-worker", "ready": True, "restartCount": 2},
                                      {"name": "task-runner", "ready": False, "restartCount": 0}]}}]})
        if "ingress" in argv:
            return json.dumps({"items": [{"spec": {"rules": [{"host": "n8n.example.com"}]}}]})
        if "apply" in argv:
            assert stdin and "kind: Secret" in stdin
            return "secret/x configured"
        return "{}"

    monkeypatch.setattr(helm, "run", fake_run)
    sess = _sess()
    assert await helm.can_i(sess, "create", "secrets", "ns") is True
    assert await helm.can_i(sess, "*", "*") is False
    w = await helm.workloads(sess, "ns")
    assert w["deployments"] == [
        {"name": "n8n", "kind": "Deployment", "ready": 1, "desired": 1, "role": "main", "image": "n8nio/n8n:2.36.5",
         "instance": ""},
        {"name": "n8n-worker", "kind": "Deployment", "ready": 1, "desired": 2, "role": "worker", "image": "",
         "instance": ""},
        {"name": "n8n-sandbox-privileged-runner", "kind": "StatefulSet", "ready": 1, "desired": 1,
         "role": "sandbox-runner", "image": "", "instance": ""},
    ]
    assert w["pods"][0]["role"] == "worker" and w["pods"][0]["restarts"] == 2 and w["hosts"] == ["n8n.example.com"]
    assert w["pods"][0]["containers"] == [{"name": "n8n-worker", "ready": True, "restarts": 2},
                                          {"name": "task-runner", "ready": False, "restarts": 0}]
    await helm.apply_manifests(sess, [{"kind": "Secret", "metadata": {"name": "x"}}])
    assert any("apply" in c for c in calls)
    assert calls[0][:3] == ["kubectl", "--kubeconfig", "/tmp/kc"]


async def test_helm_commands_are_shaped_right(monkeypatch):
    argvs = []

    async def fake_run(argv, sess, *, stdin=None, step=None, timeout_s=0):
        argvs.append(argv)
        return "[]" if "list" in argv or "history" in argv else "ok"

    monkeypatch.setattr(helm, "run", fake_run)
    sess = _sess()
    await helm.upgrade_install(sess, "n8n", "n8n-n8n", "oci://x/n8n", "1.11.0", "/tmp/v.yaml")
    assert argvs[-1] == ["helm", "--kubeconfig", "/tmp/kc", "upgrade", "--install", "n8n", "oci://x/n8n",
                         "--version", "1.11.0", "-n", "n8n-n8n", "--create-namespace", "-f", "/tmp/v.yaml",
                         "--wait", "--timeout", "10m"]
    await helm.rollback(sess, "n8n", "ns", 3)
    assert argvs[-1][3:] == ["rollback", "n8n", "3", "-n", "ns", "--wait"]
    await helm.uninstall(sess, "n8n", "ns")
    assert argvs[-1][-1] == "--keep-history"
    assert await helm.list_releases(sess) == [] and argvs[-1][-1] == "-A"


async def test_list_releases_falls_back_to_the_namespaces_it_may_read(monkeypatch):
    """A Role per namespace (no ClusterRole on secrets) is refused `helm list -A`; list namespace by namespace."""
    argvs = []

    async def fake_run(argv, sess, *, stdin=None, step=None, timeout_s=0):
        argvs.append(argv)
        if argv[0] == "kubectl":
            return "namespace/n8n-a\nnamespace/kube-system\nnamespace/n8n-b\n"
        ns = argv[argv.index("-n") + 1] if "-n" in argv else None
        if ns is None or ns == "kube-system":
            raise helm.ToolError("helm", 1, "Error: list: failed to list: secrets is forbidden: cannot list")
        return f'[{{"name": "{ns}", "namespace": "{ns}", "chart": "n8n-1.0"}}]'

    monkeypatch.setattr(helm, "run", fake_run)
    rows = await helm.list_releases(_sess())
    assert sorted(r["name"] for r in rows) == ["n8n-a", "n8n-b"]

    async def other_error(argv, sess, **kw):
        raise helm.ToolError("helm", 1, "Kubernetes cluster unreachable")

    monkeypatch.setattr(helm, "run", other_error)
    with pytest.raises(helm.ToolError, match="unreachable"):
        await helm.list_releases(_sess())


# ── routes ───────────────────────────────────────────────────────────────────


@pytest.fixture
def k8s_env(tmp_data_dir, tmp_path, monkeypatch):
    monkeypatch.setattr(clusters, "CLUSTERS_FILE", tmp_path / "clusters.json")
    monkeypatch.setattr(deployer, "RELEASES_DIR", tmp_path / "k8s")
    monkeypatch.setattr(docker_deployer.template_state, "STATE_DIR", tmp_path / "template_state")
    cfg.set_secret("KUBE_LAB", "apiVersion: v1\nkind: Config\nclusters: []\n")
    cfg.set_secret("PG", "pg-pw")

    async def tools():
        return {"helm": {"available": True, "version": "v3.16"}, "kubectl": {"available": True, "version": "v1.31"},
                "aws": {"available": False}}

    monkeypatch.setattr(helm, "tool_versions", tools)
    return tmp_path


FIELDS = {"instance_name": "client-a", "host": "client-a.n8n.example.com", "username": "admin",
          "password": "hunter2hunter2", "timezone": "UTC", "n8n_version": "2.36.5", "database": "external",
          "db_host": "pg.internal", "db_password_ref": "$PG", "workers": 2, "redis": "external",
          "redis_host": "redis.internal"}


@pytest.mark.usefixtures("install_admin_client")
async def test_cluster_routes(client, k8s_env):
    r = await client.post("/api/k8s/clusters", json={"name": "Lab", "kubeconfig_ref": "$KUBE_LAB",
                                                     "ingress_class": "nginx", "cert_issuer": "le"})
    assert r.status_code == 200 and r.json()["cluster"]["id"] == "lab"
    assert (await client.post("/api/k8s/clusters", json={"name": "bad", "kubeconfig_ref": "raw"})).status_code == 400
    assert [c["id"] for c in (await client.get("/api/k8s/clusters")).json()["clusters"]] == ["lab"]
    r = await client.put("/api/k8s/clusters/lab", json={"name": "Lab", "kubeconfig_ref": "$KUBE_LAB",
                                                        "host_suffix": ".n8n.example.com"})
    assert r.json()["cluster"]["host_suffix"] == ".n8n.example.com"
    st = (await client.get("/api/k8s/status")).json()
    assert st["ready"] and st["clusters"] == 1 and st["chart_version"] == "1.11.0"
    assert (await client.delete("/api/k8s/clusters/lab")).status_code == 200
    assert (await client.get("/api/k8s/clusters")).json()["clusters"] == []
    assert (await client.delete("/api/k8s/clusters/lab")).status_code == 404


@pytest.mark.usefixtures("install_admin_client")
async def test_plan_is_secret_free_and_validated(client, k8s_env):
    await client.post("/api/k8s/clusters", json={"name": "Lab", "kubeconfig_ref": "$KUBE_LAB", "ingress_class": "nginx",
                                                 "cert_issuer": "le"})
    r = await client.post("/api/k8s/plan", json={"cluster_id": "lab", "fields": FIELDS})
    assert r.status_code == 200, r.text
    p = r.json()
    assert p["release"] == "client-a" and p["namespace"] == "n8n-client-a"
    assert p["url"] == "https://client-a.n8n.example.com"
    assert p["summary"].startswith("queue · 2 workers")
    assert p["secrets"] == ["client-a-core", "client-a-runners", "client-a-db"]
    assert "pg-pw" not in p["values_yaml"] and "$PG" not in p["values_yaml"]
    assert p["values"]["database"]["passwordSecret"]["name"] == "client-a-db"
    bad = await client.post("/api/k8s/plan", json={"cluster_id": "lab", "fields": {**FIELDS, "database": "postgres"}})
    assert bad.status_code == 400 and "bundle Postgres" in bad.json()["detail"]
    assert (await client.post("/api/k8s/plan", json={"cluster_id": "nope", "fields": FIELDS})).status_code == 404


@pytest.mark.usefixtures("install_admin_client")
async def test_deploy_streams_secrets_values_and_helm(client, k8s_env, monkeypatch):
    await client.post("/api/k8s/clusters", json={"name": "Lab", "kubeconfig_ref": "$KUBE_LAB",
                                                 "ingress_class": "nginx"})
    applied, helm_calls = [], []

    async def fake_apply(sess, manifests, step=None):
        applied.extend(manifests)

    async def fake_ns(sess, ns, step=None):
        pass

    async def fake_upgrade(sess, release, namespace, chart, version, values_path, step=None, wait=True):
        helm_calls.append((release, namespace, chart, version, open(values_path, encoding="utf-8").read()))
        await step("Release \"client-a\" has been upgraded. Happy Helming!")
        return "ok"

    async def fake_workloads(sess, namespace):
        return {"deployments": [{"name": "client-a-n8n", "ready": 1, "desired": 1, "role": "main"}], "pods": [],
                "hosts": []}

    monkeypatch.setattr(helm, "apply_manifests", fake_apply)
    monkeypatch.setattr(helm, "ensure_namespace", fake_ns)
    monkeypatch.setattr(helm, "upgrade_install", fake_upgrade)
    monkeypatch.setattr(helm, "workloads", fake_workloads)
    monkeypatch.setattr(asyncio, "sleep", _fast_sleep)
    # The stubbed deploy finishes before the stream connects; keep the queue so it can be read back.
    monkeypatch.setattr(docker_deployer, "release", lambda _id: None)

    r = await client.post("/api/k8s/deploy", json={"cluster_id": "lab", "fields": FIELDS})
    assert r.status_code == 200, r.text
    deploy_id = r.json()["deploy_id"]
    events = []
    async with client.stream("GET", f"/api/containers/deploy/{deploy_id}/progress") as resp:
        async for line in resp.aiter_lines():
            if line.startswith("data:"):
                ev = json.loads(line[5:])
                if ev is None:
                    break
                events.append(ev)
    kinds = [e["event"] for e in events]
    assert kinds[-1] == "done", events[-1]
    done = events[-1]
    assert done["runtime"] == "kubernetes" and done["release"] == "client-a" and done["namespace"] == "n8n-client-a"
    assert done["url"] == "http://client-a.n8n.example.com" and done["topology"]["mode"] == "queue"
    # Secrets were resolved from the store and the minted refs; values carry names only.
    names = [m["metadata"]["name"] for m in applied]
    assert names == ["client-a-core", "client-a-runners", "client-a-db"]
    core = next(m for m in applied if m["metadata"]["name"] == "client-a-core")["stringData"]
    assert core["N8N_ENCRYPTION_KEY"] and not core["N8N_ENCRYPTION_KEY"].startswith("$")
    assert next(m for m in applied if m["metadata"]["name"] == "client-a-db")["stringData"] == {"password": "pg-pw"}
    assert cfg.has_secret("N8N_K8S_LAB_CLIENT_A_ENCRYPTION_KEY")
    assert cfg.has_secret("N8N_K8S_LAB_CLIENT_A_RUNNERS_TOKEN")
    release, ns, chart, version, text = helm_calls[0]
    assert (release, ns, version) == ("client-a", "n8n-client-a", "1.11.0") and chart.startswith("oci://")
    assert "pg-pw" not in text and "existingSecret: client-a-core" in text
    # The record for diff/adopt.
    rec = deployer.load_release_record("lab", "client-a")
    assert rec["namespace"] == "n8n-client-a" and rec["topology"]["workers"] == 2
    assert "password" not in rec["fields"] and rec["fields"]["db_password_ref"] == "$PG"
    assert (k8s_env / "k8s" / "lab" / "client-a" / "values.yaml").exists()


@pytest.mark.usefixtures("install_admin_client")
async def test_deploy_refuses_without_tools_and_bad_shapes(client, k8s_env, monkeypatch):
    await client.post("/api/k8s/clusters", json={"name": "Lab", "kubeconfig_ref": "$KUBE_LAB"})
    bad = await client.post("/api/k8s/deploy", json={"cluster_id": "lab", "fields": {**FIELDS, "db_host": ""}})
    assert bad.status_code == 400

    async def no_tools():
        return {"helm": {"available": False}, "kubectl": {"available": False}, "aws": {"available": False}}

    monkeypatch.setattr(helm, "tool_versions", no_tools)
    assert (await client.post("/api/k8s/deploy", json={"cluster_id": "lab", "fields": FIELDS})).status_code == 503


@pytest.mark.usefixtures("install_admin_client")
async def test_register_release_creates_a_kubernetes_instance(client, k8s_env, monkeypatch):
    await client.post("/api/k8s/clusters", json={"name": "Lab", "kubeconfig_ref": "$KUBE_LAB", "cert_issuer": "le",
                                                 "ingress_class": "nginx"})
    c = clusters.get_cluster("lab")
    from backend import n8n_topology as nt
    from backend.modules.k8s_mgr import values

    spec = deployer.spec_from_fields(c, FIELDS)
    topo = nt.topology_from_form(FIELDS)
    deployer.save_release_record(c, "client-a", "n8n-client-a", topo, spec, values.render(topo, spec, c), FIELDS)
    missing = await client.post("/api/k8s/clusters/lab/releases/nope/register", json={"api_key": "k"})
    assert missing.status_code == 404
    r = await client.post("/api/k8s/clusters/lab/releases/client-a/register", json={"api_key": "k", "name": "Client A"})
    assert r.status_code == 200 and r.json()["updated"] is False
    rows = (await client.get("/api/n8n/instances")).json()["instances"]
    inst = next(i for i in rows if i["name"] == "Client A")
    assert inst["runtime"] == "kubernetes" and inst["url"] == "https://client-a.n8n.example.com"
    assert inst["deploy_ref"] == {"cluster_id": "lab", "namespace": "n8n-client-a", "release": "client-a"}
    assert inst["topology_summary"].startswith("queue · 2 workers")
    again = await client.post("/api/k8s/clusters/lab/releases/client-a/register", json={"api_key": "k"})
    assert again.json()["updated"] is True


@pytest.mark.usefixtures("install_admin_client")
async def test_release_status_uses_the_stubbed_driver(client, k8s_env, monkeypatch):
    await client.post("/api/k8s/clusters", json={"name": "Lab", "kubeconfig_ref": "$KUBE_LAB"})

    async def hist(sess, release, ns):
        return [{"revision": 1, "status": "deployed"}]

    async def work(sess, ns):
        return {"deployments": [], "pods": [], "hosts": []}

    async def lst(sess, namespace=""):
        return [{"name": "client-a", "namespace": "n8n-client-a", "chart": "n8n-1.11.0", "status": "deployed"},
                {"name": "other", "namespace": "x", "chart": "redis-1.0.0"}]

    monkeypatch.setattr(helm, "history", hist)
    monkeypatch.setattr(helm, "workloads", work)
    monkeypatch.setattr(helm, "list_releases", lst)
    r = await client.get("/api/k8s/clusters/lab/releases/client-a")
    assert r.status_code == 200 and r.json()["history"][0]["revision"] == 1 and r.json()["namespace"] == "n8n-client-a"
    rows = (await client.get("/api/k8s/clusters/lab/releases")).json()["releases"]
    assert [x["name"] for x in rows] == ["client-a"] and rows[0]["managed"] is False

    # A release deployed elsewhere lives in its own namespace, not the guessed `n8n-<release>`.
    seen = []

    async def hist2(sess, release, ns):
        seen.append(ns)
        return []

    async def lst2(sess, namespace=""):
        return [{"name": "tenant-1", "namespace": "tenant-1-ns", "chart": "n8n-1.0", "status": "deployed"}]

    monkeypatch.setattr(helm, "history", hist2)
    monkeypatch.setattr(helm, "list_releases", lst2)
    assert (await client.get("/api/k8s/clusters/lab/releases/tenant-1")).json()["namespace"] == "tenant-1-ns"
    assert (await client.get("/api/k8s/clusters/lab/releases/tenant-1?namespace=given")).json()["namespace"] == "given"
    assert seen == ["tenant-1-ns", "given"]

    # The same release name in two namespaces is ambiguous: ask for ?namespace= instead of guessing.
    async def lst3(sess, namespace=""):
        return [{"name": "dup", "namespace": "a", "chart": "n8n-1.0"},
                {"name": "dup", "namespace": "b", "chart": "n8n-1.0"}]

    monkeypatch.setattr(helm, "list_releases", lst3)
    amb = await client.get("/api/k8s/clusters/lab/releases/dup")
    assert amb.status_code == 409 and "namespace" in amb.json()["detail"]
    assert (await client.get("/api/k8s/clusters/lab/releases/dup?namespace=b")).json()["namespace"] == "b"


async def _fast_sleep(_s):
    return None


def test_helm_gets_kube_context_not_context(monkeypatch):
    """helm rejects kubectl's `--context`; a cluster with a context must reach helm as `--kube-context`."""


    seen: list[list[str]] = []

    async def fake_run(argv, sess, **kw):
        seen.append(list(argv))
        return "[]"

    monkeypatch.setattr(helm, "run", fake_run)
    sess = kubeconfig.Session(kubeconfig_path="/tmp/kc", env=kubeconfig.base_env(), context="lab")
    asyncio.run(helm.list_releases(sess))
    asyncio.run(helm.kubectl(sess, "get", "pods"))
    assert seen[0][:5] == ["helm", "--kubeconfig", "/tmp/kc", "--kube-context", "lab"]
    assert "--context" not in seen[0]
    assert seen[1][:5] == ["kubectl", "--kubeconfig", "/tmp/kc", "--context", "lab"]


@pytest.mark.parametrize("name", ["--kubeconfig=/etc/x", "..", "Bad_Name", "a" * 64, "-n", "x/y", ""])
def test_names_kubernetes_would_refuse_never_reach_a_command_line(name):
    with pytest.raises(ValueError):
        helm.check_namespace(name)
    with pytest.raises(ValueError):
        helm.check_release(name)


def test_valid_names_pass():
    assert helm.check_namespace("n8n-tenant-1") == "n8n-tenant-1"
    assert helm.check_release("lab1.v2") == "lab1.v2"
    with pytest.raises(ValueError):
        helm.check_release("a" * 54)


@pytest.mark.usefixtures("install_admin_client")
async def test_release_routes_refuse_bad_names_with_400(client, k8s_env, monkeypatch):
    await client.post("/api/k8s/clusters", json={"name": "Lab", "kubeconfig_ref": "$KUBE_LAB"})

    async def boom(*a, **k):
        raise AssertionError("helm must not run")

    monkeypatch.setattr(helm, "list_releases", boom)
    monkeypatch.setattr(helm, "history", boom)
    r = await client.get("/api/k8s/clusters/lab/releases/client-a?namespace=--kubeconfig=/etc/x")
    assert r.status_code == 400 and "namespace" in r.json()["detail"]
    assert (await client.get("/api/k8s/clusters/lab/releases/Bad_Name")).status_code == 400
    assert (await client.delete("/api/k8s/clusters/lab/releases/Bad_Name")).status_code == 400
    r = await client.post("/api/k8s/clusters/lab/releases/client-a/adopt", json={"namespace": "../x"})
    assert r.status_code == 400
