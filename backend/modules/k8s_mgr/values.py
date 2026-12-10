"""Topology -> values for the official n8n Helm chart (n8n-io/n8n-hosting, charts/n8n 1.11.x).

`render()` is pure and secret-free: every credential is referenced by the name
of a Kubernetes Secret that `secrets.py` creates from the store at deploy time.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any, Optional

from backend import n8n_topology as nt

from . import sandbox_values
from .clusters import Cluster

CHART_REPO = "oci://ghcr.io/n8n-io/n8n-helm-chart/n8n"
CHART_VERSION = "1.11.0"

ALB_ANNOTATIONS = {
    "alb.ingress.kubernetes.io/scheme": "internet-facing",
    "alb.ingress.kubernetes.io/target-type": "ip",
}


@dataclass(frozen=True)
class ReleaseSpec:
    """What the operator asked for on top of the topology."""

    release: str                       # helm release name, DNS label
    host: str                          # public hostname; "" = no ingress
    timezone: str = "UTC"
    ingress: bool = True
    s3_bucket: str = ""
    s3_region: str = ""
    s3_host: str = ""
    s3_role_arn: str = ""              # IRSA; when set, s3.auth.autoDetect
    s3_access_key_id: str = ""         # else static keys (secret access key in <release>-s3)
    db_ssl_ca_secret: str = ""         # k8s Secret holding the RDS CA (key ca.crt)
    otel_endpoint: str = ""            # Observe OTLP endpoint; "" = no export
    otel_instance_name: str = ""       # agd.instance.name resource stamp
    otel_token: bool = False           # auth header from the <release>-otel Secret
    n8n_telemetry: bool = False        # True leaves n8n diagnostics and version notifications on
    persistence_size: str = "10Gi"
    sandbox_isolation: str = "privileged"  # sandbox runner isolation on Kubernetes: privileged | sysbox
    values_extra: Optional[dict] = None  # operator passthrough, merged last


def secret_names(release: str) -> dict[str, str]:
    return {
        "core": f"{release}-core",
        "db": f"{release}-db",
        "redis": f"{release}-redis",
        "runners": f"{release}-runners",
        "s3": f"{release}-s3",
        "otel": f"{release}-otel",
        "assistant": f"{release}-assistant",
    }


def protocol_for(cluster: Cluster, spec: ReleaseSpec) -> str:
    if not spec.host:
        return "http"
    return "https" if (cluster.cert_issuer or cluster.cert_arn) else "http"


def _merge(base: dict, extra: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (extra or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def _ingress(cluster: Cluster, spec: ReleaseSpec, names: dict, *, webhook: bool) -> dict:
    annotations: dict[str, str] = {}
    tls: list = []
    if cluster.ingress_class == "alb":
        annotations.update(ALB_ANNOTATIONS)
        if cluster.cert_arn:
            annotations["alb.ingress.kubernetes.io/certificate-arn"] = cluster.cert_arn
            annotations["alb.ingress.kubernetes.io/listen-ports"] = '[{"HTTP": 80}, {"HTTPS": 443}]'
            annotations["alb.ingress.kubernetes.io/ssl-redirect"] = "443"
    elif cluster.cert_issuer:
        annotations["cert-manager.io/cluster-issuer"] = cluster.cert_issuer
        tls = [{"secretName": f"{spec.release}-tls", "hosts": [spec.host]}]
    block: dict[str, Any] = {"enabled": True, "className": cluster.ingress_class,
                             "annotations": annotations, "tls": tls}
    if not webhook:
        block["hosts"] = [{"host": spec.host, "paths": [{"path": "/", "pathType": "Prefix"}]}]
    return block


def render(topology: nt.Topology, spec: ReleaseSpec, cluster: Cluster) -> dict:
    """Chart values for one release. Raises ValueError for shapes the chart cannot run."""
    problems = topology.validate()
    if problems:
        raise ValueError("; ".join(problems))
    if topology.database.kind == "private":
        raise ValueError("the chart does not bundle Postgres; use database external (or sqlite for a standalone test)")
    if topology.redis.kind == "private":
        raise ValueError("the chart does not bundle Redis; use redis external")
    if topology.mode == "queue" and topology.redis.kind != "external":
        raise ValueError("queue mode needs an external Redis")
    names = secret_names(spec.release)
    protocol = protocol_for(cluster, spec)
    queue = topology.mode == "queue"
    ctx = sandbox_values.env_context(topology, spec.release)

    v: dict[str, Any] = {
        "image": {"repository": "docker.n8n.io/n8nio/n8n", "tag": topology.version or "stable"},
        "config": {"timezone": spec.timezone,
                   "extraEnv": http_only_env(cluster, spec) + telemetry_extra_env(spec)
                   + otel_extra_env(spec, names)
                   + assistant_extra_env(topology.assistant, names, ctx) + queue_metrics_env(queue)},
        "secretRefs": {"existingSecret": names["core"]},
        "queueMode": {
            "enabled": queue,
            "workerReplicaCount": topology.workers if queue else 0,
            "workerConcurrency": topology.worker_concurrency,
        },
        "webhookProcessor": {
            "enabled": queue and topology.webhook_processors > 0,
            "replicaCount": max(1, topology.webhook_processors),  # schema minimum 1, ignored when disabled
            "disableProductionWebhooksOnMainProcess": True,
        },
        "taskRunners": {
            "enabled": topology.runners,
            "mode": "external",
            "authToken": {"existingSecret": names["runners"], "existingSecretKey": "auth-token"},
            "broker": {"listenAddress": "0.0.0.0", "port": 5679},
            "nativePythonRunner": True,
        },
        "executions": {
            "timeout": topology.executions.timeout,
            "timeoutMax": topology.executions.timeout_max,
            "data": {
                "saveOnError": topology.executions.save_on_error,
                "saveOnSuccess": topology.executions.save_on_success,
                "saveOnProgress": topology.executions.save_on_progress,
                "saveManualExecutions": topology.executions.save_manual,
            },
            "pruning": {
                "enabled": topology.executions.prune,
                "maxAge": topology.executions.prune_max_age_hours,
                "maxCount": topology.executions.prune_max_count,
                "hardDeleteBuffer": topology.executions.prune_hard_delete_buffer,
                "hardDeleteInterval": topology.executions.prune_hard_delete_interval,
                "softDeleteInterval": topology.executions.prune_soft_delete_interval,
            },
            "concurrency": {"productionLimit": topology.executions.concurrency_limit},
        },
        "webhook": {"enabled": True, "url": f"{protocol}://{spec.host}" if spec.host else ""},
    }

    # Database.
    if topology.database.kind == "sqlite":
        v["database"] = {"type": "sqlite", "useExternal": False}
        v["persistence"] = {"enabled": True, "size": spec.persistence_size}
        if cluster.storage_class:
            v["persistence"]["storageClassName"] = cluster.storage_class
    else:
        db = topology.database
        v["database"] = {
            "type": "postgresdb",
            "useExternal": True,
            "host": db.host,
            "port": db.port,
            "database": db.name,
            "schema": db.schema,
            "user": db.user,
            "passwordSecret": {"name": names["db"], "key": "password"},
            "ssl": {
                "enabled": db.ssl,
                "ca": "/etc/n8n/db-ca/ca.crt" if (db.ssl and spec.db_ssl_ca_secret) else "",
                "rejectUnauthorized": db.ssl_reject_unauthorized,
            },
        }
        if db.ssl and spec.db_ssl_ca_secret:
            v["extraVolumes"] = [{"name": "db-ca", "secret": {"secretName": spec.db_ssl_ca_secret}}]
            v["extraVolumeMounts"] = [{"name": "db-ca", "mountPath": "/etc/n8n/db-ca", "readOnly": True}]

    # Redis.
    if topology.redis.kind == "external":
        r = topology.redis
        v["redis"] = {
            "enabled": True,
            "useExternal": True,
            "host": r.host,
            "port": r.port,
            "database": r.db,
            "prefix": r.prefix,
            "tls": r.tls,
            "passwordSecret": {"name": names["redis"], "key": "password"} if r.password_ref else None,
            "healthCheck": {"enabled": True, "port": 5678},
        }
    else:
        v["redis"] = {"enabled": False}

    # Ingress.
    if spec.host and spec.ingress:
        v["ingress"] = _ingress(cluster, spec, names, webhook=False)
        if v["webhookProcessor"]["enabled"]:
            v["ingress"]["webhookProcessor"] = _ingress(cluster, spec, names, webhook=True)
    else:
        v["ingress"] = {"enabled": False}

    # Binary data on S3.
    if topology.binary_data == "s3":
        s3: dict[str, Any] = {
            "enabled": True,
            "bucket": {"name": spec.s3_bucket, "region": spec.s3_region, "host": spec.s3_host},
            "storage": {"mode": "s3", "availableModes": "filesystem,s3"},
        }
        if spec.s3_role_arn:
            s3["auth"] = {"autoDetect": True}
            v["serviceAccount"] = {
                "create": True,
                "awsRoleArn": spec.s3_role_arn,
                "annotations": {"eks.amazonaws.com/role-arn": spec.s3_role_arn},
            }
        else:
            s3["auth"] = {
                "autoDetect": False,
                "accessKeyId": spec.s3_access_key_id,
                "secretAccessKeySecret": {"name": names["s3"], "key": "secret-access-key"},
            }
        v["s3"] = s3

    return _merge(v, spec.values_extra or {})


def core_env(cluster: Cluster, spec: ReleaseSpec) -> dict[str, str]:
    """Non-secret part of the <release>-core Secret; the encryption key joins it at deploy time."""
    protocol = protocol_for(cluster, spec)
    env = {
        "N8N_HOST": spec.host or "localhost",
        "N8N_PORT": "5678",
        "N8N_PROTOCOL": protocol,
    }
    return env


def http_only_env(cluster: Cluster, spec: ReleaseSpec) -> list[dict]:
    """`config.extraEnv` for a release served over plain http: n8n marks its auth
    cookie Secure by default, which no browser sends over http, so an http-only
    release (lab, internal) could never be logged in to. The chart maps only its
    four known keys out of the core Secret, hence extraEnv. Same default as the
    Docker bundle."""
    if protocol_for(cluster, spec) == "http":
        return [{"name": "N8N_SECURE_COOKIE", "value": "false"}]
    return []


ASSISTANT_SECRET_KEYS = {
    "api_key_ref": ("N8N_SANDBOX_SERVICE_API_KEY", "sandbox-api-key"),
    "daytona_api_key_ref": ("DAYTONA_API_KEY", "daytona-api-key"),
    "model_api_key_ref": ("N8N_INSTANCE_AI_MODEL_API_KEY", "model-api-key"),
    "brave_api_key_ref": ("INSTANCE_AI_BRAVE_SEARCH_API_KEY", "brave-api-key"),
}


def assistant_secret_applies(a: nt.AssistantRef, attr: str) -> bool:
    """Whether a key reference on the AssistantRef is in use for its current kinds."""
    if not getattr(a, attr):
        return False
    if attr == "daytona_api_key_ref":
        return a.kind == "daytona"
    if attr == "brave_api_key_ref":
        return a.web_search == "brave"
    return True


def assistant_extra_env(a: nt.AssistantRef, names: dict, ctx: Optional[nt.EnvContext] = None) -> list[dict]:
    """`config.extraEnv` for the n8n Assistant: plain values from the shared mapping,
    each key from the <release>-assistant Secret. A bundled sandbox or SearXNG is a
    sibling release in the namespace; `ctx` carries its Service address."""
    env = [{"name": k, "value": v} for k, _, v in
           (item.partition("=") for item in nt.assistant_env(a, ctx or nt.EnvContext()))]
    for attr, (var, key) in ASSISTANT_SECRET_KEYS.items():
        if assistant_secret_applies(a, attr):
            env.append({"name": var, "valueFrom": {"secretKeyRef": {"name": names["assistant"], "key": key}}})
    return env


def queue_metrics_env(queue: bool) -> list[dict]:
    """`config.extraEnv` so the Workers view can read the queue gauges off the main's /metrics.
    The chart has no main-only env; workers serve /metrics on their health port too, which is harmless."""
    if not queue:
        return []
    return [{"name": "N8N_METRICS", "value": "true"},
            {"name": "N8N_METRICS_INCLUDE_QUEUE_METRICS", "value": "true"}]


def telemetry_extra_env(spec: ReleaseSpec) -> list[dict]:
    """`config.extraEnv` that switches off n8n diagnostics and version notifications. Same default as the
    Docker bundle."""
    return [{"name": k, "value": v} for k, _, v in
            (item.partition("=") for item in nt.telemetry_env(spec.n8n_telemetry))]


def otel_extra_env(spec: ReleaseSpec, names: dict) -> list[dict]:
    """`config.extraEnv` for OTLP export to Observe; the auth header comes from a Secret."""
    if not spec.otel_endpoint:
        return []
    env: list[dict] = []
    for item in nt.otel_env(spec.otel_endpoint, "", spec.otel_instance_name):
        k, _, v = item.partition("=")
        env.append({"name": k, "value": v})
    if spec.otel_token:
        env.append({"name": "N8N_OTEL_EXPORTER_OTLP_HEADERS",
                    "valueFrom": {"secretKeyRef": {"name": names["otel"], "key": "headers"}}})
    return env


def to_yaml(values: dict) -> str:
    import yaml

    return yaml.safe_dump(values, sort_keys=False, default_flow_style=False)
