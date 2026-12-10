"""Per-role health for a managed n8n instance, whatever runs it.

Docker bundles and adopted compose projects are read from container state,
Kubernetes releases from Deployment readiness, external instances from a
`/healthz` poll. Every runtime reduces to the same rows so the fleet views
can show `main 1/1 · workers 2/2 · webhook 1/1` instead of one dot.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Optional

import httpx

from backend.net import guarded_client, tls_verify

logger = logging.getLogger(__name__)

ROLE_ORDER = ("proxy", "main", "webhook", "worker", "runners", "postgres", "redis", "sandbox-api", "sandbox-runner",
              "searxng")
_PROXY_IMAGE = re.compile(r"(^|/)(caddy|nginx|traefik)(:|@|$)")


def role_of_member(name: str) -> str:
    """Bundle member name to role: n8n -> main, worker-2 -> worker, runners-worker-1 -> runners,
    sandbox-runner-1 -> sandbox-runner, searxng -> searxng."""
    if name in ("n8n", "main"):
        return "main"
    for role in ("sandbox-api", "sandbox-runner", "searxng", "runners", "webhook", "worker", "postgres", "redis",
                 "proxy"):
        if name == role or name.startswith(f"{role}-"):
            return role
    return "other"


def _row(role: str, members: list[dict]) -> dict:
    ready = sum(1 for m in members if m.get("ready"))
    return {"role": role, "ready": ready, "desired": len(members), "members": members}


def _rows(members: list[dict]) -> list[dict]:
    by_role: dict[str, list[dict]] = {}
    for m in members:
        if m["role"] == "other":
            continue
        by_role.setdefault(m["role"], []).append(m)
    ordered = [r for r in ROLE_ORDER if r in by_role] + [r for r in by_role if r not in ROLE_ORDER]
    return [_row(r, by_role[r]) for r in ordered]


def _docker_member(name: str, role: str, info: dict) -> dict:
    state = info.get("State") or {}
    status = str(state.get("Status") or "")
    health = str(((state.get("Health") or {}).get("Status")) or "")
    return {
        "name": name,
        "role": role,
        "state": status,
        "health": health,
        "ready": status == "running" and health in ("", "healthy"),
        "restarts": int(state.get("RestartCount") or info.get("RestartCount") or 0),
    }


async def _docker_members(select) -> list[dict]:
    from backend.modules.docker_mgr import client as docker

    members: list[dict] = []
    for c in await docker.list_containers(all=True):
        picked = select(c)
        if not picked:
            continue
        name, role = picked
        try:
            info = await docker.inspect_container(c["id_full"])
        except RuntimeError:
            continue
        members.append(_docker_member(name, role, info))
    return members


async def _bundle(bundle_id: str) -> list[dict]:
    def select(c: dict) -> Optional[tuple[str, str]]:
        labels = c.get("labels") or {}
        if labels.get("ageniusdesk.bundle") != bundle_id:
            return None
        member = labels.get("ageniusdesk.bundle.member") or c.get("name", "")
        return member, role_of_member(member)

    return await _docker_members(select)


async def _compose(project: str) -> list[dict]:
    from backend.modules.docker_mgr import topology_probe as probe

    def select(c: dict) -> Optional[tuple[str, str]]:
        labels = c.get("labels") or {}
        if labels.get("com.docker.compose.project") != project:
            return None
        image = c.get("image", "")
        fam = probe._image_family(image)
        if fam == "n8n":
            # Command is only on inspect; the service name is the usual tell.
            svc = labels.get("com.docker.compose.service", "").lower()
            role = "worker" if "worker" in svc else "webhook" if "webhook" in svc else "main"
        elif fam in ("runners", "postgres", "redis"):
            role = fam
        elif _PROXY_IMAGE.search(image.lower()):
            role = "proxy"
        else:
            return None
        return c.get("name", ""), role

    return await _docker_members(select)


async def _kubernetes(ref: dict) -> list[dict]:
    from backend.modules.k8s_mgr import clusters, helm, kubeconfig

    cluster = clusters.get_cluster(str(ref.get("cluster_id") or ""))
    if cluster is None:
        raise ValueError("cluster not registered")
    namespace = str(ref.get("namespace") or clusters.namespace_for(cluster, str(ref.get("release") or "")))
    with kubeconfig.session(cluster) as sess:
        work = await helm.workloads(sess, namespace)
    members: list[dict] = []
    for p in work.get("pods") or []:
        role = str(p.get("role") or "main")
        role = {"runner": "runners"}.get(role, role)
        state = str(p.get("phase") or "").lower()
        members.append({"name": p.get("name"), "role": role, "state": state,
                        "health": "ready" if p.get("ready") else "", "ready": bool(p.get("ready")),
                        "restarts": int(p.get("restarts") or 0)})
        # The n8n chart runs the task runner as a sidecar of main and worker pods; give it its own row.
        for c in p.get("containers") or []:
            if role in ("main", "worker") and _is_runner_container(str(c.get("name") or "")):
                members.append({"name": f"{p.get('name')}/{c['name']}", "role": "runners", "state": state,
                                "health": "ready" if c.get("ready") else "", "ready": bool(c.get("ready")),
                                "restarts": int(c.get("restarts") or 0)})
    if members:
        return members
    # No pods listed (RBAC): fall back to Deployment counts.
    for d in work.get("deployments") or []:
        role = {"runner": "runners"}.get(str(d.get("role") or "main"), str(d.get("role") or "main"))
        for i in range(int(d.get("desired") or 0)):
            members.append({"name": f"{d.get('name')}-{i + 1}", "role": role, "state": "",
                            "health": "", "ready": i < int(d.get("ready") or 0), "restarts": 0})
    return members


def _is_runner_container(name: str) -> bool:
    return name in ("task-runner", "task-runners", "runner", "runners") or name.endswith("-task-runner")


async def probe_url(url: str, timeout_s: float = 5.0) -> tuple[bool, str]:
    """External runtime: n8n's /healthz."""
    target = url.rstrip("/") + "/healthz"
    try:
        async with guarded_client(verify=tls_verify(), timeout=timeout_s, follow_redirects=True) as c:
            r = await c.get(target)
        return r.status_code < 400, f"HTTP {r.status_code}"
    except httpx.HTTPError as exc:
        return False, type(exc).__name__


async def collect(inst: dict) -> dict:
    """Per-role rows for one instance record. Never raises; `ok: false` carries the reason."""
    runtime = str(inst.get("runtime") or "external")
    ref = inst.get("deploy_ref") or {}
    out: dict[str, Any] = {"instance_id": inst.get("id"), "runtime": runtime, "ok": True, "roles": []}
    try:
        if runtime == "docker" and (ref.get("bundle_id") or ref.get("compose_project")):
            from backend.modules.docker_mgr import client as docker

            host_id = str(ref.get("docker_host") or "local")
            out["docker_host"] = host_id
            with docker.using(host_id):
                if host_id != "local":
                    await docker.connect(host_id)
                if ref.get("bundle_id"):
                    out["source"] = "bundle"
                    members = await _bundle(str(ref["bundle_id"]))
                else:
                    out["source"] = "compose"
                    members = await _compose(str(ref["compose_project"]))
        elif runtime == "kubernetes":
            out["source"] = "kubernetes"
            members = await _kubernetes(ref)
        else:
            out["source"] = "url"
            ok, detail = await probe_url(str(inst.get("url") or ""))
            members = [{"name": "main", "role": "main", "state": detail, "health": "", "ready": ok, "restarts": 0}]
        out["roles"] = _rows(members)
        if not out["roles"]:
            out["ok"] = False
            out["error"] = "no members found"
    except Exception as exc:  # noqa: BLE001 - a health row must never take the view down
        logger.info("health rows for %s failed: %s", inst.get("id"), exc)
        out["ok"] = False
        out["error"] = str(exc)[:300]
    out["healthy"] = out["ok"] and all(r["ready"] >= r["desired"] for r in out["roles"])
    return out


def summary(rows: list[dict]) -> str:
    """'main 1/1 · worker 2/2 · webhook 1/1'."""
    return " · ".join(f"{r['role']} {r['ready']}/{r['desired']}" for r in rows)
