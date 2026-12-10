"""Assistant sidecars on Kubernetes (k8s_mgr/sandbox_values.py, sandbox_tls.py and the
deployer steps): the sandbox service as a sibling Helm release of the upstream chart
(keys checked against tests/golden/sandbox-chart/values-keys.txt, chart 0.8.2) and
SearXNG as plain manifests."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.x509.oid import ExtendedKeyUsageOID

from backend import config as cfg
from backend import n8n_topology as nt
from backend.modules.docker_mgr import deployer as docker_deployer
from backend.modules.k8s_mgr import adopt, deployer, helm, k8s_secrets, sandbox_tls, sandbox_values, values
from backend.modules.k8s_mgr.clusters import Cluster

CHART_KEYS = set(
    (Path(__file__).parent / "golden" / "sandbox-chart" / "values-keys.txt").read_text(encoding="utf-8").split()
)
LAB = Cluster(id="lab", name="lab", kubeconfig_ref="$KUBE_LAB", ingress_class="nginx", storage_class="longhorn")
BUNDLED = nt.AssistantRef(kind="n8n-sandbox", runners=2, version="1.6.0", api_key_ref="$K", web_search="searxng")
SQLITE = nt.DatabaseRef(kind="sqlite")


def _paths(d, prefix=""):
    out = set()
    for k, v in d.items():
        p = f"{prefix}.{k}" if prefix else k
        out.add(p)
        if isinstance(v, dict) and k not in ("commonLabels",):
            out |= _paths(v, p)
    return out


# Honoured by the chart's fullname helper but not listed in its values.yaml.
KNOWN_EXTRA = {"fullnameOverride"}


def test_sandbox_values_use_only_keys_the_chart_knows():
    for isolation in sandbox_values.SANDBOX_ISOLATIONS:
        v = sandbox_values.render_sandbox(BUNDLED, "client-a", LAB, isolation=isolation)
        unknown = _paths(v) - CHART_KEYS - KNOWN_EXTRA
        assert not unknown, unknown


def test_sandbox_values_pin_names_images_and_secrets():
    v = sandbox_values.render_sandbox(BUNDLED, "client-a", LAB)
    assert v["fullnameOverride"] == "client-a-sandbox"
    assert v["auth"] == {"existingSecret": "client-a-sandbox-auth"}
    assert v["tls"]["mode"] == "existingSecret"
    assert v["tls"]["certificates"]["runnerControlServer"]["secretName"] == "client-a-sandbox-tls-runner-control"
    assert v["api"]["image"]["tag"] == v["runner"]["image"]["tag"] == v["runner"]["sandboxImage"]["tag"] == "1.6.0"
    assert v["runner"]["replicaCount"] == 2 and v["runner"]["isolation"] == "privileged"
    assert v["runner"]["acknowledgePrivileged"] is True
    assert v["api"]["persistence"]["storageClass"] == "longhorn"
    assert v["dataPlane"] == {"mode": "in-cluster"}
    sysbox = sandbox_values.render_sandbox(BUNDLED, "client-a", LAB, isolation="sysbox")
    assert sysbox["runner"]["acknowledgePrivileged"] is False
    assert "$" not in json.dumps(v) and "K" != v["auth"]["existingSecret"]
    with pytest.raises(ValueError, match="isolation"):
        sandbox_values.render_sandbox(BUNDLED, "client-a", LAB, isolation="gvisor")
    with pytest.raises(ValueError, match="n8n-sandbox"):
        sandbox_values.render_sandbox(nt.AssistantRef(kind="external", service_url="http://x"), "r", LAB)


def test_n8n_values_point_at_the_sibling_services():
    topo = nt.Topology(database=SQLITE, assistant=BUNDLED)
    v = values.render(topo, values.ReleaseSpec(release="client-a", host=""), LAB)
    env = {e["name"]: e for e in v["config"]["extraEnv"]}
    assert env["N8N_SANDBOX_SERVICE_URL"]["value"] == "http://client-a-sandbox-api:8080"
    assert env["N8N_INSTANCE_AI_SEARXNG_URL"]["value"] == "http://client-a-searxng:8080"
    assert env["N8N_SANDBOX_SERVICE_API_KEY"]["valueFrom"]["secretKeyRef"] == {"name": "client-a-assistant",
                                                                                "key": "sandbox-api-key"}
    # Docker keeps the alias addresses.
    docker_env = dict(x.partition("=")[::2] for x in nt.assistant_env(BUNDLED, nt.EnvContext()))
    assert docker_env["N8N_SANDBOX_SERVICE_URL"] == nt.SANDBOX_SERVICE_URL
    assert docker_env["N8N_INSTANCE_AI_SEARXNG_URL"] == nt.SEARXNG_URL


def test_tls_secrets_carry_the_chart_sans_and_one_ca():
    secrets = sandbox_tls.tls_secrets("client-a", "n8n-client-a")
    assert [s["metadata"]["name"] for s in secrets] == [
        "client-a-sandbox-tls-api-registration", "client-a-sandbox-tls-api-control-client",
        "client-a-sandbox-tls-runner-registration", "client-a-sandbox-tls-runner-control"]
    cas = {s["stringData"]["ca.crt"] for s in secrets}
    assert len(cas) == 1 and all(s["type"] == "kubernetes.io/tls" for s in secrets)
    ca = x509.load_pem_x509_certificate(cas.pop().encode())
    assert ca.extensions.get_extension_for_class(x509.BasicConstraints).value.ca is True

    def cert(i):
        return x509.load_pem_x509_certificate(secrets[i]["stringData"]["tls.crt"].encode())

    api = cert(0)
    sans = api.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(x509.DNSName)
    assert sans == ["client-a-sandbox-api", "client-a-sandbox-api.n8n-client-a",
                    "client-a-sandbox-api.n8n-client-a.svc", "client-a-sandbox-api.n8n-client-a.svc.cluster.local"]
    assert api.issuer == ca.subject
    eku = api.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    assert ExtendedKeyUsageOID.SERVER_AUTH in eku
    client = cert(1)
    assert ExtendedKeyUsageOID.CLIENT_AUTH in client.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    assert client.subject.rfc4514_string() == "CN=client-a-sandbox-api-control-client"
    runner = cert(3)
    r_sans = runner.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(
        x509.DNSName)
    assert "*.client-a-sandbox-privileged-runner.n8n-client-a.svc.cluster.local" in r_sans
    sysbox = sandbox_tls.tls_secrets("client-a", "ns", isolation="sysbox")
    runner_s = x509.load_pem_x509_certificate(sysbox[3]["stringData"]["tls.crt"].encode())
    assert runner_s.subject.rfc4514_string() == "CN=client-a-sandbox-sysbox-runner"


def test_searxng_manifests_enable_json_and_take_the_secret_by_ref():
    ms = sandbox_values.searxng_manifests("client-a", "n8n-client-a", version="2026.10.2-19ffbcd30")
    assert [(m["kind"], m["metadata"]["name"]) for m in ms] == [
        ("ConfigMap", "client-a-searxng-settings"), ("Deployment", "client-a-searxng"), ("Service", "client-a-searxng")]
    assert "json" in ms[0]["data"]["settings.yml"]
    c = ms[1]["spec"]["template"]["spec"]["containers"][0]
    assert c["image"] == "searxng/searxng:2026.10.2-19ffbcd30"
    env = {e["name"]: e for e in c["env"]}
    assert env["SEARXNG_SECRET"]["valueFrom"]["secretKeyRef"] == {"name": "client-a-searxng", "key": "secret"}
    assert env["SEARXNG_BASE_URL"]["value"] == "http://client-a-searxng:8080/"
    assert c["readinessProbe"]["httpGet"]["path"] == "/healthz"
    assert ms[1]["metadata"]["labels"]["app.kubernetes.io/component"] == "searxng"
    assert ms[2]["spec"]["ports"][0]["port"] == 8080


def test_secret_builders_resolve_refs_and_name_the_chart_keys(tmp_data_dir):
    cfg.set_secret("SBX_API", "api-value")
    cfg.set_secret("SBX_REG", "reg-value")
    cfg.set_secret("SBX_RUN", "run-value")
    cfg.set_secret("SX", "sx-value")
    auth = k8s_secrets.sandbox_auth_secret("client-a", "ns", {
        "sandbox_api_key": "$SBX_API", "sandbox_runner_registration_token": "$SBX_REG",
        "sandbox_runner_api_key": "$SBX_RUN"})
    assert auth["metadata"]["name"] == "client-a-sandbox-auth"
    assert auth["stringData"] == {"api-keys": "api-value", "runner-registration-token": "reg-value",
                                  "runner-api-key": "run-value", "runner-api-keys": "run-value"}
    sx = k8s_secrets.searxng_secret("client-a", "ns", "$SX")
    assert sx["metadata"]["name"] == "client-a-searxng" and sx["stringData"] == {"secret": "sx-value"}
    with pytest.raises(ValueError, match="did not resolve"):
        k8s_secrets.searxng_secret("client-a", "ns", "$MISSING")


def test_auto_secret_keys_follow_the_assistant_form():
    assert deployer.auto_secret_keys({}) == ["runners_auth_token", "encryption_key"]
    keys = deployer.auto_secret_keys({"ai_assistant": "n8n-sandbox", "web_search": "searxng"})
    assert keys[2:] == ["sandbox_api_key", "sandbox_runner_registration_token", "sandbox_runner_api_key",
                        "searxng_secret"]


def test_plan_lists_the_sidecars_without_secret_values():
    fields = {"instance_name": "client-a", "database": "sqlite", "ai_assistant": "n8n-sandbox",
              "sandbox_runners": 1, "web_search": "searxng", "sandbox_isolation": "sysbox"}
    p = deployer.plan(LAB, fields)
    assert p["sidecars"]["sandbox"]["release"] == "client-a-sbx"
    assert p["sidecars"]["sandbox"]["isolation"] == "sysbox" and p["sidecars"]["sandbox"]["namespace_labels"] == {}
    assert p["sidecars"]["searxng"]["manifests"] == ["ConfigMap/client-a-searxng-settings",
                                                     "Deployment/client-a-searxng", "Service/client-a-searxng"]
    assert "client-a-sandbox-auth" in p["secrets"] and "client-a-searxng" in p["secrets"]
    assert "client-a-sandbox-tls-runner-control" in p["secrets"]
    assert p["topology"]["assistant"]["kind"] == "n8n-sandbox"


def test_adopt_recovers_the_assistant_from_extra_env_and_the_siblings():
    topo = nt.Topology(database=SQLITE, assistant=BUNDLED)
    rendered = values.render(topo, values.ReleaseSpec(release="client-a", host=""), LAB)
    plain = adopt.topology_from_values(rendered)
    assert plain.assistant.kind == "external" and plain.assistant.service_url == "http://client-a-sandbox-api:8080"
    assert plain.assistant.web_search == "searxng-external"
    rows = [{"name": "client-a", "chart": "n8n-1.11.0"},
            {"name": "client-a-sbx", "chart": "n8n-sandbox-service-0.8.2", "app_version": "1.6.0"}]
    work = {"deployments": [
        {"name": "client-a-sandbox-api", "role": "sandbox-api", "ready": 1, "desired": 1, "kind": "Deployment"},
        {"name": "client-a-sandbox-privileged-runner", "role": "sandbox-runner", "ready": 2, "desired": 2,
         "kind": "StatefulSet", "image": "n8nio/n8n-sandbox-service-runner-dind:1.6.0"},
        {"name": "client-a-searxng", "role": "searxng", "ready": 1, "desired": 1, "kind": "Deployment",
         "image": "searxng/searxng:2026.10.2-19ffbcd30"}]}
    side = adopt.sidecars_of("client-a", rows, work)
    assert side["sandbox"]["version"] == "1.6.0" and side["sandbox"]["runners"] == 2
    assert side["sandbox"]["isolation"] == "privileged" and side["searxng"]["version"] == "2026.10.2-19ffbcd30"
    full = adopt.topology_from_values(rendered, sandbox_version=side["sandbox"]["version"],
                                      searxng_version=side["searxng"]["version"])
    assert full.assistant.kind == "n8n-sandbox" and full.assistant.version == "1.6.0"
    assert full.assistant.web_search == "searxng" and full.assistant.searxng_version == "2026.10.2-19ffbcd30"


def test_adopt_keeps_the_minted_sandbox_key_ref_when_the_store_has_it(tmp_data_dir):
    assert adopt.minted_ref(LAB, "client-a", "sandbox_api_key") == ""
    cfg.set_secret("N8N_K8S_LAB_CLIENT_A_SANDBOX_API_KEY", "k")
    assert adopt.minted_ref(LAB, "client-a", "sandbox_api_key") == "$N8N_K8S_LAB_CLIENT_A_SANDBOX_API_KEY"


@pytest.mark.usefixtures("install_admin_client")
async def test_adopt_route_restores_the_sandbox_key_ref(client, k8s_env, monkeypatch):
    await client.post("/api/k8s/clusters", json={"name": "Lab", "kubeconfig_ref": "$KUBE_LAB"})
    rendered = values.render(nt.Topology(database=SQLITE, assistant=BUNDLED),
                             values.ReleaseSpec(release="client-a", host=""), LAB)
    cfg.set_secret("N8N_K8S_LAB_CLIENT_A_SANDBOX_API_KEY", "k")

    async def lst(sess, namespace=""):
        return [{"name": "client-a", "chart": "n8n-1.11.0", "revision": 2, "app_version": "2.35.5"},
                {"name": "client-a-sbx", "chart": "n8n-sandbox-service-0.8.2", "app_version": "1.6.0"}]

    async def get_values(sess, release, namespace, all=True):
        return rendered

    async def work(sess, ns):
        return {"deployments": [
            {"name": "client-a-sandbox-privileged-runner", "role": "sandbox-runner", "ready": 1, "desired": 1,
             "kind": "StatefulSet", "image": "n8nio/n8n-sandbox-service-runner-dind:1.6.0"}], "pods": [], "hosts": []}

    monkeypatch.setattr(helm, "list_releases", lst)
    monkeypatch.setattr(helm, "get_values", get_values)
    monkeypatch.setattr(helm, "workloads", work)
    r = await client.post("/api/k8s/clusters/lab/releases/client-a/adopt", json={})
    assert r.status_code == 200, r.text
    a = r.json()["topology"]["assistant"]
    assert a["kind"] == "n8n-sandbox" and a["api_key_ref"] == "$N8N_K8S_LAB_CLIENT_A_SANDBOX_API_KEY"
    rec = deployer.load_release_record("lab", "client-a")
    assert rec["topology"]["assistant"]["api_key_ref"] == "$N8N_K8S_LAB_CLIENT_A_SANDBOX_API_KEY"
    assert rec["sandbox"]["release"] == "client-a-sbx"


def test_probe_pod_spec_keeps_secrets_in_secret_key_refs():
    spec = sandbox_values.probe_pod_spec("probe", script="echo hi", env=[
        {"name": "SANDBOX_API_KEY", "valueFrom": {"secretKeyRef": {"name": "a-sandbox-auth", "key": "api-keys"}}}])
    c = spec["spec"]["containers"][0]
    assert c["command"] == ["/bin/sh", "-c", "echo hi"] and spec["spec"]["restartPolicy"] == "Never"
    assert c["image"] == sandbox_values.PROBE_IMAGE


# ── deploy and uninstall with the driver stubbed ─────────────────────────────


@pytest.fixture
def k8s_env(tmp_data_dir, tmp_path, monkeypatch):
    from backend.modules.k8s_mgr import clusters

    monkeypatch.setattr(clusters, "CLUSTERS_FILE", tmp_path / "clusters.json")
    monkeypatch.setattr(deployer, "RELEASES_DIR", tmp_path / "k8s")
    monkeypatch.setattr(docker_deployer.template_state, "STATE_DIR", tmp_path / "template_state")
    cfg.set_secret("KUBE_LAB", "apiVersion: v1\nkind: Config\nclusters: []\n")

    async def tools():
        return {"helm": {"available": True, "version": "v3.16"}, "kubectl": {"available": True, "version": "v1.31"},
                "aws": {"available": False}}

    monkeypatch.setattr(helm, "tool_versions", tools)
    return tmp_path


async def _fast_sleep(_s):
    return None


async def _events(client, deploy_id):
    events = []
    async with client.stream("GET", f"/api/containers/deploy/{deploy_id}/progress") as resp:
        async for line in resp.aiter_lines():
            if line.startswith("data:"):
                ev = json.loads(line[5:])
                if ev is None:
                    break
                events.append(ev)
    return events


@pytest.mark.usefixtures("install_admin_client")
async def test_deploy_runs_the_sidecars_before_the_chart_and_probes_after(client, k8s_env, monkeypatch):
    await client.post("/api/k8s/clusters", json={"name": "Lab", "kubeconfig_ref": "$KUBE_LAB",
                                                 "ingress_class": "nginx"})
    applied, helm_calls, log, pods, labels = [], [], [], [], []

    async def fake_apply(sess, manifests, step=None):
        applied.extend(manifests)
        log.append(("apply", [m["metadata"]["name"] for m in manifests]))

    async def fake_ns(sess, ns, step=None):
        pass

    async def fake_label(sess, ns, lbls, step=None):
        labels.append((ns, lbls))

    async def fake_exists(sess, name, ns):
        return False

    async def fake_upgrade(sess, release, namespace, chart, version, values_path, step=None, wait=True):
        helm_calls.append((release, namespace, chart, version, open(values_path, encoding="utf-8").read()))
        log.append(("helm", release))
        return "ok"

    async def fake_rollout(sess, kind, name, ns, step=None, timeout="5m"):
        log.append(("rollout", name))
        return "ok"

    async def fake_workloads(sess, namespace):
        return {"deployments": [{"name": "client-a-n8n", "ready": 1, "desired": 1, "role": "main"}], "pods": [],
                "hosts": []}

    async def fake_run_pod(sess, name, ns, overrides, step=None, timeout_s=180):
        pods.append(overrides)
        log.append(("pod", name.rsplit("-", 1)[0]))
        if "searxng" in name:
            return '{"results":[{"engine":"duckduckgo"}],"unresponsive_engines":[]}\nAGD_SEARCH http=200 s=0.4\n'
        return ("AGD_CREATE http=201 s=0.2\n"
                '{"type":"stdout","data":"agd-probe-ok\\n"}\n'
                '{"type":"exit","exit_code":0,"success":true,"execution_time_ms":9}\n'
                "AGD_EXEC http=200 s=0.3\nAGD_DELETE http=204\n")

    monkeypatch.setattr(helm, "apply_manifests", fake_apply)
    monkeypatch.setattr(helm, "ensure_namespace", fake_ns)
    monkeypatch.setattr(helm, "label_namespace", fake_label)
    monkeypatch.setattr(helm, "secret_exists", fake_exists)
    monkeypatch.setattr(helm, "upgrade_install", fake_upgrade)
    monkeypatch.setattr(helm, "rollout_status", fake_rollout)
    monkeypatch.setattr(helm, "workloads", fake_workloads)
    monkeypatch.setattr(helm, "run_pod", fake_run_pod)
    monkeypatch.setattr(asyncio, "sleep", _fast_sleep)
    monkeypatch.setattr(docker_deployer, "release", lambda _id: None)

    fields = {"instance_name": "client-a", "username": "admin", "password": "hunter2hunter2", "database": "sqlite",
              "n8n_version": "2.36.5", "ai_assistant": "n8n-sandbox", "sandbox_runners": 1, "web_search": "searxng"}
    r = await client.post("/api/k8s/deploy", json={"cluster_id": "lab", "fields": fields})
    assert r.status_code == 200, r.text
    events = await _events(client, r.json()["deploy_id"])
    done = events[-1]
    assert done["event"] == "done", events[-1]
    assert done["probes"]["sandbox"]["ok"] is True and done["probes"]["searxng"]["ok"] is True
    assert done["sidecars"]["sandbox"]["release"] == "client-a-sbx"
    assert done["topology"]["assistant"]["kind"] == "n8n-sandbox"

    # Order: n8n secrets, PSA label + sandbox secrets + sandbox chart, SearXNG, n8n chart, probes.
    kinds = [k for k, _ in log]
    assert kinds == ["apply", "apply", "apply", "helm", "apply", "apply", "rollout", "helm", "pod", "pod"]
    assert [v for k, v in log if k == "helm"] == ["client-a-sbx", "client-a"]
    assert labels == [("n8n-client-a", {"pod-security.kubernetes.io/enforce": "privileged"})]
    names = [m["metadata"]["name"] for m in applied]
    assert names[0] == "client-a-core" and "client-a-assistant" in names[:3]
    assert "client-a-sandbox-auth" in names and "client-a-sandbox-tls-runner-control" in names
    assert "client-a-searxng" in names and "client-a-searxng-settings" in names
    auth = next(m for m in applied if m["metadata"]["name"] == "client-a-sandbox-auth")["stringData"]
    assistant = next(m for m in applied if m["metadata"]["name"] == "client-a-assistant")["stringData"]
    # The key n8n presents is the key the sandbox API accepts.
    assert auth["api-keys"] == assistant["sandbox-api-key"] and not auth["api-keys"].startswith("$")
    assert cfg.has_secret("N8N_K8S_LAB_CLIENT_A_SANDBOX_API_KEY")
    assert cfg.has_secret("N8N_K8S_LAB_CLIENT_A_SEARXNG_SECRET")

    sbx = next(c for c in helm_calls if c[0] == "client-a-sbx")
    assert sbx[2].startswith("oci://ghcr.io/n8n-io/n8n-sandbox-service") and sbx[3] == "0.8.2"
    assert "fullnameOverride: client-a-sandbox" in sbx[4] and auth["api-keys"] not in sbx[4]
    n8n = next(c for c in helm_calls if c[0] == "client-a")
    assert "http://client-a-sandbox-api:8080" in n8n[4] and "http://client-a-searxng:8080" in n8n[4]

    # Probe pods take the API key by secretKeyRef, never inline.
    sandbox_pod = pods[0]["spec"]["containers"][0]
    key_env = next(e for e in sandbox_pod["env"] if e["name"] == "SANDBOX_API_KEY")
    assert key_env == {"name": "SANDBOX_API_KEY",
                       "valueFrom": {"secretKeyRef": {"name": "client-a-sandbox-auth", "key": "api-keys"}}}
    assert auth["api-keys"] not in json.dumps(pods)

    rec = deployer.load_release_record("lab", "client-a")
    assert rec["sandbox"]["release"] == "client-a-sbx" and rec["searxng"]["name"] == "client-a-searxng"
    assert "values" not in rec["sandbox"] and rec["spec"]["sandbox_isolation"] == "privileged"


@pytest.mark.usefixtures("install_admin_client")
async def test_uninstall_cascades_to_the_sidecars_but_keeps_secrets(client, k8s_env, monkeypatch):
    await client.post("/api/k8s/clusters", json={"name": "Lab", "kubeconfig_ref": "$KUBE_LAB"})
    (k8s_env / "k8s" / "lab" / "client-a").mkdir(parents=True)
    (k8s_env / "k8s" / "lab" / "client-a" / "release.json").write_text(json.dumps({
        "namespace": "n8n-client-a", "sandbox": {"release": "client-a-sbx"}, "searxng": {"name": "client-a-searxng"}}))
    calls = []

    async def fake_uninstall(sess, release, ns, step=None):
        calls.append(("uninstall", release))
        return "ok"

    async def fake_list(sess, namespace=""):
        return [{"name": "client-a"}, {"name": "client-a-sbx", "chart": "n8n-sandbox-service-0.8.2"}]

    async def fake_delete(sess, kinds, selector, ns, step=None):
        calls.append(("delete", kinds, selector))
        return "ok"

    monkeypatch.setattr(helm, "uninstall", fake_uninstall)
    monkeypatch.setattr(helm, "list_releases", fake_list)
    monkeypatch.setattr(helm, "delete_by_label", fake_delete)
    monkeypatch.setattr(asyncio, "sleep", _fast_sleep)
    monkeypatch.setattr(docker_deployer, "release", lambda _id: None)

    r = await client.delete("/api/k8s/clusters/lab/releases/client-a")
    assert r.status_code == 200, r.text
    events = await _events(client, r.json()["deploy_id"])
    assert events[-1]["event"] == "done", events[-1]
    assert calls == [("uninstall", "client-a"), ("uninstall", "client-a-sbx"),
                     ("delete", "deployment,service,configmap",
                      "ageniusdesk.io/release=client-a,app.kubernetes.io/component=searxng")]
