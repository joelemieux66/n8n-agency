"""Kubernetes Secret manifests for a release, built from $refs at deploy time.

Values are resolved from the secrets store into the manifest dicts handed
straight to `kubectl apply -f -` on stdin; nothing lands on disk or in logs.
"""

from __future__ import annotations

from typing import Any

from backend import config as cfg
from backend import n8n_topology as nt

from . import sandbox_values
from .clusters import Cluster
from .values import ASSISTANT_SECRET_KEYS, ReleaseSpec, assistant_secret_applies, core_env, secret_names

SANDBOX_REF_KEYS = ("sandbox_api_key", "sandbox_runner_registration_token", "sandbox_runner_api_key")


def _secret(name: str, namespace: str, data: dict[str, str], labels: dict[str, str]) -> dict:
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "type": "Opaque",
        "metadata": {"name": name, "namespace": namespace, "labels": labels},
        "stringData": data,
    }


def manifests(
    topology: nt.Topology,
    spec: ReleaseSpec,
    cluster: Cluster,
    namespace: str,
    refs: dict[str, str],
) -> list[dict]:
    """`refs`: encryption_key, runners_token, db_password, redis_password, s3_secret_access_key
    as $NAME references (missing = not created). Returns the Secret objects in apply order."""
    names = secret_names(spec.release)
    labels = {"app.kubernetes.io/managed-by": "ageniusdesk", "ageniusdesk.io/release": spec.release}
    out: list[dict] = []

    core = dict(core_env(cluster, spec))
    core["N8N_ENCRYPTION_KEY"] = cfg.resolve_ref(refs.get("encryption_key", ""))
    if not core["N8N_ENCRYPTION_KEY"] or core["N8N_ENCRYPTION_KEY"].startswith("$"):
        raise ValueError("encryption key reference did not resolve")
    out.append(_secret(names["core"], namespace, core, labels))

    if topology.runners:
        token = cfg.resolve_ref(refs.get("runners_token", ""))
        if not token or token.startswith("$"):
            raise ValueError("runners token reference did not resolve")
        out.append(_secret(names["runners"], namespace, {"auth-token": token}, labels))

    if topology.database.kind == "external":
        pw = cfg.resolve_ref(refs.get("db_password") or topology.database.password_ref)
        if not pw or pw.startswith("$"):
            raise ValueError("database password reference did not resolve")
        out.append(_secret(names["db"], namespace, {"password": pw}, labels))

    if topology.redis.kind == "external" and topology.redis.password_ref:
        pw = cfg.resolve_ref(refs.get("redis_password") or topology.redis.password_ref)
        if not pw or pw.startswith("$"):
            raise ValueError("redis password reference did not resolve")
        out.append(_secret(names["redis"], namespace, {"password": pw}, labels))

    if topology.binary_data == "s3" and not spec.s3_role_arn:
        key = cfg.resolve_ref(refs.get("s3_secret_access_key", ""))
        if not key or key.startswith("$"):
            raise ValueError("S3 secret access key reference did not resolve")
        out.append(_secret(names["s3"], namespace, {"secret-access-key": key}, labels))

    if spec.otel_endpoint and spec.otel_token:
        from backend.modules.observability import export as otel_export

        token = otel_export.export_token()
        if not token:
            raise ValueError("AGD_OTEL_TOKEN is unset but the release expects it")
        out.append(_secret(names["otel"], namespace, {"headers": f"authorization=Bearer {token}"}, labels))

    assistant: dict[str, str] = {}
    for attr, (_, key) in ASSISTANT_SECRET_KEYS.items():
        ref = getattr(topology.assistant, attr)
        if not assistant_secret_applies(topology.assistant, attr):
            continue
        value = cfg.resolve_ref(ref)
        if not value or value.startswith("$"):
            raise ValueError(f"assistant {attr} did not resolve")
        assistant[key] = value
    if assistant:
        out.append(_secret(names["assistant"], namespace, assistant, labels))
    return out


def _resolved(ref: str, what: str) -> str:
    value = cfg.resolve_ref(ref)
    if not value or value.startswith("$"):
        raise ValueError(f"{what} reference did not resolve")
    return value


def _labels(release: str) -> dict[str, str]:
    return {"app.kubernetes.io/managed-by": "ageniusdesk", "ageniusdesk.io/release": release}


def sandbox_auth_secret(release: str, namespace: str, refs: dict[str, str]) -> dict:
    """The sandbox chart's `auth.existingSecret`: the n8n-facing API key and the
    runner registration token and key, from the three minted $refs."""
    api_key, reg, runner = (_resolved(refs.get(k, ""), k.replace("_", " ")) for k in SANDBOX_REF_KEYS)
    names = sandbox_values.sandbox_names(release)
    return _secret(names["auth_secret"], namespace, sandbox_values.sandbox_auth_data(api_key, reg, runner),
                   _labels(release))


def searxng_secret(release: str, namespace: str, ref: str) -> dict:
    """`SEARXNG_SECRET` for the SearXNG Deployment, from the minted $ref."""
    return _secret(sandbox_values.searxng_secret_name(release), namespace,
                   {"secret": _resolved(ref, "searxng secret")}, _labels(release))


def redact(manifest: dict) -> dict:
    """The same object with every stringData value masked, for logs and the UI."""
    m: dict[str, Any] = {**manifest, "stringData": {k: "***" for k in manifest.get("stringData", {})}}
    return m
