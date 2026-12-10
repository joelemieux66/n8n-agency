"""Kubernetes targets: cluster registry, values preview, deploy, releases."""

from __future__ import annotations

import asyncio
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from backend import audit
from backend import n8n_topology as nt
from backend.auth_gate import require_trusted_request
from backend.colors import Color
from backend.config import add_instance, get_instances, set_instance_topology
from backend.roles import require_install_admin

from . import adopt as adopt_mod
from . import clusters, deployer, helm, kubeconfig, values

router = APIRouter(
    prefix="/api/k8s", tags=["kubernetes"],
    dependencies=[Depends(require_trusted_request), Depends(require_install_admin)]
)


def _names(release: str, namespace: str = "") -> None:
    """400 for a release or namespace name Kubernetes would refuse, before it reaches a path or a command line."""
    try:
        helm.check_release(release)
        if namespace:
            helm.check_namespace(namespace)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class ClusterIn(BaseModel):
    name: str
    kubeconfig_ref: str = ""
    context: str = ""
    namespace_prefix: str = "n8n-"
    ingress_class: str = ""
    cert_issuer: str = ""
    cert_arn: str = ""
    storage_class: str = ""
    host_suffix: str = ""
    auth: str = "kubeconfig"
    aws_region: str = ""
    aws_cluster_name: str = ""
    aws_access_key_ref: str = ""
    aws_secret_key_ref: str = ""
    secrets: str = "managed"
    notes: str = ""
    extra: dict = {}


class DeployIn(BaseModel):
    cluster_id: str
    fields: dict[str, Any]


class ActionIn(BaseModel):
    revision: int = 0


class AdoptIn(BaseModel):
    namespace: str = ""


class RegisterIn(BaseModel):
    name: str = ""
    url: str = ""
    api_key: str
    color: Color = ""


def _cluster_or_404(cluster_id: str) -> clusters.Cluster:
    c = clusters.get_cluster(cluster_id)
    if c is None:
        raise HTTPException(status_code=404, detail="Cluster not found")
    return c


# ── status ───────────────────────────────────────────────────────────────────


@router.get("/status")
async def status():
    tools = await helm.tool_versions()
    return {
        "chart": values.CHART_REPO,
        "chart_version": values.CHART_VERSION,
        "tools": tools,
        "ready": bool(tools.get("helm", {}).get("available") and tools.get("kubectl", {}).get("available")),
        "clusters": len(clusters.list_clusters()),
    }


# ── clusters ─────────────────────────────────────────────────────────────────


@router.get("/clusters")
async def list_clusters():
    return {"clusters": clusters.export_public()}


@router.post("/clusters")
async def create_cluster(body: ClusterIn):
    try:
        c = clusters.add_cluster(body.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    audit.record("k8s.cluster.registered", cluster=c.id, auth=c.auth, ingress_class=c.ingress_class)
    return {"ok": True, "cluster": c.public()}


@router.put("/clusters/{cluster_id}")
async def edit_cluster(cluster_id: str, body: ClusterIn):
    try:
        c = clusters.update_cluster(cluster_id, body.model_dump())
    except KeyError:
        raise HTTPException(status_code=404, detail="Cluster not found") from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    audit.record("k8s.cluster.updated", cluster=c.id)
    return {"ok": True, "cluster": c.public()}


@router.delete("/clusters/{cluster_id}")
async def archive_cluster(cluster_id: str):
    if not clusters.archive_cluster(cluster_id):
        raise HTTPException(status_code=404, detail="Cluster not found")
    audit.record("k8s.cluster.archived", cluster=cluster_id)
    return {"ok": True}


@router.post("/clusters/{cluster_id}/test")
async def test_cluster(cluster_id: str):
    """Reach the API server and check what the credential may do in a probe namespace."""
    c = _cluster_or_404(cluster_id)
    probe_ns = clusters.namespace_for(c, "probe")
    try:
        with kubeconfig.session(c) as sess:
            info = await helm.cluster_info(sess)
            perms = {
                "create_namespace": await helm.can_i(sess, "create", "namespaces"),
                "create_secret": await helm.can_i(sess, "create", "secrets", probe_ns),
                "create_deployment": await helm.can_i(sess, "create", "deployments.apps", probe_ns),
                "create_ingress": await helm.can_i(sess, "create", "ingresses.networking.k8s.io", probe_ns),
                "cluster_admin": await helm.can_i(sess, "*", "*"),
            }
    except (ValueError, helm.ToolError, FileNotFoundError) as exc:
        audit.record("k8s.cluster.test", outcome="error", cluster=c.id, error=str(exc)[:300])
        return {"ok": False, "error": str(exc)[:600]}
    audit.record("k8s.cluster.test", cluster=c.id, cluster_admin=perms["cluster_admin"], **info)
    return {"ok": True, **info, "permissions": perms,
            "warning": "credential is cluster-admin; a namespace-scoped ServiceAccount is recommended"
            if perms["cluster_admin"] else ""}


@router.post("/kubeconfig/inspect")
async def inspect_kubeconfig(body: dict):
    """Non-secret facts about a pasted kubeconfig or a $ref, before it is saved."""
    text = str(body.get("text") or "")
    ref = str(body.get("ref") or "")
    if ref:
        from backend.config import resolve_ref

        text = resolve_ref(ref)
        if text.startswith("$"):
            raise HTTPException(status_code=404, detail="reference did not resolve")
    return kubeconfig.describe_kubeconfig(text)


# ── plan and deploy ──────────────────────────────────────────────────────────


@router.post("/plan")
async def plan(body: DeployIn):
    c = _cluster_or_404(body.cluster_id)
    try:
        return deployer.plan(c, body.fields)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/deploy")
async def start_deploy(body: DeployIn):
    c = _cluster_or_404(body.cluster_id)
    try:
        deployer.plan(c, body.fields)  # fail fast on a bad shape before anything streams
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    tools = await helm.tool_versions()
    if not (tools.get("helm", {}).get("available") and tools.get("kubectl", {}).get("available")):
        raise HTTPException(status_code=503, detail="helm and kubectl are not available in this image")
    deploy_id = deployer.new_deploy_id()
    deployer.register(deploy_id)
    asyncio.create_task(deployer.deploy(deploy_id, c, body.fields))
    return {"ok": True, "deploy_id": deploy_id, "progress": f"/api/containers/deploy/{deploy_id}/progress"}


# ── releases ─────────────────────────────────────────────────────────────────


@router.get("/clusters/{cluster_id}/releases")
async def list_releases(cluster_id: str):
    c = _cluster_or_404(cluster_id)
    try:
        with kubeconfig.session(c) as sess:
            rows = await helm.list_releases(sess)
    except (ValueError, helm.ToolError, FileNotFoundError) as exc:
        raise HTTPException(status_code=502, detail=str(exc)[:600]) from exc
    out = []
    for r in rows:
        if "n8n" not in str(r.get("chart", "")):
            continue
        rec = deployer.load_release_record(c.id, r.get("name", ""))
        out.append({**r, "managed": rec is not None, "topology": (rec or {}).get("topology"),
                    "summary": nt.from_dict((rec or {}).get("topology")).summary() if rec else ""})
    return {"releases": out}


@router.get("/clusters/{cluster_id}/releases/{release}")
async def release_status(cluster_id: str, release: str, namespace: str = ""):
    """`namespace` names where the release lives; without it, the record's, else the one helm lists it in.
    A release Agency did not deploy is not in the guessed `n8n-<release>` namespace."""
    _names(release, namespace)
    c = _cluster_or_404(cluster_id)
    rec = deployer.load_release_record(c.id, release)
    namespace = namespace or (rec or {}).get("namespace") or ""
    try:
        with kubeconfig.session(c) as sess:
            if not namespace:
                listed = [r for r in await helm.list_releases(sess) if r.get("name") == release]
                spaces = sorted({r.get("namespace", "") for r in listed})
                if len(spaces) > 1:
                    raise HTTPException(status_code=409, detail=(
                        f"Release '{release}' exists in several namespaces ({', '.join(spaces)}); "
                        "pass ?namespace= to pick one."))
                namespace = spaces[0] if spaces else clusters.namespace_for(c, release)
            hist = await helm.history(sess, release, namespace)
            work = await helm.workloads(sess, namespace)
    except (ValueError, helm.ToolError, FileNotFoundError) as exc:
        raise HTTPException(status_code=502, detail=str(exc)[:600]) from exc
    # The record and values Agency keeps are per release name: only the release in their namespace is theirs.
    if rec and (rec.get("namespace") or namespace) != namespace:
        rec = None
    values_yaml = ""
    p = deployer._values_dir(c.id, release) / "values.yaml"
    if rec is not None and p.exists():
        values_yaml = p.read_text(encoding="utf-8")
    return {"release": release, "namespace": namespace, "history": hist, **work,
            "record": rec, "values_yaml": values_yaml}


@router.post("/clusters/{cluster_id}/releases/{release}/rollback")
async def rollback_release(cluster_id: str, release: str, body: ActionIn):
    _names(release)
    c = _cluster_or_404(cluster_id)
    deploy_id = deployer.new_deploy_id()
    deployer.register(deploy_id)
    asyncio.create_task(deployer.run_action(deploy_id, c, release, "rollback", body.revision))
    return {"ok": True, "deploy_id": deploy_id}


@router.delete("/clusters/{cluster_id}/releases/{release}")
async def uninstall_release(cluster_id: str, release: str):
    _names(release)
    c = _cluster_or_404(cluster_id)
    deploy_id = deployer.new_deploy_id()
    deployer.register(deploy_id)
    asyncio.create_task(deployer.run_action(deploy_id, c, release, "uninstall"))
    return {"ok": True, "deploy_id": deploy_id}


@router.post("/clusters/{cluster_id}/releases/{release}/adopt")
async def adopt_release(cluster_id: str, release: str, body: AdoptIn):
    """Take over a release deployed outside the dashboard: read its values, record
    the topology, and make it manageable (status, register, rollback, upgrade)."""
    _names(release, body.namespace)
    c = _cluster_or_404(cluster_id)
    try:
        out = await adopt_mod.adopt(c, release, body.namespace)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)[:600]) from exc
    except (helm.ToolError, FileNotFoundError) as exc:
        raise HTTPException(status_code=502, detail=str(exc)[:600]) from exc
    audit.record("k8s.release.adopted", cluster=c.id, release=release, namespace=out["namespace"])
    return {"ok": True, **out}


@router.post("/clusters/{cluster_id}/releases/{release}/register")
async def register_release(cluster_id: str, release: str, body: RegisterIn):
    """Register the release as an n8n instance (runtime kubernetes) with the operator's API key."""
    import secrets as _secrets

    _names(release)
    c = _cluster_or_404(cluster_id)
    rec = deployer.load_release_record(c.id, release)
    if rec is None:
        raise HTTPException(status_code=404, detail="No release record; deploy through the dashboard first")
    host = (rec.get("spec") or {}).get("host", "")
    url = body.url.rstrip("/") or (f"{values.protocol_for(c, values.ReleaseSpec(release=release, host=host))}://{host}"
                                   if host else "")
    if not url:
        raise HTTPException(status_code=400, detail="url is required when the release has no ingress host")
    existing: Optional[dict] = next((i for i in get_instances() if i.get("url", "").rstrip("/") == url), None)
    deploy_ref = {"cluster_id": c.id, "namespace": rec.get("namespace"), "release": release}
    if existing:
        set_instance_topology(existing["id"], rec.get("topology"), runtime="kubernetes", deploy_ref=deploy_ref)
        return {"ok": True, "instance_id": existing["id"], "updated": True}
    inst = {
        "id": _secrets.token_hex(8), "name": body.name or release, "url": url, "api_key": body.api_key,
        "color": body.color, "runtime": "kubernetes", "topology": rec.get("topology"), "deploy_ref": deploy_ref,
    }
    add_instance(inst)
    audit.record("k8s.release.registered", cluster=c.id, release=release, instance_id=inst["id"])
    return {"ok": True, "instance_id": inst["id"], "updated": False}
