"""Assistant sidecars on Kubernetes: the n8n sandbox service as a sibling Helm
release (upstream chart n8n-io/n8n-sandbox-service) and SearXNG as plain
manifests, both in the n8n release's namespace.

Spec: docs/specs/2026-10-03-n8n-ai-assistant-sandbox.md, section 4.10.
`render_sandbox` and `searxng_manifests` are pure and secret-free: credentials
are referenced by Secret name, and `k8s_secrets.py` creates them at deploy time.
"""

from __future__ import annotations

from typing import Any

from backend import n8n_topology as nt
from backend.modules.docker_mgr.sandbox_probe import PROBE_IMAGE
from backend.modules.docker_mgr.templates import SEARXNG_IMAGE, SEARXNG_SETTINGS

from .clusters import Cluster

SANDBOX_CHART_REPO = "oci://ghcr.io/n8n-io/n8n-sandbox-service/n8n-sandbox-service"
SANDBOX_CHART_VERSION = "0.8.2"           # appVersion 1.6.0; the images follow nt.SANDBOX_SERVICE_VERSION
SANDBOX_ISOLATIONS = ("privileged", "sysbox")

LABELS_MANAGED = {"app.kubernetes.io/managed-by": "ageniusdesk"}


def sandbox_release(release: str) -> str:
    """Helm release name of the sibling sandbox service."""
    return f"{release}-sbx"


def sandbox_names(release: str, isolation: str = "privileged") -> dict[str, str]:
    """Resource names the chart renders for `fullnameOverride=<release>-sandbox`.
    The API Service name is what n8n dials; the runner name is a certificate SAN."""
    full = f"{release}-sandbox"
    runner = f"{full}-privileged-runner" if isolation == "privileged" else f"{full}-sysbox-runner"
    return {
        "fullname": full,
        "api": f"{full}-api",
        "runner": runner,
        "auth_secret": f"{full}-auth",
        "tls_api_registration": f"{full}-tls-api-registration",
        "tls_api_control_client": f"{full}-tls-api-control-client",
        "tls_runner_registration": f"{full}-tls-runner-registration",
        "tls_runner_control": f"{full}-tls-runner-control",
    }


def sandbox_service_url(release: str) -> str:
    """In-namespace address of the sandbox API, as n8n reaches it."""
    return f"http://{sandbox_names(release)['api']}:8080"


def searxng_name(release: str) -> str:
    return f"{release}-searxng"


def searxng_url(release: str) -> str:
    return f"http://{searxng_name(release)}:8080"


def searxng_secret_name(release: str) -> str:
    return f"{release}-searxng"


def env_context(topology: nt.Topology, release: str) -> nt.EnvContext:
    """The addresses `assistant_env` uses when the sidecars are sibling releases."""
    a = topology.assistant
    return nt.EnvContext(
        sandbox_service_url=sandbox_service_url(release) if a.kind == "n8n-sandbox" else "",
        searxng_url=searxng_url(release) if a.web_search == "searxng" else "",
    )


def render_sandbox(a: nt.AssistantRef, release: str, cluster: Cluster, *, isolation: str = "privileged",
                   knobs: dict | None = None) -> dict[str, Any]:
    """Values for the sandbox service chart: in-cluster Docker-in-Docker runners, the
    auth Secret and the four mTLS Secrets created by AGD, images pinned to the
    topology's sandbox version."""
    if a.kind != "n8n-sandbox":
        raise ValueError("render_sandbox needs assistant kind n8n-sandbox")
    if isolation not in SANDBOX_ISOLATIONS:
        raise ValueError(f"sandbox isolation must be one of {SANDBOX_ISOLATIONS}")
    k = knobs or {}
    names = sandbox_names(release, isolation)
    version = a.version or nt.SANDBOX_SERVICE_VERSION
    v: dict[str, Any] = {
        "fullnameOverride": names["fullname"],
        "commonLabels": {**LABELS_MANAGED, "ageniusdesk.io/release": release},
        "auth": {"existingSecret": names["auth_secret"]},
        "dataPlane": {"mode": "in-cluster"},
        "tls": {
            "mode": "existingSecret",
            "certificates": {
                "apiRegistrationServer": {"secretName": names["tls_api_registration"]},
                "apiControlClient": {"secretName": names["tls_api_control_client"]},
                "runnerRegistrationClient": {"secretName": names["tls_runner_registration"]},
                "runnerControlServer": {"secretName": names["tls_runner_control"]},
            },
        },
        "api": {
            "image": {"tag": version},
            "config": {
                "idleStopAfter": str(k.get("idle_stop_after") or "1h"),
                "idleDeleteAfter": str(k.get("idle_delete_after") or "24h"),
            },
            "persistence": {"enabled": True, "size": "1Gi"},
        },
        "runner": {
            "isolation": isolation,
            "acknowledgePrivileged": isolation == "privileged",
            "replicaCount": max(1, int(a.runners)),
            "image": {"tag": version},
            "sandboxImage": {"tag": version},
            "config": {
                "defaultMemoryMb": str(int(k.get("memory_mb") or 512)),
                "defaultCpuPercent": str(int(k.get("cpu_percent") or 100)),
                "dockerStorageDriver": str(k.get("storage_driver") or ""),
            },
        },
    }
    if cluster.storage_class:
        v["api"]["persistence"]["storageClass"] = cluster.storage_class
    return v


def sandbox_auth_data(api_key: str, reg_token: str, runner_key: str) -> dict[str, str]:
    """Keys of the auth Secret, as the chart's `auth.secretKeys` defaults name them."""
    return {
        "api-keys": api_key,
        "runner-registration-token": reg_token,
        "runner-api-key": runner_key,
        "runner-api-keys": runner_key,
    }


def searxng_manifests(release: str, namespace: str, *, version: str = "") -> list[dict]:
    """SearXNG as a Deployment, Service and settings ConfigMap. The settings turn the
    JSON output on (n8n's web search needs it); `SEARXNG_SECRET` comes from the
    `<release>-searxng` Secret that `k8s_secrets.searxng_secret` creates."""
    name = searxng_name(release)
    labels = {**LABELS_MANAGED, "ageniusdesk.io/release": release,
              "app.kubernetes.io/name": "searxng", "app.kubernetes.io/instance": release,
              "app.kubernetes.io/component": "searxng"}
    selector = {"app.kubernetes.io/name": "searxng", "app.kubernetes.io/instance": release}
    image = f"{SEARXNG_IMAGE}:{version or nt.SEARXNG_VERSION}"
    return [
        {
            "apiVersion": "v1", "kind": "ConfigMap",
            "metadata": {"name": f"{name}-settings", "namespace": namespace, "labels": labels},
            "data": {"settings.yml": SEARXNG_SETTINGS},
        },
        {
            "apiVersion": "apps/v1", "kind": "Deployment",
            "metadata": {"name": name, "namespace": namespace, "labels": labels},
            "spec": {
                "replicas": 1,
                "selector": {"matchLabels": selector},
                "template": {
                    "metadata": {"labels": labels},
                    "spec": {
                        "containers": [{
                            "name": "searxng",
                            "image": image,
                            "ports": [{"name": "http", "containerPort": 8080}],
                            "env": [
                                {"name": "SEARXNG_BASE_URL", "value": f"{searxng_url(release)}/"},
                                {"name": "SEARXNG_SECRET", "valueFrom": {
                                    "secretKeyRef": {"name": searxng_secret_name(release), "key": "secret"}}},
                            ],
                            "readinessProbe": {"httpGet": {"path": "/healthz", "port": "http"},
                                               "initialDelaySeconds": 5, "periodSeconds": 10},
                            "livenessProbe": {"httpGet": {"path": "/healthz", "port": "http"},
                                              "initialDelaySeconds": 20, "periodSeconds": 30},
                            "volumeMounts": [
                                {"name": "settings", "mountPath": "/etc/searxng/settings.yml",
                                 "subPath": "settings.yml", "readOnly": True},
                                {"name": "cache", "mountPath": "/var/cache/searxng"},
                            ],
                            "resources": {"requests": {"cpu": "50m", "memory": "128Mi"},
                                          "limits": {"memory": "512Mi"}},
                        }],
                        "volumes": [
                            {"name": "settings", "configMap": {"name": f"{name}-settings"}},
                            {"name": "cache", "emptyDir": {}},
                        ],
                    },
                },
            },
        },
        {
            "apiVersion": "v1", "kind": "Service",
            "metadata": {"name": name, "namespace": namespace, "labels": labels},
            "spec": {"selector": selector, "ports": [{"name": "http", "port": 8080, "targetPort": "http"}]},
        },
    ]


def probe_pod_spec(name: str, *, script: str, env: list[dict], image: str = PROBE_IMAGE) -> dict:
    """`kubectl run --overrides` body for a one-shot probe pod; secrets arrive by
    `secretKeyRef`, never on the command line."""
    return {
        "apiVersion": "v1",
        "spec": {
            "restartPolicy": "Never",
            "containers": [{
                "name": name,
                "image": image,
                "command": ["/bin/sh", "-c", script],
                "env": env,
            }],
        },
    }
