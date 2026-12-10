"""Adopt a Helm release the dashboard did not deploy.

Reads the release's computed values, recovers the topology, and writes the
release record so status, register, rollback, and upgrade work as for a
dashboard deploy. The stored values are scrubbed of any inline secret.
"""

from __future__ import annotations

import re
from dataclasses import replace
from typing import Any, Optional

from backend import config as cfg
from backend import n8n_topology as nt
from backend.modules.docker_mgr import bundle as bundle_mod

from . import deployer, helm, kubeconfig, values
from .clusters import Cluster, namespace_for

_SECRET_KEY = re.compile(r"password|token|secretaccesskey|encryptionkey|apikey|licensekey", re.I)
REDACTED = "<redacted>"


def _get(d: Any, *path: str, default: Any = None) -> Any:
    cur = d
    for p in path:
        if not isinstance(cur, dict) or p not in cur:
            return default
        cur = cur[p]
    return default if cur is None else cur


def _int(v: Any, default: int) -> int:
    try:
        return int(v) if v not in (None, "") else default
    except (TypeError, ValueError):
        return default


def _bool(v: Any, default: bool) -> bool:
    if v is None:
        return default
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("1", "true", "yes", "on")


def extra_env_of(v: dict) -> dict[str, str]:
    """`config.extraEnv` as a name->value dict; secretKeyRef entries carry a `$`
    placeholder so the Assistant inversion sees that a key is set."""
    out: dict[str, str] = {}
    for item in _get(v, "config", "extraEnv", default=[]) or []:
        if not isinstance(item, dict) or not item.get("name"):
            continue
        if "value" in item:
            out[str(item["name"])] = str(item["value"])
        elif "valueFrom" in item:
            out[str(item["name"])] = "$secretKeyRef"
    return out


def topology_from_values(v: dict, *, sandbox_version: str = "", searxng_version: str = "") -> nt.Topology:
    """Inverse of `values.render`: chart values (ideally `helm get values --all`)
    to a Topology. Missing keys take the chart defaults. Secret refs are not
    recoverable from values and stay empty. A bundled sandbox or SearXNG is a
    sibling in the namespace that the caller has identified; its version comes in."""
    queue = _bool(_get(v, "queueMode", "enabled"), False)
    workers = _int(_get(v, "queueMode", "workerReplicaCount"), 1) if queue else 0
    webhook_on = queue and _bool(_get(v, "webhookProcessor", "enabled"), False)
    webhooks = _int(_get(v, "webhookProcessor", "replicaCount"), 1) if webhook_on else 0

    db_type = str(_get(v, "database", "type", default="sqlite")).lower()
    if db_type == "postgresdb":
        external = _bool(_get(v, "database", "useExternal"), False)
        db = nt.DatabaseRef(
            kind="external" if external else "private",
            host=str(_get(v, "database", "host", default="")) if external else "",
            port=_int(_get(v, "database", "port"), 5432),
            name=str(_get(v, "database", "database", default="n8n")),
            user=str(_get(v, "database", "user", default="n8n")),
            schema=str(_get(v, "database", "schema", default="public")),
            ssl=_bool(_get(v, "database", "ssl", "enabled"), False),
            ssl_reject_unauthorized=_bool(_get(v, "database", "ssl", "rejectUnauthorized"), True),
        )
    else:
        db = nt.DatabaseRef(kind="sqlite")

    if queue:
        external = _bool(_get(v, "redis", "useExternal"), False)
        redis = nt.RedisRef(
            kind="external" if external else "private",
            host=str(_get(v, "redis", "host", default="")) if external else "",
            port=_int(_get(v, "redis", "port"), 6379),
            db=_int(_get(v, "redis", "database"), 0),
            prefix=str(_get(v, "redis", "prefix", default="")),
            tls=_bool(_get(v, "redis", "tls"), False),
        )
    else:
        redis = nt.RedisRef(kind="none")

    d = nt.ExecutionPolicy()
    ex = _get(v, "executions", default={}) or {}
    policy = nt.ExecutionPolicy(
        timeout=_int(ex.get("timeout"), d.timeout),
        timeout_max=_int(ex.get("timeoutMax"), d.timeout_max),
        save_on_error=str(_get(ex, "data", "saveOnError", default=d.save_on_error)),
        save_on_success=str(_get(ex, "data", "saveOnSuccess", default=d.save_on_success)),
        save_on_progress=_bool(_get(ex, "data", "saveOnProgress"), d.save_on_progress),
        save_manual=_bool(_get(ex, "data", "saveManualExecutions"), d.save_manual),
        prune=_bool(_get(ex, "pruning", "enabled"), d.prune),
        prune_max_age_hours=_int(_get(ex, "pruning", "maxAge"), d.prune_max_age_hours),
        prune_max_count=_int(_get(ex, "pruning", "maxCount"), d.prune_max_count),
        prune_hard_delete_buffer=_int(_get(ex, "pruning", "hardDeleteBuffer"), d.prune_hard_delete_buffer),
        prune_hard_delete_interval=_int(_get(ex, "pruning", "hardDeleteInterval"), d.prune_hard_delete_interval),
        prune_soft_delete_interval=_int(_get(ex, "pruning", "softDeleteInterval"), d.prune_soft_delete_interval),
        concurrency_limit=_int(_get(ex, "concurrency", "productionLimit"), d.concurrency_limit),
    )

    return nt.Topology(
        mode="queue" if queue else "standalone",
        workers=workers,
        worker_concurrency=_int(_get(v, "queueMode", "workerConcurrency"), 10),
        webhook_processors=webhooks,
        runners=_bool(_get(v, "taskRunners", "enabled"), False),
        database=db,
        redis=redis,
        binary_data="s3" if _bool(_get(v, "s3", "enabled"), False) else "filesystem",
        executions=policy,
        version=str(_get(v, "image", "tag", default="") or "stable"),
        assistant=nt.assistant_from_env(extra_env_of(v), sandbox_version=sandbox_version,
                                        searxng_version=searxng_version),
    )


def host_from_values(v: dict) -> str:
    """The public hostname: the first ingress host, else the host of `webhook.url`."""
    if _bool(_get(v, "ingress", "enabled"), False):
        for h in _get(v, "ingress", "hosts", default=[]) or []:
            if isinstance(h, dict) and h.get("host"):
                return str(h["host"])
            if isinstance(h, str) and h:
                return h
    url = str(_get(v, "webhook", "url", default="") or "")
    m = re.match(r"^https?://([^/]+)", url)
    return m.group(1) if m else ""


def spec_from_values(release: str, v: dict, host: str, sandbox_isolation: str = "privileged") -> values.ReleaseSpec:
    ca_secret = ""
    for vol in _get(v, "extraVolumes", default=[]) or []:
        if isinstance(vol, dict) and vol.get("name") == "db-ca":
            ca_secret = str(_get(vol, "secret", "secretName", default=""))
    return values.ReleaseSpec(
        release=release,
        host=host,
        timezone=str(_get(v, "config", "timezone", default="UTC")),
        ingress=_bool(_get(v, "ingress", "enabled"), False),
        s3_bucket=str(_get(v, "s3", "bucket", "name", default="")),
        s3_region=str(_get(v, "s3", "bucket", "region", default="")),
        s3_host=str(_get(v, "s3", "bucket", "host", default="")),
        s3_role_arn=str(_get(v, "serviceAccount", "awsRoleArn", default="")),
        s3_access_key_id=str(_get(v, "s3", "auth", "accessKeyId", default="")),
        db_ssl_ca_secret=ca_secret,
        persistence_size=str(_get(v, "persistence", "size", default="10Gi")),
        sandbox_isolation=sandbox_isolation,
    )


def _image_tag(image: str, default: str) -> str:
    _, _, tag = image.rpartition(":")
    return tag if tag and "/" not in tag else default


def sidecars_of(release: str, rows: list[dict], work: dict) -> dict:
    """What the namespace carries next to the n8n release: the sandbox sibling
    release (chart `n8n-sandbox-service`) and an AGD-managed SearXNG Deployment."""
    from . import sandbox_values

    out: dict[str, Any] = {}
    sbx = sandbox_values.sandbox_release(release)
    row = next((r for r in rows if r.get("name") == sbx and "n8n-sandbox-service" in str(r.get("chart") or "")), None)
    if row is not None:
        runner = next((d for d in work.get("deployments") or [] if d.get("role") == "sandbox-runner"), {})
        isolation = "sysbox" if "sysbox" in str(runner.get("name") or "") else "privileged"
        out["sandbox"] = {
            "n8n_release": release, "release": sbx, "chart": sandbox_values.SANDBOX_CHART_REPO,
            "chart_version": chart_version_of(row) or sandbox_values.SANDBOX_CHART_VERSION,
            "isolation": isolation, "service_url": sandbox_values.sandbox_service_url(release),
            "version": str(row.get("app_version") or "") or _image_tag(str(runner.get("image") or ""),
                                                                      nt.SANDBOX_SERVICE_VERSION),
            "runners": max(1, int(runner.get("desired") or 1)),
        }
    sx = next((d for d in work.get("deployments") or []
               if d.get("role") == "searxng" and d.get("name") == sandbox_values.searxng_name(release)), None)
    if sx is not None:
        out["searxng"] = {
            "n8n_release": release, "name": sx["name"], "url": sandbox_values.searxng_url(release),
            "secret": sandbox_values.searxng_secret_name(release),
            "version": _image_tag(str(sx.get("image") or ""), nt.SEARXNG_VERSION),
        }
    return out


def scrub(v: Any, parent: str = "") -> Any:
    """Redact string leaves under secret-looking keys (`password`, `*token*`,
    `encryptionKey`, ...) and `value` under such a parent. Secret *names*
    (`passwordSecret.name`, `existingSecret`) are kept."""
    if isinstance(v, dict):
        out = {}
        for k, val in v.items():
            key = str(k)
            hit = bool(_SECRET_KEY.search(key)) and not key.lower().endswith("secret")
            if isinstance(val, str) and val and (hit or (key == "value" and _SECRET_KEY.search(parent))):
                out[k] = REDACTED
            else:
                out[k] = scrub(val, key)
        return out
    if isinstance(v, list):
        return [scrub(x, parent) for x in v]
    return v


def minted_ref(cluster: Cluster, release: str, key: str) -> str:
    """`$NAME` of an auto secret the dashboard minted for this release, or "" when the
    store has no such name. Adopt cannot read a key out of the cluster, but a release
    AGD deployed earlier still has its minted ref, and blanking it would break the
    next upgrade."""
    name = bundle_mod.secret_ref_name("n8n-k8s", f"{cluster.id}-{release}", key)
    return f"${name}" if cfg.has_secret(name) else ""


def chart_version_of(row: dict) -> str:
    chart = str(row.get("chart") or "")
    m = re.search(r"-(\d[\w.+-]*)$", chart)
    return m.group(1) if m else ""


async def adopt(cluster: Cluster, release: str, namespace: str = "") -> dict:
    """Read the release from the cluster and write its record. Raises
    ValueError when the release is missing or is not an n8n chart."""
    ns = namespace or namespace_for(cluster, release)
    with kubeconfig.session(cluster) as sess:
        rows = await helm.list_releases(sess, ns)
        row: Optional[dict] = next((r for r in rows if r.get("name") == release), None)
        if row is None:
            raise ValueError(f"release {release!r} not found in namespace {ns!r}")
        if "n8n" not in str(row.get("chart") or ""):
            raise ValueError(f"release {release!r} is not an n8n chart ({row.get('chart')})")
        vals = await helm.get_values(sess, release, ns)
        try:
            work = await helm.workloads(sess, ns)
        except helm.ToolError:
            work = {"deployments": [], "pods": [], "hosts": []}
    side = sidecars_of(release, rows, work)
    sb, sx = side.get("sandbox") or {}, side.get("searxng") or {}
    topology = topology_from_values(vals, sandbox_version=sb.get("version", ""), searxng_version=sx.get("version", ""))
    if sb:
        topology = replace(topology, assistant=replace(
            topology.assistant, runners=sb["runners"], api_key_ref=minted_ref(cluster, release, "sandbox_api_key")))
    host = host_from_values(vals) or next(iter(work.get("hosts") or []), "")
    spec = spec_from_values(release, vals, host, sandbox_isolation=sb.get("isolation", "privileged"))
    deployer.save_release_record(
        cluster, release, ns, topology, spec, scrub(vals), {},
        extra={"source": "adopted", "chart_version": chart_version_of(row) or values.CHART_VERSION,
               "app_version": row.get("app_version", ""), "adopted_revision": row.get("revision"), **side},
    )
    url = f"{values.protocol_for(cluster, spec)}://{host}" if host else ""
    return {
        "release": release, "namespace": ns, "host": host, "url": url,
        "chart_version": chart_version_of(row), "topology": nt.to_dict(topology), "summary": topology.summary(),
        "deployments": work.get("deployments") or [],
    }
