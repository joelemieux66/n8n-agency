"""Cluster registry, kubeconfig sessions, and release Secret manifests (k8s_mgr)."""

from __future__ import annotations

import os
import stat
import sys

import pytest
import yaml

from backend import config as cfg
from backend import n8n_topology as nt
from backend.modules.k8s_mgr import clusters, k8s_secrets, kubeconfig, values


@pytest.fixture
def registry(tmp_path, monkeypatch):
    monkeypatch.setattr(clusters, "CLUSTERS_FILE", tmp_path / "clusters.json")
    return tmp_path


# ── registry ─────────────────────────────────────────────────────────────────


def test_add_update_archive_round_trip(registry):
    c = clusters.add_cluster({"name": "Lab k3s", "kubeconfig_ref": "$KUBE_LAB", "ingress_class": "traefik"})
    assert c.id == "lab-k3s" and c.auth == "kubeconfig" and c.namespace_prefix == "n8n-"
    assert [x.id for x in clusters.list_clusters()] == ["lab-k3s"]
    c2 = clusters.update_cluster("lab-k3s", {"cert_issuer": "le", "id": "ignored"})
    assert c2.cert_issuer == "le" and c2.id == "lab-k3s"
    assert clusters.archive_cluster("lab-k3s") and clusters.get_cluster("lab-k3s") is None
    assert clusters.list_clusters() == [] and clusters.list_clusters(include_archived=True)[0].archived
    assert not clusters.archive_cluster("lab-k3s")
    # A new cluster with the same name gets a distinct id (the archived one keeps its record).
    assert clusters.add_cluster({"name": "Lab k3s", "kubeconfig_ref": "$K"}).id != "lab-k3s"


@pytest.mark.parametrize("data, msg", [
    ({"name": "x", "kubeconfig_ref": "raw-text"}, "must be a \\$SECRET"),
    ({"name": "x"}, "kubeconfig_ref is required"),
    ({"name": "x", "auth": "aws-iam"}, "aws_region and aws_cluster_name"),
    ({"name": "x", "kubeconfig_ref": "$K", "auth": "gcp"}, "auth must be"),
    ({"name": "x", "kubeconfig_ref": "$K", "secrets": "vault"}, "secrets must be"),
])
def test_validation(registry, data, msg):
    with pytest.raises(ValueError, match=msg):
        clusters.add_cluster(data)


def test_public_record_has_refs_not_values(registry):
    c = clusters.add_cluster({"name": "eks", "auth": "aws-iam", "aws_region": "us-east-1", "aws_cluster_name": "p",
                              "aws_access_key_ref": "$AWS_EKS_ID", "aws_secret_key_ref": "$AWS_EKS_KEY"})
    pub = c.public()
    assert pub["aws_access_key_ref"] == "$AWS_EKS_ID" and "kubeconfig" not in str(pub.values())
    assert clusters.namespace_for(c, "client-a") == "n8n-client-a"
    assert clusters.default_host(clusters.Cluster(id="x", name="x", host_suffix=".n8n.io"), "a") == "a.n8n.io"


# ── kubeconfig session ──────────────────────────────────────────────────────


def test_session_writes_a_private_file_and_removes_it(tmp_data_dir, monkeypatch):
    cfg.set_secret("KUBE_LAB", "apiVersion: v1\nkind: Config\nclusters: []\ncontexts: []\ncurrent-context: lab\n")
    monkeypatch.setenv("AGD_ADMIN_TOKEN", "should-not-leak")
    c = clusters.Cluster(id="lab", name="lab", kubeconfig_ref="$KUBE_LAB", context="lab")
    with kubeconfig.session(c) as sess:
        assert os.path.exists(sess.kubeconfig_path)
        assert open(sess.kubeconfig_path, encoding="utf-8").read().startswith("apiVersion: v1")
        if sys.platform != "win32":
            assert stat.S_IMODE(os.stat(sess.kubeconfig_path).st_mode) == 0o600
        assert sess.env["KUBECONFIG"] == sess.kubeconfig_path
        assert "AGD_ADMIN_TOKEN" not in sess.env and "PATH" in sess.env
        assert sess.kube_args() == ["--kubeconfig", sess.kubeconfig_path, "--context", "lab"]
        assert sess.helm_args() == ["--kubeconfig", sess.kubeconfig_path, "--kube-context", "lab"]
        path = sess.kubeconfig_path
    assert not os.path.exists(path)


def test_session_for_eks_generates_the_exec_plugin_config(tmp_data_dir):
    cfg.set_secret("AWS_EKS_ID", "AKIA")
    cfg.set_secret("AWS_EKS_KEY", "sekrit")
    c = clusters.Cluster(id="eks", name="eks", auth="aws-iam", aws_region="eu-west-1", aws_cluster_name="prod",
                         aws_access_key_ref="$AWS_EKS_ID", aws_secret_key_ref="$AWS_EKS_KEY",
                         extra={"eks_endpoint": "https://abc.eks.amazonaws.com", "eks_ca_data": "Q0E="})
    with kubeconfig.session(c) as sess:
        doc = yaml.safe_load(open(sess.kubeconfig_path, encoding="utf-8"))
        exec_ = doc["users"][0]["user"]["exec"]
        assert exec_["command"] == "aws" and exec_["args"][:4] == ["eks", "get-token", "--cluster-name", "prod"]
        assert "--region" in exec_["args"] and doc["clusters"][0]["cluster"]["server"].startswith("https://abc")
        assert sess.env["AWS_ACCESS_KEY_ID"] == "AKIA" and sess.env["AWS_SECRET_ACCESS_KEY"] == "sekrit"
        assert sess.env["AWS_REGION"] == "eu-west-1"


def test_session_refuses_an_unresolved_ref(tmp_data_dir):
    c = clusters.Cluster(id="x", name="x", kubeconfig_ref="$NOPE")
    with pytest.raises(ValueError, match="did not resolve"):
        with kubeconfig.session(c):
            pass


def test_describe_kubeconfig():
    d = kubeconfig.describe_kubeconfig("apiVersion: v1\nclusters: []\ncontexts:\n- name: a\n- name: b\n"
                                       "current-context: b\nusers:\n- name: u\n  user:\n    exec: {command: aws}\n")
    assert d == {"valid": True, "contexts": ["a", "b"], "current_context": "b", "exec_plugin": True}
    assert kubeconfig.describe_kubeconfig("::not yaml")["valid"] is False


# ── secrets ──────────────────────────────────────────────────────────────────


def test_manifests_resolve_refs_and_never_carry_them(tmp_data_dir):
    cfg.set_secret("N8N_K8S_ENC", "the-key")
    cfg.set_secret("N8N_K8S_TOK", "the-token")
    cfg.set_secret("PG", "pg-pw")
    cfg.set_secret("RD", "rd-pw")
    topo = nt.Topology(mode="queue", workers=1,
                       database=nt.DatabaseRef(kind="external", host="h", password_ref="$PG"),
                       redis=nt.RedisRef(kind="external", host="r", password_ref="$RD"))
    cluster = clusters.Cluster(id="lab", name="lab", kubeconfig_ref="$K", cert_issuer="le")
    spec = values.ReleaseSpec(release="n8n", host="n8n.example.com")
    ms = k8s_secrets.manifests(topo, spec, cluster, "n8n-n8n",
                               {"encryption_key": "$N8N_K8S_ENC", "runners_token": "$N8N_K8S_TOK"})
    by = {m["metadata"]["name"]: m for m in ms}
    assert list(by) == ["n8n-core", "n8n-runners", "n8n-db", "n8n-redis"]
    assert by["n8n-core"]["stringData"] == {"N8N_HOST": "n8n.example.com", "N8N_PORT": "5678", "N8N_PROTOCOL": "https",
                                            "N8N_ENCRYPTION_KEY": "the-key"}
    assert by["n8n-runners"]["stringData"] == {"auth-token": "the-token"}
    assert by["n8n-db"]["stringData"] == {"password": "pg-pw"}
    assert by["n8n-redis"]["stringData"] == {"password": "rd-pw"}
    assert all(m["metadata"]["namespace"] == "n8n-n8n" for m in ms)
    assert "$" not in yaml.safe_dump_all(ms)
    assert k8s_secrets.redact(by["n8n-db"])["stringData"] == {"password": "***"}


def test_manifests_refuse_unresolved_refs(tmp_data_dir):
    topo = nt.Topology(database=nt.DatabaseRef(kind="external", host="h", password_ref="$MISSING"))
    with pytest.raises(ValueError, match="encryption key"):
        k8s_secrets.manifests(topo, values.ReleaseSpec(release="r", host=""), clusters.Cluster(id="c", name="c"),
                              "ns", {"encryption_key": "$NOPE"})
    cfg.set_secret("E", "k")
    cfg.set_secret("T", "t")
    with pytest.raises(ValueError, match="database password"):
        k8s_secrets.manifests(topo, values.ReleaseSpec(release="r", host=""), clusters.Cluster(id="c", name="c"),
                              "ns", {"encryption_key": "$E", "runners_token": "$T"})


def test_core_env_disables_the_secure_cookie_only_over_http():
    from backend.modules.k8s_mgr import values
    from backend.modules.k8s_mgr.clusters import Cluster

    plain = Cluster(id="lab", name="lab", kubeconfig_ref="$K", ingress_class="traefik")
    tls = Cluster(id="tls", name="tls", kubeconfig_ref="$K", ingress_class="nginx", cert_issuer="le")
    spec = values.ReleaseSpec(release="r", host="r.example.com")
    topo = nt.Topology(mode="standalone", database=nt.DatabaseRef(kind="sqlite"))
    assert values.core_env(plain, spec)["N8N_PROTOCOL"] == "http"
    telemetry_off = [{"name": "N8N_DIAGNOSTICS_ENABLED", "value": "false"},
                     {"name": "N8N_VERSION_NOTIFICATIONS_ENABLED", "value": "false"}]
    assert values.render(topo, spec, plain)["config"]["extraEnv"] == [
        {"name": "N8N_SECURE_COOKIE", "value": "false"}, *telemetry_off]
    assert values.core_env(tls, spec)["N8N_PROTOCOL"] == "https"
    assert values.render(topo, spec, tls)["config"]["extraEnv"] == telemetry_off
    allowed = values.ReleaseSpec(release="r", host="r.example.com", n8n_telemetry=True)
    assert values.render(topo, allowed, tls)["config"]["extraEnv"] == []
