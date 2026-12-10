"""Adopting a Helm release the dashboard did not deploy (k8s_mgr/adopt.py) and
the /adopt route with the driver stubbed."""

from __future__ import annotations

from dataclasses import replace

import pytest

from backend import config as cfg
from backend import n8n_topology as nt
from backend.modules.docker_mgr import deployer as docker_deployer
from backend.modules.k8s_mgr import adopt, clusters, deployer, helm, values
from backend.modules.k8s_mgr.clusters import Cluster

LAB = Cluster(id="lab", name="lab", kubeconfig_ref="$KUBE_LAB", ingress_class="nginx",
              cert_issuer="le", host_suffix=".n8n.example.com")


def _strip_refs(t: nt.Topology) -> nt.Topology:
    return replace(t, database=replace(t.database, password_ref=""), redis=replace(t.redis, password_ref=""))


@pytest.mark.parametrize("topo", [
    nt.Topology(mode="queue", workers=3, worker_concurrency=7, webhook_processors=2, runners=True,
                database=nt.DatabaseRef(kind="external", host="pg.internal", port=5433, name="flows", user="app",
                                        schema="n8n", ssl=True, ssl_reject_unauthorized=False, password_ref="$PG"),
                redis=nt.RedisRef(kind="external", host="redis.internal", port=6380, db=2, prefix="p", tls=True,
                                  password_ref="$RD"),
                executions=nt.ExecutionPolicy(timeout=300, save_on_success="none", prune_max_age_hours=48,
                                              concurrency_limit=5),
                binary_data="s3", version="2.36.5"),
    nt.Topology(mode="standalone", database=nt.DatabaseRef(kind="sqlite"), version="2.30.0"),
    nt.Topology(mode="queue", workers=1, webhook_processors=0,
                database=nt.DatabaseRef(kind="external", host="pg", password_ref="$PG"),
                redis=nt.RedisRef(kind="external", host="r")),
])
def test_values_round_trip(topo):
    """render -> topology_from_values recovers everything except secret refs."""
    spec = values.ReleaseSpec(release="r", host="r.n8n.example.com", s3_bucket="b", s3_region="us-east-1",
                              s3_role_arn="arn:aws:iam::1:role/x", db_ssl_ca_secret="rds-ca")
    rendered = values.render(topo, spec, LAB)
    back = adopt.topology_from_values(rendered)
    assert back == _strip_refs(topo)
    assert adopt.host_from_values(rendered) == "r.n8n.example.com"
    s = adopt.spec_from_values("r", rendered, "r.n8n.example.com")
    assert s.ingress is True and s.timezone == "UTC"
    if topo.binary_data == "s3":
        assert s.s3_bucket == "b" and s.s3_role_arn == "arn:aws:iam::1:role/x"
    if topo.database.ssl:
        assert s.db_ssl_ca_secret == "rds-ca"


def test_bundled_subcharts_and_missing_keys_take_chart_defaults():
    t = adopt.topology_from_values({"queueMode": {"enabled": True}, "database": {"type": "postgresdb"}})
    assert t.mode == "queue" and t.workers == 1 and t.worker_concurrency == 10
    assert t.database.kind == "private" and t.redis.kind == "private" and t.version == "stable"
    assert adopt.topology_from_values({}).mode == "standalone"
    assert adopt.topology_from_values({}).database.kind == "sqlite"
    assert adopt.host_from_values({"webhook": {"url": "https://x.example.com/"}}) == "x.example.com"
    assert adopt.host_from_values({"ingress": {"enabled": True, "hosts": ["h.example.com"]}}) == "h.example.com"


def test_scrub_redacts_inline_secrets_but_keeps_secret_names():
    v = {
        "database": {"password": "pw", "passwordSecret": {"name": "db", "key": "password"}},
        "taskRunners": {"authToken": {"value": "tok", "existingSecret": "n8n-runners",
                                      "existingSecretKey": "auth-token"}},
        "secretRefs": {"existingSecret": "core"},
        "s3": {"auth": {"accessKeyId": "AKIA", "secretAccessKey": "s3cr3t"}},
        "config": {"encryptionKey": "enc", "timezone": "UTC"},
        "extraEnv": [{"name": "N8N_LICENSE_ACTIVATION_KEY", "value": "lic"}],
    }
    s = adopt.scrub(v)
    assert s["database"]["password"] == adopt.REDACTED
    assert s["database"]["passwordSecret"] == {"name": "db", "key": "password"}
    assert s["taskRunners"]["authToken"]["value"] == adopt.REDACTED
    assert s["taskRunners"]["authToken"]["existingSecret"] == "n8n-runners"
    assert s["s3"]["auth"]["secretAccessKey"] == adopt.REDACTED and s["s3"]["auth"]["accessKeyId"] == "AKIA"
    assert s["config"]["encryptionKey"] == adopt.REDACTED and s["config"]["timezone"] == "UTC"
    assert s["extraEnv"][0]["value"] == "lic"  # env values are not classified; the operator sees the values.yaml
    assert adopt.chart_version_of({"chart": "n8n-1.11.0"}) == "1.11.0"
    assert adopt.chart_version_of({"chart": "n8n"}) == ""


@pytest.fixture
def k8s_env(tmp_data_dir, tmp_path, monkeypatch):
    monkeypatch.setattr(clusters, "CLUSTERS_FILE", tmp_path / "clusters.json")
    monkeypatch.setattr(deployer, "RELEASES_DIR", tmp_path / "k8s")
    monkeypatch.setattr(docker_deployer.template_state, "STATE_DIR", tmp_path / "template_state")
    cfg.set_secret("KUBE_LAB", "apiVersion: v1\nkind: Config\nclusters: []\n")
    return tmp_path


def _stub_driver(monkeypatch, rendered, rows=None, hosts=()):
    calls = []

    async def lst(sess, namespace=""):
        calls.append(("list", namespace))
        return rows if rows is not None else [
            {"name": "legacy", "namespace": namespace or "n8n-legacy", "chart": "n8n-1.10.2", "revision": 4,
             "status": "deployed", "app_version": "2.30.0"}]

    async def get_values(sess, release, namespace, all=True):
        calls.append(("values", release, namespace, all))
        return rendered

    async def work(sess, ns):
        return {"deployments": [{"name": "legacy", "role": "main", "ready": 1, "desired": 1}], "pods": [],
                "hosts": list(hosts)}

    monkeypatch.setattr(helm, "list_releases", lst)
    monkeypatch.setattr(helm, "get_values", get_values)
    monkeypatch.setattr(helm, "workloads", work)
    return calls


@pytest.mark.usefixtures("install_admin_client")
async def test_adopt_route_records_the_release_and_register_follows(client, k8s_env, monkeypatch):
    await client.post("/api/k8s/clusters", json={"name": "Lab", "kubeconfig_ref": "$KUBE_LAB", "cert_issuer": "le",
                                                 "ingress_class": "nginx"})
    topo = nt.Topology(mode="queue", workers=2, database=nt.DatabaseRef(kind="external", host="pg"),
                       redis=nt.RedisRef(kind="external", host="r"), version="2.30.0")
    rendered = values.render(topo, values.ReleaseSpec(release="legacy", host="legacy.example.com"), LAB)
    rendered["database"]["password"] = "inline-pw"  # an operator's shortcut; must not be stored
    calls = _stub_driver(monkeypatch, rendered)

    r = await client.post("/api/k8s/clusters/lab/releases/legacy/adopt", json={"namespace": "flows"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["namespace"] == "flows" and body["host"] == "legacy.example.com"
    assert body["url"] == "https://legacy.example.com" and body["chart_version"] == "1.10.2"
    assert body["summary"].startswith("queue · 2 workers")
    assert ("values", "legacy", "flows", True) in calls

    rec = deployer.load_release_record("lab", "legacy")
    assert rec["source"] == "adopted" and rec["chart_version"] == "1.10.2" and rec["adopted_revision"] == 4
    assert rec["topology"]["workers"] == 2 and rec["namespace"] == "flows"
    stored_yaml = (k8s_env / "k8s" / "lab" / "legacy" / "values.yaml").read_text(encoding="utf-8")
    assert "inline-pw" not in stored_yaml and adopt.REDACTED in stored_yaml

    listed = (await client.get("/api/k8s/clusters/lab/releases")).json()["releases"]
    assert listed[0]["managed"] is True and listed[0]["summary"].startswith("queue")

    reg = await client.post("/api/k8s/clusters/lab/releases/legacy/register", json={"api_key": "k"})
    assert reg.status_code == 200
    inst = next(i for i in (await client.get("/api/n8n/instances")).json()["instances"] if i["name"] == "legacy")
    assert inst["runtime"] == "kubernetes" and inst["deploy_ref"]["namespace"] == "flows"


@pytest.mark.usefixtures("install_admin_client")
async def test_adopt_route_errors(client, k8s_env, monkeypatch):
    await client.post("/api/k8s/clusters", json={"name": "Lab", "kubeconfig_ref": "$KUBE_LAB"})
    _stub_driver(monkeypatch, {}, rows=[{"name": "cache", "namespace": "n8n-cache", "chart": "redis-1.0.0"}])
    r = await client.post("/api/k8s/clusters/lab/releases/missing/adopt", json={})
    assert r.status_code == 404 and "not found" in r.json()["detail"]
    r = await client.post("/api/k8s/clusters/lab/releases/cache/adopt", json={})
    assert r.status_code == 404 and "not an n8n chart" in r.json()["detail"]

    async def boom(sess, namespace=""):
        raise helm.ToolError("helm", 1, "connection refused")

    monkeypatch.setattr(helm, "list_releases", boom)
    r = await client.post("/api/k8s/clusters/lab/releases/x/adopt", json={})
    assert r.status_code == 502
    assert (await client.post("/api/k8s/clusters/nope/releases/x/adopt", json={})).status_code == 404
