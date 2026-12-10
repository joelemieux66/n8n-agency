"""Chart values generation (k8s_mgr/values.py) against the official chart's values.yaml
and examples (tests/golden/chart, Apache-2.0, n8n-io/n8n-hosting)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from backend import n8n_topology as nt
from backend.modules.k8s_mgr import values
from backend.modules.k8s_mgr.clusters import Cluster

GOLDEN = Path(__file__).parent / "golden" / "chart"
CHART_VALUES = yaml.safe_load((GOLDEN / "values.yaml").read_text(encoding="utf-8"))


def _paths(d, prefix=""):
    out = set()
    for k, v in d.items():
        p = f"{prefix}.{k}" if prefix else k
        out.add(p)
        if isinstance(v, dict) and k != "annotations":
            out |= _paths(v, p)
    return out


CHART_PATHS = _paths(CHART_VALUES)
# Keys the chart documents only in examples or templates, not in values.yaml.
KNOWN_EXTRA = {
    "ingress.hosts", "ingress.tls", "ingress.webhookProcessor.tls", "ingress.webhookProcessor.annotations",
    "extraVolumes", "extraVolumeMounts", "database.ssl.ca", "redis.passwordSecret",
}

NGINX = Cluster(id="lab", name="lab", kubeconfig_ref="$KUBE_LAB", ingress_class="nginx",
                cert_issuer="letsencrypt-prod", host_suffix=".n8n.example.com", storage_class="longhorn")
EKS = Cluster(id="eks", name="eks", auth="aws-iam", aws_region="us-east-1", aws_cluster_name="prod",
              ingress_class="alb", cert_arn="arn:aws:acm:us-east-1:1:certificate/abc")
BARE = Cluster(id="bare", name="bare", kubeconfig_ref="$KUBE_BARE")

QUEUE = nt.Topology(
    mode="queue", workers=2, worker_concurrency=10, webhook_processors=2,
    database=nt.DatabaseRef(kind="external", host="postgres.example.internal", password_ref="$PG"),
    redis=nt.RedisRef(kind="external", host="redis.example.internal", password_ref="$RD"),
    version="2.36.5",
)


def test_every_emitted_key_exists_in_the_chart():
    """A typo in a values key would be silently ignored by helm; catch it here."""
    spec = values.ReleaseSpec(release="n8n", host="n8n.example.com", s3_bucket="b", s3_region="r", s3_role_arn="arn")
    topo = nt.Topology(mode="queue", workers=1, webhook_processors=1, binary_data="s3",
                       database=nt.DatabaseRef(kind="external", host="h", ssl=True),
                       redis=nt.RedisRef(kind="external", host="r", password_ref="$X"))
    for cluster in (NGINX, EKS):
        emitted = _paths(values.render(topo, values.ReleaseSpec(**{**spec.__dict__, "db_ssl_ca_secret": "rds-ca"}),
                                       cluster))
        unknown = {p for p in emitted if p not in CHART_PATHS and not any(p.startswith(k) for k in KNOWN_EXTRA)}
        assert not unknown, unknown


def test_standalone_sqlite_matches_the_standalone_example():
    ex = yaml.safe_load((GOLDEN / "example-standalone.yaml").read_text(encoding="utf-8"))
    v = values.render(nt.Topology(database=nt.DatabaseRef(kind="sqlite")), values.ReleaseSpec(release="n8n", host=""),
                      NGINX)
    assert v["queueMode"]["enabled"] is ex["queueMode"]["enabled"] is False
    assert v["database"] == ex["database"] == {"type": "sqlite", "useExternal": False}
    assert v["redis"]["enabled"] is ex["redis"]["enabled"] is False
    assert v["persistence"]["enabled"] is True and v["persistence"]["storageClassName"] == "longhorn"
    assert v["secretRefs"] == {"existingSecret": "n8n-core"}
    assert v["ingress"] == {"enabled": False}
    assert v["webhook"]["url"] == ""


def test_queue_mode_matches_the_https_ingress_example():
    ex = yaml.safe_load((GOLDEN / "example-https-ingress.yaml").read_text(encoding="utf-8"))
    v = values.render(QUEUE, values.ReleaseSpec(release="n8n", host="n8n.example.com"), NGINX)
    assert v["queueMode"] == ex["queueMode"]
    assert v["webhookProcessor"] == ex["webhookProcessor"]
    assert v["database"]["useExternal"] and v["database"]["host"] == ex["database"]["host"]
    assert v["database"]["passwordSecret"] == {"name": "n8n-db", "key": "password"}
    assert v["redis"]["host"] == ex["redis"]["host"] and v["redis"]["passwordSecret"] == {"name": "n8n-redis",
                                                                                          "key": "password"}
    assert v["webhook"]["url"] == ex["webhook"]["url"]
    ing = v["ingress"]
    assert ing["enabled"] and ing["className"] == "nginx"
    assert ing["annotations"] == ex["ingress"]["annotations"]
    assert ing["hosts"] == ex["ingress"]["hosts"]
    assert ing["tls"] == [{"secretName": "n8n-tls", "hosts": ["n8n.example.com"]}]
    assert ing["webhookProcessor"]["enabled"] and ing["webhookProcessor"]["className"] == "nginx"
    assert v["image"]["tag"] == "2.36.5"
    assert v["taskRunners"]["authToken"] == {"existingSecret": "n8n-runners", "existingSecretKey": "auth-token"}


def test_eks_shape_matches_the_production_s3_example():
    ex = yaml.safe_load((GOLDEN / "example-production-s3.yaml").read_text(encoding="utf-8"))
    topo = nt.Topology(
        mode="queue", workers=5, worker_concurrency=15, webhook_processors=2, binary_data="s3",
        database=nt.DatabaseRef(kind="external", host="rds.internal", ssl=True, password_ref="$PG"),
        redis=nt.RedisRef(kind="external", host="cache.internal", tls=True, password_ref="$RD"),
        executions=nt.ExecutionPolicy(timeout=3600, concurrency_limit=50),
    )
    spec = values.ReleaseSpec(release="prod", host="n8n.corp.example", s3_bucket="bkt", s3_region="us-east-1",
                              s3_role_arn="arn:aws:iam::1:role/n8n-s3", db_ssl_ca_secret="rds-ca")
    v = values.render(topo, spec, EKS)
    # S3 via IRSA, exactly the example's shape.
    assert v["s3"]["auth"] == ex["s3"]["auth"] == {"autoDetect": True}
    assert v["s3"]["storage"] == ex["s3"]["storage"]
    assert v["serviceAccount"]["annotations"] == {"eks.amazonaws.com/role-arn": "arn:aws:iam::1:role/n8n-s3"}
    assert v["serviceAccount"]["awsRoleArn"] == "arn:aws:iam::1:role/n8n-s3"
    # ALB ingress with ACM.
    ann = v["ingress"]["annotations"]
    assert ann["alb.ingress.kubernetes.io/scheme"] == "internet-facing"
    assert ann["alb.ingress.kubernetes.io/target-type"] == "ip"
    assert ann["alb.ingress.kubernetes.io/certificate-arn"] == EKS.cert_arn
    assert ann["alb.ingress.kubernetes.io/ssl-redirect"] == "443"
    assert v["ingress"]["className"] == "alb" and v["ingress"]["tls"] == []
    assert v["webhook"]["url"] == "https://n8n.corp.example"
    # RDS SSL with the CA mounted from a Secret; ElastiCache TLS.
    assert v["database"]["ssl"] == {"enabled": True, "ca": "/etc/n8n/db-ca/ca.crt", "rejectUnauthorized": True}
    assert v["extraVolumes"][0]["secret"]["secretName"] == "rds-ca"
    assert v["extraVolumeMounts"][0]["mountPath"] == "/etc/n8n/db-ca"
    assert v["redis"]["tls"] is True and v["redis"]["healthCheck"] == {"enabled": True, "port": 5678}
    # Execution policy one to one.
    assert v["executions"]["concurrency"]["productionLimit"] == ex["executions"]["concurrency"]["productionLimit"]
    assert v["executions"]["timeout"] == ex["executions"]["timeout"]
    assert v["executions"]["pruning"] == ex["executions"]["pruning"]
    assert v["executions"]["data"] == ex["executions"]["data"]


def test_s3_with_static_keys_references_the_release_secret():
    topo = nt.Topology(database=nt.DatabaseRef(kind="external", host="h"), binary_data="s3")
    v = values.render(topo, values.ReleaseSpec(release="r", host="", s3_bucket="b", s3_region="auto",
                                               s3_host="minio.internal", s3_access_key_id="AK"), BARE)
    assert v["s3"]["auth"] == {"autoDetect": False, "accessKeyId": "AK",
                               "secretAccessKeySecret": {"name": "r-s3", "key": "secret-access-key"}}
    assert "serviceAccount" not in v


def test_values_extra_merges_last_and_deep():
    topo = nt.Topology(database=nt.DatabaseRef(kind="external", host="h"))
    extra = {"hpa": {"worker": {"enabled": True, "maxReplicas": 9}}, "queueMode": {"workerConcurrency": 42},
             "resources": {"main": {"limits": {"memory": "2Gi"}}}}
    v = values.render(topo, values.ReleaseSpec(release="r", host="", values_extra=extra), BARE)
    assert v["hpa"]["worker"]["maxReplicas"] == 9
    assert v["queueMode"] == {"enabled": False, "workerReplicaCount": 0, "workerConcurrency": 42}
    assert v["resources"]["main"]["limits"]["memory"] == "2Gi"


@pytest.mark.parametrize("topo, msg", [
    (nt.Topology(), "does not bundle Postgres"),
    (nt.Topology(mode="queue", workers=1, database=nt.DatabaseRef(kind="external", host="h"),
                 redis=nt.RedisRef(kind="private")), "does not bundle Redis"),
    (nt.Topology(mode="queue", workers=1, database=nt.DatabaseRef(kind="external", host="h")), "needs Redis"),
])
def test_shapes_the_chart_cannot_run_are_refused(topo, msg):
    with pytest.raises(ValueError, match=msg):
        values.render(topo, values.ReleaseSpec(release="r", host=""), BARE)


def test_rendered_values_carry_no_secret_values():
    v = values.render(QUEUE, values.ReleaseSpec(release="n8n", host="n8n.example.com"), NGINX)
    text = values.to_yaml(v)
    assert "$PG" not in text and "$RD" not in text and "N8N_ENCRYPTION_KEY" not in text
    assert "existingSecret: n8n-core" in text
    assert values.core_env(NGINX, values.ReleaseSpec(release="n8n", host="n8n.example.com")) == {
        "N8N_HOST": "n8n.example.com", "N8N_PORT": "5678", "N8N_PROTOCOL": "https"}
    assert values.protocol_for(BARE, values.ReleaseSpec(release="r", host="x")) == "http"


# ── chart schema (values.schema.json, vendored with the chart) ────────────────

CHART_SCHEMA = json.loads((GOLDEN / "values.schema.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("name,topo,spec,cluster", [
    ("standalone-sqlite", nt.Topology(mode="standalone", database=nt.DatabaseRef(kind="sqlite")),
     values.ReleaseSpec(release="s", host="", ingress=False, persistence_size="1Gi"), BARE),
    ("queue-no-webhook", nt.Topology(mode="queue", workers=1, webhook_processors=0,
                                     database=nt.DatabaseRef(kind="external", host="pg"),
                                     redis=nt.RedisRef(kind="external", host="r")),
     values.ReleaseSpec(release="q", host="q.n8n.example.com"), NGINX),
    ("queue-webhooks-nginx", QUEUE, values.ReleaseSpec(release="w", host="w.n8n.example.com"), NGINX),
    ("eks-rds-s3-irsa", nt.Topology(mode="queue", workers=2, webhook_processors=1, binary_data="s3",
                                    database=nt.DatabaseRef(kind="external", host="rds", ssl=True, password_ref="$PG"),
                                    redis=nt.RedisRef(kind="external", host="ec", tls=True, password_ref="$RD")),
     values.ReleaseSpec(release="e", host="e.example.com", s3_bucket="b", s3_region="us-east-1",
                        s3_role_arn="arn:aws:iam::1:role/x", db_ssl_ca_secret="rds-ca"), EKS),
    ("s3-static-keys", nt.Topology(mode="standalone", binary_data="s3",
                                   database=nt.DatabaseRef(kind="external", host="pg")),
     values.ReleaseSpec(release="k", host="k.n8n.example.com", s3_bucket="b", s3_region="r", s3_access_key_id="AK"),
     NGINX),
])
def test_rendered_values_satisfy_the_chart_schema(name, topo, spec, cluster):
    """helm validates values against the chart's JSON schema before installing; the
    kind job caught webhookProcessor.replicaCount: 0 (minimum 1). Validate every shape here."""
    import copy

    import jsonschema

    # helm validates the chart defaults with the release values coalesced over them.
    merged = values._merge(copy.deepcopy(CHART_VALUES), values.render(topo, spec, cluster))
    jsonschema.validate(merged, CHART_SCHEMA)
