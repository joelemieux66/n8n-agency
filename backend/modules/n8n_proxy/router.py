"""n8n proxy API routes — multi-instance support."""

import asyncio
import json
import logging
import re
import secrets
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import urlsplit, urlunsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel

from backend import audit, n8n_capabilities, n8n_keys, n8n_session
from backend import n8n_topology as nt
from backend.auth_gate import require_role, require_trusted_request
from backend.colors import Color
from backend.config import (
    add_instance,
    decrypt_value,
    get_active_instance,
    get_active_instance_id,
    get_default_instance_id,
    get_instance_by_id,
    get_instances,
    is_configured,
    remove_instance,
    set_active_instance,
    set_instance_topology,
    set_instance_workspace,
    update_instance,
    use_instance,
    workspace_of,
)
from backend.modules.n8n_proxy import client
from backend.roles import authorize_secret_references, require_install_admin
from backend.workspaces import check_workspace, current_workspace, home_workspace, scope_filter, workspace_visible

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/n8n", tags=["n8n"],
    dependencies=[Depends(require_trusted_request), Depends(current_workspace), Depends(require_role("viewer"))],
)


async def authorized_active_instance(workspace: str = Depends(current_workspace)):
    """Pin one authorized target and its credentials through all upstream calls."""
    instance = get_active_instance()
    if instance == {} and is_configured():
        raise HTTPException(status_code=404, detail="Instance not found")
    if not instance:
        raise HTTPException(status_code=503, detail="No n8n instances configured")
    visible = scope_filter(workspace)
    if visible is not None and instance["id"] not in visible:
        raise HTTPException(status_code=404, detail="Instance not found")
    with use_instance(instance):
        yield


active_router = APIRouter(dependencies=[Depends(authorized_active_instance)])
operator = Depends(require_role("operator"))
admin = Depends(require_role("admin"))


# ── Models ───────────────────────────────────────────────────────────────────


class InstanceRequest(BaseModel):
    name: str
    url: str
    api_key: str
    color: Color = ""
    # Optional UI login for this n8n instance. Used on the beta LXC fleet where
    # AgeniusDesk provisions n8n with a known owner account and we want the
    # tester to be able to see/copy the creds without SSHing into the LXC.
    # Empty string or omitted = no stored login.
    owner_email: str = ""
    owner_password: str = ""
    # Optional public-facing URL used by the browser when the stored `url` is
    # a compose-internal hostname (e.g. http://n8n-prod:5678 is only reachable
    # from the dashboard container — testers need the mapped host port).
    login_url: str = ""
    # Where the instance runs and what it looks like inside (spec 2026-09-07).
    # Omitted on PUT means keep the stored values.
    runtime: Optional[str] = None
    topology: Optional[dict] = None
    deploy_ref: Optional[dict] = None


def _topology_refs(topo: "nt.Topology") -> list[str]:
    """Every secret reference a topology carries. The collectors and probes resolve
    them against the installation's store, whichever org owns the instance."""
    a = topo.assistant
    refs = [topo.database.password_ref, topo.redis.password_ref, a.api_key_ref,
            a.daytona_api_key_ref, a.model_api_key_ref, a.brave_api_key_ref]
    return [r for r in refs if r]


async def _topology_fields(req: "InstanceRequest", request: Request) -> dict:
    """Validate and normalise the topology part of a request; only present keys are returned.

    Where an instance runs (`runtime`, `deploy_ref`) names the installation's own
    Docker hosts and clusters, and a topology may name its secrets, so both need
    installation authority. A plain topology of an external instance does not.
    """
    out: dict = {}
    if req.runtime is not None:
        if req.runtime not in nt.RUNTIMES:
            raise HTTPException(status_code=400, detail=f"runtime must be one of {list(nt.RUNTIMES)}")
        out["runtime"] = req.runtime
    if req.topology is not None:
        topo = nt.from_dict(req.topology)
        problems = topo.validate()
        if problems:
            raise HTTPException(status_code=400, detail={"message": "Invalid topology", "problems": problems})
        await authorize_secret_references(request, *_topology_refs(topo))
        out["topology"] = nt.to_dict(topo)
    if req.deploy_ref is not None:
        out["deploy_ref"] = req.deploy_ref
    if req.deploy_ref is not None or req.runtime not in (None, "external"):
        await require_install_admin(request)
    return out


def _topology_view(inst: dict) -> dict:
    stored = inst.get("topology")
    summary = nt.from_dict(stored).summary() if stored else ""
    return {
        "runtime": inst.get("runtime") or "external",
        "topology": stored,
        "topology_summary": summary,
        "deploy_ref": inst.get("deploy_ref"),
    }


class TriggerRequest(BaseModel):
    payload: Optional[dict] = None


class ActiveRequest(BaseModel):
    active: bool


def _check_configured():
    if not is_configured():
        raise HTTPException(status_code=503, detail="No n8n instances configured. Add one first.")


# ── Instance management ──────────────────────────────────────────────────────


@router.get("/fleet/health")
async def fleet_health(exec_limit: int = 50, limit: int = 0, workspace: str = Depends(current_workspace)):
    """Workflow health rolled up across the workspace's instances; a degraded instance is reported, not fatal.

    `limit` > 0 reads only the first N instances (`partial` says so); the Fleet view uses it for its first screen."""
    return await client.fleet_health(exec_limit=max(1, min(exec_limit, 250)), scope=scope_filter(workspace),
                                     limit=max(0, limit))


@router.get("/instances")
async def list_instances(workspace: str = Depends(current_workspace)):
    """List the configured n8n instances in the caller's workspace (all by default)."""
    ids = scope_filter(workspace)
    instances = [i for i in get_instances() if ids is None or i["id"] in ids]
    active_id = get_active_instance_id()
    # The installation default is named only when the caller can see that instance.
    default_id = get_default_instance_id()
    if default_id not in {i["id"] for i in instances}:
        default_id = ""
    safe = []
    for inst in instances:
        # Build a safe hint for the API key
        raw_key = inst.get("api_key", "")
        if raw_key.startswith("$"):
            key_hint = raw_key  # Show $VAR_NAME reference
        else:
            resolved = decrypt_value(raw_key)
            key_hint = resolved[:4] + "..." + resolved[-3:] if len(resolved) > 8 else "configured"
        # `url` is what the dashboard's backend uses to talk to n8n — on the
        # beta LXC fleet that's a compose-internal hostname (e.g.
        # http://n8n-prod:5678) which a browser cannot resolve. `login_url`,
        # when present, is the browser-reachable URL set at provision time.
        # Frontends should prefer login_url for any href/window.open.
        safe.append(
            {
                "id": inst["id"],
                "name": inst["name"],
                "url": inst["url"],
                "login_url": inst.get("login_url", ""),
                "color": inst.get("color", ""),
                "active": inst["id"] == active_id,
                "default": inst["id"] == default_id,
                "key_hint": key_hint,
                "has_login": bool(inst.get("owner_email") and inst.get("owner_password")),
                "workspace_id": workspace_of(inst),
                "event_source": inst.get("event_source") or "poll",
                "capabilities": inst.get("capabilities") or None,
                "agd_key_label": inst.get("agd_key_label") or "",
                # Registered by scripts/fleet-sim.sh: a synthetic instance served by the fleet simulator.
                "simulated": bool(inst.get("simulated")),
                **_topology_view(inst),
            }
        )
    return {"instances": safe, "active_id": active_id, "default_id": default_id, "workspace": workspace,
            "fleet_wide": ids is None}


@router.post("/instances", dependencies=[operator])
async def create_instance(req: InstanceRequest, request: Request, workspace: str = Depends(current_workspace)):
    """Add a new n8n instance in the caller's scope (the org's first workspace under `all`) and test the connection."""
    await authorize_secret_references(request, req.url, req.login_url, req.api_key, req.owner_password)
    inst = {
        "id": secrets.token_hex(8),
        "name": req.name,
        "url": req.url.rstrip("/"),
        "api_key": req.api_key,
        "color": req.color,
        "owner_email": req.owner_email,
        "owner_password": req.owner_password,
        "login_url": req.login_url.rstrip("/"),
        "workspace_id": home_workspace(workspace),
        **(await _topology_fields(req, request)),
    }

    # Test connection before saving
    result = await client.test_connection_with(inst["url"], inst["api_key"])
    if not result["connected"]:
        raise HTTPException(
            status_code=400,
            detail={
                "message": result.get("message") or "Could not connect to n8n.",
                "error_class": result.get("error_class", "generic"),
            },
        )

    add_instance(inst)

    # Best-effort install of the global error handler into the new instance.
    error_handler = None
    try:
        from backend.modules.errors.router import handler_dashboard_url, install_handler_into
        error_handler = await install_handler_into(inst, dashboard_url=handler_dashboard_url(request))
    except Exception as e:  # pragma: no cover - install is best-effort
        logger.warning("error-handler auto-install for %s failed: %s", inst["name"], e)

    capabilities = await _refresh_capabilities_quietly(inst["id"])
    return {
        "error_handler": error_handler,
        "success": True,
        "instance": {"id": inst["id"], "name": inst["name"], "url": inst["url"]},
        "capabilities": capabilities,
    }


@router.put("/instances/{instance_id}", dependencies=[operator])
async def edit_instance(instance_id: str, req: InstanceRequest, request: Request):
    """Update an existing instance."""
    await authorize_secret_references(request, req.url, req.login_url, req.api_key, req.owner_password)
    updates = {
        "name": req.name,
        "url": req.url.rstrip("/"),
        "api_key": req.api_key,
        "color": req.color,
        "owner_email": req.owner_email,
        "owner_password": req.owner_password,
        "login_url": req.login_url.rstrip("/"),
        **(await _topology_fields(req, request)),
    }
    before = get_instance_by_id(instance_id) or {}
    if before and req.url.rstrip("/") != decrypt_value(before.get("url", "")).rstrip("/"):
        if not req.api_key or (before.get("owner_password") and not req.owner_password):
            raise HTTPException(status_code=400, detail="Re-enter credentials when changing the instance URL")
    if not update_instance(instance_id, updates):
        raise HTTPException(status_code=404, detail="Instance not found")
    # A new key or URL can change what the instance answers; re-probe.
    old_key = before.get("api_key", "")
    key_changed = bool(req.api_key) and req.api_key not in (old_key, decrypt_value(old_key))
    if key_changed or updates["url"] != decrypt_value(before.get("url", "")):
        await _refresh_capabilities_quietly(instance_id)
    return {"success": True}


async def _refresh_capabilities_quietly(instance_id: str) -> Optional[dict]:
    """Best-effort capability refresh; never fails the calling route."""
    try:
        return await n8n_capabilities.refresh_capabilities(instance_id)
    except Exception as e:
        logger.warning("capability refresh for %s failed: %s", instance_id, e)
        return None


class MintKeyRequest(BaseModel):
    label: str = n8n_keys.DEFAULT_LABEL
    expires_days: Optional[int] = None


@router.post("/instances/{instance_id}/api-key/mint", dependencies=[Depends(require_role("operator"))])
async def mint_instance_key(instance_id: str, req: MintKeyRequest, workspace: str = Depends(current_workspace)):
    """Mint a scoped API key for AGD over the owner session and store it as the instance key."""
    ids = scope_filter(workspace)
    inst = get_instance_by_id(instance_id)
    if not inst or (ids is not None and instance_id not in ids):
        raise HTTPException(status_code=404, detail="Instance not found")
    if not n8n_session.has_login(inst):
        raise HTTPException(status_code=409, detail="No n8n owner login stored for this instance")
    label = (req.label or n8n_keys.DEFAULT_LABEL).strip()[:64]
    try:
        out = await n8n_keys.install(instance_id, label, req.expires_days)
    except n8n_session.SessionUnavailable as e:
        raise HTTPException(status_code=409, detail=str(e))
    except RuntimeError as e:
        raise HTTPException(status_code=502, detail=str(e))
    audit.record("n8n.api_key.minted", instance_id=instance_id, label=label, scopes=out["scopes"], key_id=out["key_id"])
    return {"success": True, **out}


@router.get("/instances/{instance_id}/capabilities")
async def get_instance_capabilities(instance_id: str, workspace: str = Depends(current_workspace)):
    """Stored capability record for one instance; null until first probed."""
    ids = scope_filter(workspace)
    inst = get_instance_by_id(instance_id)
    if not inst or (ids is not None and instance_id not in ids):
        raise HTTPException(status_code=404, detail="Instance not found")
    return {"instance_id": instance_id, "capabilities": inst.get("capabilities") or None}


@router.post("/instances/{instance_id}/capabilities/refresh", dependencies=[Depends(require_role("operator"))])
async def refresh_instance_capabilities(instance_id: str, workspace: str = Depends(current_workspace)):
    """Re-probe the instance's edition, key scopes and licensed endpoints."""
    ids = scope_filter(workspace)
    if ids is not None and instance_id not in ids:
        raise HTTPException(status_code=404, detail="Instance not found")
    caps = await n8n_capabilities.refresh_capabilities(instance_id)
    if caps is None:
        raise HTTPException(status_code=404, detail="Instance not found")
    audit.record("n8n.capabilities.refresh", instance_id=instance_id, licensed=caps.get("licensed"))
    return {"success": True, "capabilities": caps}


class WorkspaceMove(BaseModel):
    workspace_id: str


@router.put("/instances/{instance_id}/workspace", dependencies=[Depends(require_role("operator"))])
async def move_instance(instance_id: str, req: WorkspaceMove, request: Request):
    """Move an instance into a workspace. The only thing that reassigns one:
    a silent reassignment is how a client's errors end up in another client's
    view. Both ends stay inside the caller's org."""
    inst = get_instance_by_id(instance_id)
    if inst is None or not workspace_visible(workspace_of(inst)):
        raise HTTPException(status_code=404, detail="Instance not found")
    check_workspace(req.workspace_id)
    ctx = request.scope.get("agd_session")
    if ctx:
        from backend.auth.access import workspace_role

        if workspace_role(ctx, req.workspace_id) not in {"operator", "admin"}:
            raise HTTPException(status_code=403, detail="Destination workspace requires operator access")
    try:
        moved = set_instance_workspace(instance_id, req.workspace_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not moved:
        raise HTTPException(status_code=404, detail="Instance not found")
    audit.record("instance.workspace.moved", instance_id=instance_id, workspace_id=req.workspace_id)
    return {"success": True, "workspace_id": req.workspace_id}


@router.get("/instances/{instance_id}/topology")
async def get_instance_topology(instance_id: str, refresh: bool = Query(default=False)):
    """The instance's topology: stored, or derived from the managed Docker
    bundle serving its URL (and then stored). `refresh=true` re-derives for a
    Docker-runtime instance. 404 when nothing is stored and no bundle matches."""
    inst = next((i for i in get_instances() if i["id"] == instance_id), None)
    if inst is None:
        raise HTTPException(status_code=404, detail="Instance not found")
    runtime = inst.get("runtime") or "external"
    stored = inst.get("topology")
    derive = stored is None or (refresh and runtime in ("external", "docker"))
    if derive:
        from backend.modules.docker_mgr import topology_probe

        found = await topology_probe.derive_for_instance(inst)
        if found is not None:
            topo, deploy_ref = found
            stored = nt.to_dict(topo)
            runtime = "docker"
            set_instance_topology(instance_id, stored, runtime=runtime, deploy_ref=deploy_ref)
            inst = {**inst, "topology": stored, "runtime": runtime, "deploy_ref": deploy_ref}
            source = "derived"
        elif stored is None:
            raise HTTPException(
                status_code=404,
                detail="No topology recorded and no managed n8n bundle answers this instance's URL",
            )
        else:
            source = "stored"
    else:
        source = "stored"
    return {"instance_id": instance_id, "source": source, **_topology_view(inst)}


@router.post("/instances/{instance_id}/assistant/probe", dependencies=[Depends(require_install_admin)])
async def probe_instance_assistant(instance_id: str, network: str = Query(default="")):
    """Round trip through the instance's AI Assistant sandbox: create, execute, delete.
    Bundled sandbox: on the bundle network with the minted key. External: the stored
    URL and key reference, from the Docker host's default network unless `network` names one."""
    inst = next((i for i in get_instances() if i["id"] == instance_id), None)
    if inst is None:
        raise HTTPException(status_code=404, detail="Instance not found")
    topo = nt.from_dict(inst.get("topology"))
    a = topo.assistant
    if a.kind not in ("n8n-sandbox", "external"):
        raise HTTPException(status_code=400, detail=f"instance has no probeable sandbox (assistant kind {a.kind!r})")
    from backend.modules.docker_mgr import bundle as bundle_mod
    from backend.modules.docker_mgr import client as docker
    from backend.modules.docker_mgr import sandbox_probe

    ref = inst.get("deploy_ref") or {}
    host_id = str(ref.get("docker_host") or "local")
    with docker.using(host_id):
        if host_id != "local":
            await docker.connect(host_id)
        # The probe runs as a container: no engine, no probe.
        if not await docker.ping():
            raise HTTPException(status_code=503, detail="Docker daemon unreachable: the probe runs as a container")
        if a.kind == "n8n-sandbox":
            if not ref.get("bundle_id"):
                raise HTTPException(status_code=400, detail="bundled sandbox but the instance has no bundle id")
            template_id, instance_name = bundle_mod.parse_bundle_id(str(ref["bundle_id"]))
            result = await sandbox_probe.probe_bundle(template_id, instance_name, api_key_ref=a.api_key_ref)
        else:
            from backend import config as cfg

            key = cfg.resolve_ref(a.api_key_ref) if a.api_key_ref else ""
            if not key or key.startswith("$"):
                raise HTTPException(status_code=400, detail="the external sandbox API key reference does not resolve")
            result = await sandbox_probe.run_probe(docker._get_client(), service_url=a.service_url, api_key=key,
                                                   network=network or None)
    audit.record("sandbox.probe", instance=instance_id, ok=bool(result.get("ok")))
    return result


@router.get("/instances/{instance_id}/health")
async def get_instance_health(instance_id: str):
    """Per-role readiness (main, worker, webhook, runners, postgres, redis, proxy)
    for the instance's runtime: bundle or compose containers, Kubernetes pods,
    or a /healthz poll for an external URL."""
    inst = next((i for i in get_instances() if i["id"] == instance_id), None)
    if inst is None:
        raise HTTPException(status_code=404, detail="Instance not found")
    from backend.modules.health import roles

    out = await roles.collect(inst)
    out["summary"] = roles.summary(out["roles"])
    return out


# The most instances one batch health read answers, and how many it probes at once.
HEALTH_BATCH_MAX = 100
HEALTH_BATCH_CONCURRENCY = 16


@router.get("/instances-health")
async def get_instances_health(ids: str = "", workspace: str = Depends(current_workspace)):
    """Per-role readiness for several instances in one read: `ids` is a comma-separated list.

    The views ask for the rows on screen at once instead of one request per row. Probes run
    16 at a time; an instance outside the workspace or unknown is left out of `results`.
    """
    from backend.modules.health import roles

    wanted = list(dict.fromkeys(x.strip() for x in ids.split(",") if x.strip()))[:HEALTH_BATCH_MAX]
    visible = scope_filter(workspace)
    insts = [i for i in map(get_instance_by_id, wanted) if i and (visible is None or i["id"] in visible)]
    sem = asyncio.Semaphore(HEALTH_BATCH_CONCURRENCY)

    async def one(inst: dict) -> tuple[str, dict]:
        async with sem:
            out = await roles.collect(inst)
        out["summary"] = roles.summary(out["roles"])
        return inst["id"], out

    return {"results": dict(await asyncio.gather(*(one(i) for i in insts)))}


def _browser_address(stored: str) -> str:
    """A stored instance address as scheme, host, port and path, or "" when it is not an http(s) URL.

    A `$NAME` reference or an encrypted value is resolved first. Userinfo, query
    and fragment never leave: only the address does.
    """
    try:
        parts = urlsplit(decrypt_value(stored or "").strip())
        host, port = parts.hostname, parts.port
    except ValueError:
        return ""
    if parts.scheme.lower() not in ("http", "https") or not host:
        return ""
    netloc = f"[{host}]" if ":" in host else host
    if port:
        netloc += f":{port}"
    return urlunsplit((parts.scheme.lower(), netloc, parts.path.rstrip("/"), "", ""))


@router.get("/instances/{instance_id}/login")
async def get_instance_login(instance_id: str):
    """Browser entry point for the user's own n8n login: the address only, with any reference resolved."""
    inst = get_instance_by_id(instance_id)
    if not inst or not inst.get("owner_email") or not inst.get("owner_password"):
        raise HTTPException(status_code=404, detail="No stored login for this instance")
    url = _browser_address(inst.get("login_url") or inst["url"])
    if not url:
        # The stored value is never echoed: a reference may name something that is not an address.
        raise HTTPException(status_code=404, detail="The instance address does not resolve to an http(s) URL")
    return {"url": url}


class RenameRequest(BaseModel):
    name: str


@router.patch("/instances/{instance_id}", dependencies=[Depends(require_role("operator"))])
async def rename_instance(instance_id: str, req: RenameRequest):
    """Rename an instance. Name only; every other field is untouched."""
    name = req.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Name cannot be empty")
    if not update_instance(instance_id, {"name": name}):
        raise HTTPException(status_code=404, detail="Instance not found")
    audit.record("instance.renamed", instance_id=instance_id, name=name)
    return {"success": True, "name": name}


class RotateKeyRequest(BaseModel):
    api_key: str


@router.post("/instances/{instance_id}/rotate-key", dependencies=[Depends(require_role("operator"))])
async def rotate_instance_key(instance_id: str, req: RotateKeyRequest, request: Request):
    """Swap the stored n8n API key after the new key connects. The old key is never returned or logged."""
    inst = next((i for i in get_instances() if i["id"] == instance_id), None)
    if not inst:
        raise HTTPException(status_code=404, detail="Instance not found")
    api_key = req.api_key.strip()
    await authorize_secret_references(request, api_key)
    if not api_key:
        raise HTTPException(status_code=400, detail="API key cannot be empty")
    url = decrypt_value(inst.get("url", ""))
    result = await client.test_connection_with(url, api_key)
    if not result["connected"]:
        raise HTTPException(
            status_code=400,
            detail={
                "message": result.get("message") or "The new key could not connect. The stored key was not changed.",
                "error_class": result.get("error_class", "generic"),
            },
        )
    update_instance(instance_id, {"api_key": api_key})
    audit.record("instance.key_rotated", instance_id=instance_id)
    key_hint = "..." + api_key[-4:] if len(api_key) > 8 else "configured"
    await _refresh_capabilities_quietly(instance_id)
    return {"success": True, "key_hint": key_hint}


@router.delete("/instances/{instance_id}", dependencies=[operator])
async def delete_instance(instance_id: str, request: Request, response: Response):
    """Remove an n8n instance."""
    from backend.auth import sessions

    if not remove_instance(instance_id):
        raise HTTPException(status_code=404, detail="Instance not found")
    if request.cookies.get(sessions.INSTANCE_COOKIE) == instance_id:
        sessions.clear_instance_cookie(response)
    return {"success": True}


@router.post("/instances/{instance_id}/activate")
async def activate_instance(instance_id: str, request: Request, response: Response):
    """Set an instance as the active one."""
    if request.scope.get("agd_session"):
        from backend.auth import sessions

        sessions.set_instance_cookie(response, instance_id)
    else:
        user = await require_role("operator")(request)
        if not set_active_instance(instance_id):
            raise HTTPException(status_code=404, detail="Instance not found")
        with audit.with_actor(user):
            audit.record("instance.default_set", instance_id=instance_id, via="activate")
    return {"success": True, "active_id": instance_id}


@router.post("/instances/{instance_id}/default", dependencies=[Depends(require_install_admin)])
async def set_default_instance(instance_id: str, request: Request):
    """Make an instance the installation default: what API keys, the dashboard MCP token and unattributed error
    webhooks target. A session's own selection is not changed."""
    from backend.auth_gate import current_user

    if not set_active_instance(instance_id):
        raise HTTPException(status_code=404, detail="Instance not found")
    with audit.with_actor(await current_user(request)):
        audit.record("instance.default_set", instance_id=instance_id, via="default")
    return {"success": True, "default_id": instance_id}


# Legacy setup endpoint — creates first instance
@router.post("/setup", dependencies=[Depends(require_install_admin)])
async def setup(req: InstanceRequest):
    """Legacy setup — adds as first instance."""
    inst = {
        "id": secrets.token_hex(8),
        "name": req.name if req.name else req.url.split("//")[-1].split(".")[0],
        "url": req.url.rstrip("/"),
        "api_key": req.api_key,
        "color": req.color,
    }
    result = await client.test_connection_with(inst["url"], inst["api_key"])
    if not result["connected"]:
        raise HTTPException(
            status_code=400,
            detail={
                "message": result.get("message") or "Could not connect to n8n.",
                "error_class": result.get("error_class", "generic"),
            },
        )
    add_instance(inst)
    return {"success": True, "n8n_url": inst["url"]}


@active_router.get("/test")
async def test_connection():
    """Test active n8n connection."""
    _check_configured()
    return await client.test_connection()


class TestCredsRequest(BaseModel):
    url: str
    api_key: str


@router.post("/test-creds", dependencies=[operator])
async def test_creds(req: TestCredsRequest, request: Request):
    """Test a URL+API-key pair without saving. Used by the setup wizard."""
    await authorize_secret_references(request, req.url, req.api_key)
    return await client.test_connection_with(req.url.rstrip("/"), req.api_key)


# ── Workflow & execution proxies ─────────────────────────────────────────────


@active_router.get("/workflows")
async def list_workflows(active_only: bool = False, name_contains: str = "", limit: int = 50, cursor: str = ""):
    _check_configured()
    return await client.list_workflows(active_only, name_contains, limit, cursor)


@active_router.get("/workflows/{workflow_id}")
async def get_workflow(workflow_id: str):
    _check_configured()
    result = await client.get_workflow(workflow_id)
    if not result:
        raise HTTPException(status_code=404, detail="Workflow not found")
    return result


@active_router.post("/workflows/{workflow_id}/trigger", dependencies=[operator])
async def trigger_workflow(workflow_id: str, req: TriggerRequest = TriggerRequest()):
    _check_configured()
    return await client.trigger_workflow(workflow_id, req.payload)


@active_router.post("/workflows/{workflow_id}/inject-trigger", dependencies=[operator])
async def inject_dashboard_trigger(workflow_id: str):
    _check_configured()
    return await client.inject_dashboard_trigger(workflow_id)


@active_router.delete("/workflows/{workflow_id}/inject-trigger", dependencies=[operator])
async def remove_dashboard_trigger(workflow_id: str):
    _check_configured()
    return await client.remove_dashboard_trigger(workflow_id)


@active_router.post("/workflows/{workflow_id}/active", dependencies=[operator])
async def set_active(workflow_id: str, req: ActiveRequest):
    _check_configured()
    return await client.set_workflow_active(workflow_id, req.active)


@active_router.delete("/workflows/archived", dependencies=[operator])
async def delete_archived_workflows():
    """Hard-delete every workflow flagged isArchived=true on the active n8n instance.

    Returns {success, deleted, failed, errors[], items[]}. Partial failures don't abort.
    """
    _check_configured()
    return await client.delete_archived_workflows()


@active_router.delete("/workflows/{workflow_id}", dependencies=[operator])
async def delete_workflow(workflow_id: str):
    """Hard-delete a workflow from the active n8n instance."""
    _check_configured()
    return await client.delete_workflow(workflow_id)


@active_router.get("/executions")
async def list_executions(workflow_id: str = "", status: str = "", limit: int = 20, cursor: str = ""):
    _check_configured()
    result = await client.list_executions(workflow_id, status, limit, cursor)
    # Mark green runs Observe flagged as silent failures.
    execs = result.get("executions", []) if isinstance(result, dict) else []
    try:
        from backend.config import get_active_instance_id
        from backend.modules.observability import storage as otel_storage

        silent_ids = await otel_storage.silent_execution_ids(
            [e.get("id") for e in execs if e.get("id")], get_active_instance_id()
        )
    except Exception as exc:  # noqa: BLE001 - the verdict is an overlay, never a failure
        logger.debug("silent-failure overlay skipped: %s", exc)
        silent_ids = set()
    for e in execs:
        e["silent"] = e.get("id") in silent_ids
    return result


@active_router.get("/executions/{execution_id}")
async def get_execution(execution_id: str):
    _check_configured()
    result = await client.get_execution(execution_id)
    if not result:
        raise HTTPException(status_code=404, detail="Execution not found")
    return result


@active_router.post("/import", dependencies=[operator])
async def import_workflow(body: dict):
    """Import a workflow JSON into the active n8n instance.

    Accepts either:
      - A raw workflow JSON (legacy shape)
      - `{workflow: {...}, name_override?: str, tags?: [str]}` (new shape)

    The new shape is distinguished by presence of a `workflow` key containing
    a dict with `nodes` (which is the actual workflow structure).
    """
    _check_configured()
    name_override = None
    tags: list[str] = []
    workflow = body
    inner = body.get("workflow") if isinstance(body, dict) else None
    if isinstance(inner, dict) and "nodes" in inner:
        workflow = inner
        name_override = body.get("name_override")
        raw_tags = body.get("tags") or []
        if isinstance(raw_tags, list):
            tags = [str(t).strip() for t in raw_tags if str(t).strip()]
    return await client.import_workflow(workflow, name_override=name_override, tags=tags)


# ── n8n User Management ─────────────────────────────────────────────────────


class InviteN8nUser(BaseModel):
    email: str
    role: str = "global:member"


@active_router.get("/users", dependencies=[admin])
async def list_n8n_users():
    """List users on the active n8n instance."""
    _check_configured()
    users = await client.list_n8n_users()
    return {"users": users}


@active_router.post("/users/invite", dependencies=[admin])
async def invite_n8n_user(req: InviteN8nUser):
    """Invite a user to the active n8n instance."""
    _check_configured()
    return await client.invite_n8n_user(req.email, req.role)


@active_router.delete("/users/{user_id}", dependencies=[admin])
async def delete_n8n_user(user_id: str, transfer_to: str = ""):
    """Delete a user from the active n8n instance."""
    _check_configured()
    return await client.delete_n8n_user(user_id, transfer_to)


# ── Export & Backup ──────────────────────────────────────────────────────────


@active_router.get("/workflows/{workflow_id}/export")
async def export_workflow(workflow_id: str):
    """Export a single workflow as JSON."""
    _check_configured()
    result = await client.export_workflow(workflow_id)
    if not result:
        raise HTTPException(status_code=404, detail="Workflow not found")
    return result


@active_router.get("/export/all")
async def export_all(active_only: bool = False):
    """Export all workflows as a JSON array."""
    _check_configured()
    workflows = await _export_all_or_502(active_only)
    return {"workflows": workflows, "count": len(workflows)}


async def _export_all_or_502(active_only: bool) -> list[dict]:
    """Every workflow of the active instance, or a 502 that says n8n did not answer (never a partial list)."""
    try:
        return await client.export_all_workflows(active_only)
    except httpx.HTTPStatusError as exc:
        raise HTTPException(status_code=502, detail=f"n8n refused the export (HTTP {exc.response.status_code})")
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"n8n did not answer the export: {type(exc).__name__}")


def backup_name_part(name: str) -> str:
    """Instance name as part of a download filename: a-z, 0-9, dot, dash and underscore only."""
    return re.sub(r"[^a-z0-9._-]+", "-", str(name).lower()).strip("-.") or "n8n"


@active_router.get("/backup")
async def backup(active_only: bool = False):
    """Download a full backup as a JSON file with metadata."""
    _check_configured()
    workflows = await _export_all_or_502(active_only)
    active_inst = get_active_instance()

    backup_data = {
        "backup_version": "1.0",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "instance": {
            "name": active_inst["name"] if active_inst else "unknown",
            "url": active_inst["url"] if active_inst else "",
        },
        "workflow_count": len(workflows),
        "active_only": active_only,
        "workflows": workflows,
    }

    instance_name = backup_name_part(active_inst["name"] if active_inst else "n8n")
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    filename = f"n8n-backup-{instance_name}-{timestamp}.json"

    return Response(
        content=json.dumps(backup_data, indent=2),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


router.include_router(active_router)
