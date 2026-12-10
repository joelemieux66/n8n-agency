"""Real-cluster check for the Kubernetes deploy target.

Skipped unless AGD_TEST_KUBECONFIG points at a kubeconfig (CI creates a kind
cluster; locally, k3s on the lab). Deploys the chart's standalone shape
(sqlite, no ingress), waits for the main pod, then uninstalls.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil

import pytest

from backend import config as cfg
from backend.modules.docker_mgr import deployer as docker_deployer
from backend.modules.k8s_mgr import clusters, deployer, helm, kubeconfig

KUBECONFIG = os.environ.get("AGD_TEST_KUBECONFIG", "")
pytestmark = pytest.mark.skipif(
    not KUBECONFIG or not shutil.which("helm") or not shutil.which("kubectl"),
    reason="needs AGD_TEST_KUBECONFIG plus helm and kubectl on PATH",
)


@pytest.fixture
def k8s_env(tmp_data_dir, tmp_path, monkeypatch):
    monkeypatch.setattr(clusters, "CLUSTERS_FILE", tmp_path / "clusters.json")
    monkeypatch.setattr(deployer, "RELEASES_DIR", tmp_path / "k8s")
    monkeypatch.setattr(docker_deployer.template_state, "STATE_DIR", tmp_path / "template_state")
    cfg.set_secret("KUBE_TEST", open(KUBECONFIG, encoding="utf-8").read())
    return clusters.add_cluster({"name": "ci", "kubeconfig_ref": "$KUBE_TEST", "namespace_prefix": "agd-it-"})


async def _drain(client, deploy_id):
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
async def test_standalone_release_round_trip(client, k8s_env):
    c = k8s_env
    with kubeconfig.session(c) as sess:
        info = await helm.cluster_info(sess)
        assert info["nodes"] >= 1
    fields = {"instance_name": "it-standalone", "host": "", "username": "admin", "password": "hunter2hunter2",
              "timezone": "UTC", "n8n_version": "stable", "database": "sqlite", "workers": 0,
              "persistence_size": "1Gi"}
    r = await client.post("/api/k8s/deploy", json={"cluster_id": c.id, "fields": fields})
    assert r.status_code == 200, r.text
    events = await _drain(client, r.json()["deploy_id"])
    assert events and events[-1]["event"] == "done", events[-3:]
    assert events[-1]["namespace"] == "agd-it-it-standalone"

    status = (await client.get(f"/api/k8s/clusters/{c.id}/releases/it-standalone")).json()
    assert status["history"] and status["history"][-1]["status"] == "deployed"
    assert any(d["role"] == "main" and d["ready"] >= 1 for d in status["deployments"])

    r = await client.delete(f"/api/k8s/clusters/{c.id}/releases/it-standalone")
    events = await _drain(client, r.json()["deploy_id"])
    assert events[-1]["event"] == "done" and events[-1]["action"] == "uninstall"
    await asyncio.sleep(0)
