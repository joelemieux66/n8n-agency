"""The three read paths: n8n metrics, Redis direct, worker health. Each returns a
sample dict with `ok`, `source` and either numbers or `error`. None of them raise."""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import re
import time
from typing import Any, Optional

import httpx

from backend import n8n_topology as nt
from backend.config import resolve_ref
from backend.modules.queues import constants as C
from backend.modules.queues.redis_probe import RedisProbe, RedisProbeError
from backend.net import UnsafeProbeURL, guarded_client, tls_verify_for_instance

logger = logging.getLogger(__name__)


def topology_of(inst: dict) -> nt.Topology:
    return nt.from_dict(inst.get("topology"))


def is_queue_mode(inst: dict) -> bool:
    return topology_of(inst).mode == "queue"


# Set on the queue config when an installation administrator saved the Redis host override.
REDIS_OVERRIDE_APPROVED = "redis_host_approved"
PASSWORD_WITHHELD = "password withheld"


def queue_config(inst: dict) -> dict:
    """Operator overrides on the instance record: metrics_prefix, bull_prefix, redis_host, thresholds."""
    q = inst.get("queue")
    return dict(q) if isinstance(q, dict) else {}


def _sample(source: str, **fields: Any) -> dict:
    return {"source": source, "ts": int(time.time()), "ok": True, **fields}


def _fail(source: str, error: str) -> dict:
    return {"source": source, "ts": int(time.time()), "ok": False, "error": error[:300]}


# ── 1. n8n Prometheus metrics ────────────────────────────────────────────────


def parse_metrics(text: str, prefix: str = C.METRIC_PREFIX_DEFAULT) -> Optional[dict[str, int]]:
    """The four queue gauges out of a Prometheus exposition. None when none is present
    (metrics on, queue metrics off)."""
    wanted = {prefix + suffix: key for key, suffix in C.METRIC_SUFFIXES.items()}
    out: dict[str, int] = {}
    for line in text.splitlines():
        if not line or line[0] == "#":
            continue
        name, _, value = line.partition(" ")
        name = name.split("{", 1)[0]
        key = wanted.get(name)
        if key is None:
            continue
        try:
            out[key] = int(float(value.strip()))
        except ValueError:
            continue
    return out or None


_LE = re.compile(r'le="([^"]+)"')


def parse_histogram(text: str, name: str) -> Optional[dict]:
    """One Prometheus histogram summed over its label sets, or None when it is absent.

    `buckets` is (upper bound, cumulative count) in ascending order with +Inf last;
    `count` and `sum` are the totals.
    """
    buckets: dict[float, float] = {}
    count = total = 0.0
    seen = False
    for line in text.splitlines():
        if not line.startswith(name + "_"):
            continue
        head, _, value = line.rpartition(" ")
        metric = head.split("{", 1)[0]
        try:
            v = float(value)
        except ValueError:
            continue
        if metric == name + "_bucket":
            m = _LE.search(head)
            if not m:
                continue
            try:
                le = float(m.group(1).replace("+Inf", "inf"))
            except ValueError:
                continue
            buckets[le] = buckets.get(le, 0.0) + v
            seen = True
        elif metric == name + "_count":
            count += v
        elif metric == name + "_sum":
            total += v
    if not seen:
        return None
    return {"buckets": sorted(buckets.items()), "count": int(count), "sum": total}


def parse_gauge(text: str, name: str) -> Optional[float]:
    """The first sample of one metric, or None."""
    for line in text.splitlines():
        if line.startswith(name) and line[len(name):len(name) + 1] in (" ", "{"):
            try:
                return float(line.rpartition(" ")[2])
            except ValueError:
                return None
    return None


def metrics_prefix(inst: dict) -> str:
    return queue_config(inst).get("metrics_prefix") or C.METRIC_PREFIX_DEFAULT


async def fetch_metrics_text(inst: dict) -> tuple[Optional[str], str]:
    """The instance's `/metrics` exposition, or (None, why not). Never raises."""
    from backend.modules.n8n_proxy.client import dockerize_url

    url = dockerize_url(str(inst.get("url") or "").rstrip("/")) + "/metrics"
    try:
        async with guarded_client(verify=tls_verify_for_instance(inst), timeout=C.SAMPLE_TIMEOUT_SEC,
                                     follow_redirects=True) as c:
            r = await c.get(url, headers={"Accept": "text/plain"})
    except httpx.HTTPError as exc:
        return None, f"{type(exc).__name__} fetching /metrics"
    if r.status_code == 404:
        return None, "metrics not enabled (N8N_METRICS=true on the main)"
    if r.status_code >= 400:
        return None, f"HTTP {r.status_code} from /metrics"
    return r.text, ""


async def sample_metrics(inst: dict) -> dict:
    text, error = await fetch_metrics_text(inst)
    if text is None:
        return _fail("metrics", error)
    values = parse_metrics(text, metrics_prefix(inst))
    if values is None:
        return _fail("metrics", "queue metrics not enabled (N8N_METRICS_INCLUDE_QUEUE_METRICS=true on the main)")
    return _sample("metrics", **{k: values.get(k) for k in ("waiting", "active", "completed", "failed")})


# ── 2. Redis direct ──────────────────────────────────────────────────────────


async def _docker_member_names(inst: dict, roles: set[str]) -> list[tuple[str, str, list[str]]]:
    """(member, role, [reachable hosts]) for the bundle or compose containers in `roles`.
    Hosts are the container name first (Docker DNS on a shared network), then network IPs."""
    from backend.modules.docker_mgr import client as docker
    from backend.modules.docker_mgr import topology_probe as probe
    from backend.modules.health.roles import role_of_member

    ref = inst.get("deploy_ref") or {}
    bundle_id, project = ref.get("bundle_id"), ref.get("compose_project")
    out: list[tuple[str, str, list[str]]] = []
    host_id = str(ref.get("docker_host") or "local")
    with docker.using(host_id):
        if host_id != "local":
            await docker.connect(host_id)
        for c in await docker.list_containers(all=False):
            labels = c.get("labels") or {}
            if bundle_id and labels.get("ageniusdesk.bundle") == bundle_id:
                member = labels.get("ageniusdesk.bundle.member") or c.get("name", "")
                role = role_of_member(member)
            elif project and labels.get("com.docker.compose.project") == project:
                fam = probe._image_family(c.get("image", ""))
                svc = labels.get("com.docker.compose.service", "").lower()
                if fam == "n8n":
                    role = "worker" if "worker" in svc else "webhook" if "webhook" in svc else "main"
                else:
                    role = fam
                member = svc or c.get("name", "")
            else:
                continue
            if role not in roles:
                continue
            hosts = [c.get("name", "")]
            try:
                info = await docker.inspect_container(c["id_full"])
                nets = ((info.get("NetworkSettings") or {}).get("Networks") or {}).values()
                hosts += [n.get("IPAddress") for n in nets if n.get("IPAddress")]
            except RuntimeError:
                pass
            out.append((member, role, [h for h in hosts if h]))
    return out


async def redis_target(inst: dict) -> tuple[Optional[dict], str]:
    """Where to reach this instance's Redis, or (None, reason)."""
    t = topology_of(inst)
    q = queue_config(inst)
    password = resolve_ref(t.redis.password_ref) if t.redis.password_ref else ""
    if password.startswith("$"):
        password = ""
    base = {"port": t.redis.port or 6379, "password": password, "db": t.redis.db or 0, "tls": bool(t.redis.tls)}
    if q.get("redis_host"):
        target = {**base, "hosts": [q["redis_host"]], "port": int(q.get("redis_port") or base["port"])}
        if password and not q.get(REDIS_OVERRIDE_APPROVED):
            # An operator can point the override anywhere; the topology's password does not follow it.
            target.update(password="", password_withheld=True)
        return target, ""
    if t.redis.kind == "external":
        if not t.redis.host:
            return None, "external redis has no host"
        hosts = [t.redis.host]
        ns = str((inst.get("deploy_ref") or {}).get("namespace") or "")
        if str(inst.get("runtime") or "") == "kubernetes" and ns and "." not in t.redis.host:
            # A bare Service name only resolves inside the release namespace; the dashboard runs in its own.
            hosts.append(f"{t.redis.host}.{ns}.svc.cluster.local")
        return {**base, "hosts": hosts}, ""
    if t.redis.kind == "none":
        return None, "no redis on this topology"
    runtime = str(inst.get("runtime") or "external")
    ref = inst.get("deploy_ref") or {}
    if runtime == "docker" and (ref.get("bundle_id") or ref.get("compose_project")):
        try:
            members = await _docker_member_names(inst, {"redis"})
        except Exception as exc:  # noqa: BLE001 - a Docker hiccup is a reason, not a crash
            return None, f"docker lookup failed: {exc}"[:200]
        hosts = [h for _, _, hs in members for h in hs]
        if not hosts:
            return None, "no running redis container in the bundle"
        return {**base, "hosts": hosts}, ""
    if runtime == "kubernetes":
        return None, "private redis on kubernetes needs a port-forward (phase 3); set queue.redis_host to sample it"
    return None, "set queue.redis_host to sample a private redis on an external instance"


async def sample_redis(inst: dict) -> dict:
    target, reason = await redis_target(inst)
    if target is None:
        return _fail("redis", reason)
    prefix = queue_config(inst).get("bull_prefix") or topology_of(inst).redis.prefix or C.BULL_PREFIX_DEFAULT
    last_err = "unreachable"
    for host in target["hosts"]:
        try:
            t0 = time.monotonic()
            async with RedisProbe(host, target["port"], target["password"], target["db"], target["tls"],
                                  timeout_s=C.SAMPLE_TIMEOUT_SEC) as r:
                await r.cmd("PING")
                ping_ms = round((time.monotonic() - t0) * 1000, 1)
                counts: dict[str, int] = {}
                for key, (verb, suffix) in C.BULL_KEYS.items():
                    counts[key] = int(await r.cmd(verb, f"{prefix}:{C.QUEUE_NAME}:{suffix}") or 0)
                info = await r.info("memory", "clients", "stats", "server")
            redis = {
                "used_memory": _int(info.get("used_memory")),
                "maxmemory": _int(info.get("maxmemory")),
                "connected_clients": _int(info.get("connected_clients")),
                "evicted_keys": _int(info.get("evicted_keys")),
                "rejected_connections": _int(info.get("rejected_connections")),
                "redis_version": info.get("redis_version"),
                "ping_ms": ping_ms,
                "host": host,
                "key_prefix": f"{prefix}:{C.QUEUE_NAME}",
            }
            return _sample("redis", **counts, redis=redis)
        except (OSError, asyncio.TimeoutError, RedisProbeError, UnsafeProbeURL) as exc:
            last_err = f"{host}: {type(exc).__name__} {exc}".strip()
            continue
    if target.get("password_withheld"):
        last_err = f"{last_err} ({PASSWORD_WITHHELD}: the host override is not approved)"
    return _fail("redis", last_err)


def _int(v: Any) -> Optional[int]:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _epoch(stamp: Any) -> Optional[int]:
    """Kubernetes RFC 3339 time to epoch seconds; None when absent or unreadable."""
    try:
        return int(dt.datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).timestamp()) if stamp else None
    except ValueError:
        return None


# ── 3. Worker health endpoints ───────────────────────────────────────────────


async def _probe_worker(member: str, role: str, hosts: list[str], verify: bool) -> dict:
    row = {"member": member, "role": role, "healthy": False, "ready": False, "latency_ms": None, "error": "",
           "host": ""}
    last = "unreachable"
    async with guarded_client(verify=verify, timeout=C.SAMPLE_TIMEOUT_SEC) as c:
        for host in hosts:
            base = f"http://{host}:{C.WORKER_HEALTH_PORT}/healthz"
            try:
                t0 = time.monotonic()
                h = await c.get(base)
                row["latency_ms"] = round((time.monotonic() - t0) * 1000, 1)
                row["host"] = host
                row["healthy"] = h.status_code < 400
                try:
                    rd = await c.get(base + "/readiness")
                    row["ready"] = rd.status_code < 400
                    if not row["ready"]:
                        row["error"] = f"readiness HTTP {rd.status_code}"
                except httpx.HTTPError as exc:
                    row["error"] = f"readiness {type(exc).__name__}"
                return row
            except httpx.HTTPError as exc:
                last = f"{host}: {type(exc).__name__}"
                continue
    row["error"] = last
    return row


async def sample_workers(inst: dict) -> dict:
    runtime = str(inst.get("runtime") or "external")
    ref = inst.get("deploy_ref") or {}
    if runtime == "docker" and (ref.get("bundle_id") or ref.get("compose_project")):
        try:
            members = await _docker_member_names(inst, {"worker", "webhook"})
        except Exception as exc:  # noqa: BLE001
            return _fail("worker", f"docker lookup failed: {exc}"[:200])
        if not members:
            return _fail("worker", "no running worker or webhook containers")
        verify = tls_verify_for_instance(inst)
        rows = await asyncio.gather(*(_probe_worker(m, r, hs, verify) for m, r, hs in members))
        return _sample("worker", workers=list(rows))
    if runtime == "kubernetes":
        try:
            return await _k8s_workers(ref)
        except Exception as exc:  # noqa: BLE001 - a cluster hiccup is a reason, not a crash
            return _fail("worker", f"kubernetes lookup failed: {exc}"[:200])
    return _fail("worker", "external instance: worker health ports are not reachable from here")


async def _k8s_workers(ref: dict) -> dict:
    """Worker and webhook pods of the release, with the worker Deployment's desired count.
    Up is the pod phase, ready is the pod's Ready condition (the chart's readiness probe is
    the worker's own /healthz/readiness). No port-forward and no request to the pods."""
    from backend.modules.k8s_mgr import clusters, helm, kubeconfig

    cluster = clusters.get_cluster(str(ref.get("cluster_id") or ""))
    if cluster is None:
        return _fail("worker", "cluster not registered")
    namespace = str(ref.get("namespace") or clusters.namespace_for(cluster, str(ref.get("release") or "")))
    with kubeconfig.session(cluster) as sess:
        work = await helm.workloads(sess, namespace)
    # A namespace can hold more than one n8n release: keep this release's pods when the label says whose they are.
    release = str(ref.get("release") or "")
    rows = (work.get("pods") or []) + (work.get("deployments") or [])
    labelled = release and any(r.get("instance") == release for r in rows)

    def mine(row: dict) -> bool:
        return not labelled or row.get("instance") == release

    rows = []
    for pod in work.get("pods") or []:
        if not mine(pod):
            continue
        role = str(pod.get("role") or "")
        if role not in ("worker", "webhook", "webhook-processor"):
            continue
        phase = str(pod.get("phase") or "")
        rows.append({"member": str(pod.get("name") or ""), "role": "worker" if role == "worker" else "webhook",
                     "healthy": phase == "Running", "ready": bool(pod.get("ready")), "latency_ms": None,
                     "error": "" if phase == "Running" else phase.lower(), "host": "",
                     "restarts": int(pod.get("restarts") or 0), "started_at": _epoch(pod.get("started"))})
    desired = sum(int(d.get("desired") or 0) for d in work.get("deployments") or []
                  if d.get("role") == "worker" and mine(d))
    if not rows and not desired:
        return _fail("worker", f"no worker pods or worker Deployment in namespace {namespace}")
    return _sample("worker", workers=rows, desired=desired)
