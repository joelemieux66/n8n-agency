"""Docker management API routes."""

from __future__ import annotations

import asyncio
import json
import logging
import socket
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from backend import audit
from backend.auth_gate import require_trusted_request
from backend.config import get_instances, remove_instance, settings
from backend.roles import require_install_admin

from . import bundle as bundle_mod
from . import client as docker
from . import deployer, sandbox_probe, templates
from . import hosts as hosts_mod

logger = logging.getLogger(__name__)

async def select_host(host: str = Query(default=hosts_mod.LOCAL_ID, description="Docker host id; local by default")):
    """Every container route runs against one Docker host, chosen by `?host=`.
    Remote hosts are connected here (TLS or SSH tunnel) so the route sees a live client."""
    host = host or hosts_mod.LOCAL_ID
    if host != hosts_mod.LOCAL_ID and hosts_mod.get_host(host) is None:
        raise HTTPException(status_code=404, detail=f"Docker host {host!r} is not registered")
    token = docker.set_host(host)
    try:
        if host != hosts_mod.LOCAL_ID:
            try:
                await docker.connect(host)
            except RuntimeError as exc:
                raise HTTPException(status_code=502, detail=str(exc)[:400]) from exc
        yield host
    finally:
        docker.reset_host(token)


router = APIRouter(
    prefix="/api/containers",
    tags=["containers"],
    dependencies=[Depends(require_trusted_request), Depends(require_install_admin), Depends(select_host)],
)


class _HostIn(BaseModel):
    name: str
    kind: str = "ssh"
    url: str = ""
    public_host: str = ""
    tls_ca_ref: str = ""
    tls_cert_ref: str = ""
    tls_key_ref: str = ""
    ssh_key_ref: str = ""
    ssh_socket: str = "/var/run/docker.sock"
    notes: str = ""


@router.get("/hosts")
async def list_docker_hosts():
    """Registered Docker hosts plus the implicit local daemon."""
    rows = [{"id": hosts_mod.LOCAL_ID, "name": "This host", "kind": "local", "url": "", "public_host": ""}]
    return {"hosts": rows + hosts_mod.export_public()}


@router.post("/hosts")
async def create_docker_host(body: _HostIn):
    try:
        h = hosts_mod.add_host(body.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    audit.record("docker.host.registered", host=h.id, kind=h.kind)
    return {"ok": True, "host": h.public()}


@router.put("/hosts/{host_id}")
async def edit_docker_host(host_id: str, body: _HostIn):
    try:
        h = hosts_mod.update_host(host_id, body.model_dump())
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Docker host not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await docker.disconnect(host_id)
    audit.record("docker.host.updated", host=host_id)
    return {"ok": True, "host": h.public()}


@router.delete("/hosts/{host_id}")
async def archive_docker_host(host_id: str):
    if not hosts_mod.archive_host(host_id):
        raise HTTPException(status_code=404, detail="Docker host not found")
    await docker.disconnect(host_id)
    audit.record("docker.host.archived", host=host_id)
    return {"ok": True}


@router.post("/hosts/{host_id}/test")
async def test_docker_host(host_id: str):
    """Connect (TLS or tunnel) and read the daemon's info."""
    if host_id != hosts_mod.LOCAL_ID and hosts_mod.get_host(host_id) is None:
        raise HTTPException(status_code=404, detail="Docker host not found")
    with docker.using(host_id):
        try:
            await docker.connect(host_id)
            info = await docker.system_info()
        except RuntimeError as exc:
            await docker.disconnect(host_id)
            return {"ok": False, "error": str(exc)[:400]}
    return {"ok": True, "info": info}


def _docker_unavailable() -> HTTPException:
    return HTTPException(
        status_code=503,
        detail="Docker daemon unreachable. Make sure /var/run/docker.sock is mounted (the Docker socket overlay).",
    )


# ── Status ────────────────────────────────────────────────────────────────────


@router.get("/status")
async def docker_status():
    reachable = await docker.ping()
    if not reachable:
        return {"reachable": False, "write_scope": write_scope()}
    try:
        info = await docker.system_info()
        return {"reachable": True, **info, "write_scope": write_scope()}
    except Exception:
        return {"reachable": True, "write_scope": write_scope()}


# ── Container list ────────────────────────────────────────────────────────────


@router.get("")
async def list_containers(all: bool = True, project: str = ""):
    try:
        containers = await docker.list_containers(all=all)
    except RuntimeError as exc:
        raise _docker_unavailable() from exc

    if project:
        containers = [c for c in containers if c["compose_project"] == project]

    # Sort: running first, then alphabetical by name.
    containers.sort(key=lambda c: (0 if c["state"] == "running" else 1, c["name"]))
    return {"count": len(containers), "containers": containers}


@router.get("/projects")
async def list_compose_projects():
    """Return distinct compose project names with container counts."""
    try:
        containers = await docker.list_containers(all=True)
    except RuntimeError as exc:
        raise _docker_unavailable() from exc

    projects: dict[str, dict] = {}
    for c in containers:
        proj = c["compose_project"]
        if not proj:
            continue
        if proj not in projects:
            projects[proj] = {"name": proj, "total": 0, "running": 0}
        projects[proj]["total"] += 1
        if c["state"] == "running":
            projects[proj]["running"] += 1

    return {"projects": sorted(projects.values(), key=lambda x: x["name"])}


@router.get("/images")
async def list_images():
    try:
        images = await docker.list_images()
    except RuntimeError as exc:
        raise _docker_unavailable() from exc
    images.sort(key=lambda i: -i["created"])
    return {"count": len(images), "images": images}


# ── Host aliases ──────────────────────────────────────────────────────────────


def _collect_host_aliases() -> list[str]:
    """Return all hostnames/IPs that are considered "local" to this Docker host.

    Includes:
    - Canonical loopback aliases
    - host.docker.internal (Docker Desktop / Linux 20.10+ bridge gateway)
    - All IPs bound to the container's own network interfaces (via socket)
    - The default-route gateway IP from /proc/net/route (= Docker host LAN IP
      when the container is on a bridge network)
    """
    aliases: set[str] = {"localhost", "127.0.0.1", "::1", "host.docker.internal"}

    # Container's own IPs via socket.
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None):
            aliases.add(info[4][0])
    except Exception:
        pass

    # Default-gateway IP from /proc/net/route — on Linux/Docker this is the
    # Docker bridge gateway which routes to the host's LAN IP.  We treat it as
    # a local alias because port bindings on 0.0.0.0 are reachable from it.
    try:
        with open("/proc/net/route") as fh:
            for line in fh:
                parts = line.strip().split()
                if len(parts) < 3:
                    continue
                # Default route: Destination == 00000000
                if parts[1] == "00000000" and parts[2] != "00000000":
                    # Gateway field is little-endian hex IPv4
                    gateway_hex = parts[2]
                    gateway_bytes = bytes.fromhex(gateway_hex)[::-1]  # reverse for little-endian
                    gateway_ip = socket.inet_ntoa(gateway_bytes)
                    aliases.add(gateway_ip)
                    break
    except Exception:
        pass

    # Operator-supplied aliases via AGD_HOST_ALIASES env var.
    # These are needed when the dashboard runs inside Docker and /proc/net/route
    # only sees the container's bridge gateway — not the host's LAN IP.
    raw_env = settings.agd_host_aliases.strip()
    if raw_env:
        for part in raw_env.split(","):
            stripped = part.strip().lower()
            if stripped:
                aliases.add(stripped)

    # Normalise: lowercase everything so comparisons are case-insensitive.
    return sorted(a.lower() for a in aliases)


@router.get("/host-aliases")
async def host_aliases(request: Request):
    """Return the set of hostnames and IPs considered local to this Docker host.

    The frontend uses this to decide whether an n8n instance URL points to a
    container managed by this dashboard (and therefore eligible for auto-update),
    and to synthesize "Open container" URLs that work for remote dashboards.
    """
    return {
        "aliases": _collect_host_aliases(),
        "public_host": _public_host_from_request(request),
    }


@router.get("/public-host")
async def public_host(request: Request):
    """Return the hostname the operator's browser should use to reach
    container ports published on this Docker host."""
    return {"public_host": _public_host_from_request(request)}


def _public_host_from_request(request: Request) -> str:
    """Resolve the public host string for synthesized container URLs.

    For a remote Docker host this is the host's `public_host` (or its address);
    the dashboard's own address is only right for the local daemon.

    Precedence:
      1. AGD_PUBLIC_HOST env var (operator override, right for prod)
      2. Request Host header, port stripped (works for any deployment where
         the browser already knows how to reach the dashboard host)
      3. "localhost" (single-machine dev fallback)
    """
    host_id = docker.current_host()
    if host_id != hosts_mod.LOCAL_ID:
        h = hosts_mod.get_host(host_id)
        if h is not None:
            return h.browser_host()
    override = settings.agd_public_host.strip()
    if override:
        return override.split(":", 1)[0]
    host_header = (request.headers.get("host") or "").strip()
    if host_header:
        return host_header.split(":", 1)[0]
    return "localhost"


# ── Inspect ───────────────────────────────────────────────────────────────────


@router.get("/{container_id}/inspect")
async def inspect(container_id: str):
    try:
        info = await docker.inspect_container(container_id)
    except RuntimeError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    # Docker also returns the environment, command, labels and health-check
    # output. Limit the API representation without changing internal inspection.
    state = info.get("State") or {}
    state_fields = ("Status", "Running", "StartedAt", "FinishedAt", "ExitCode")
    return {
        "Id": info.get("Id"),
        "Name": info.get("Name"),
        "Created": info.get("Created"),
        "Image": info.get("Image"),
        "RestartCount": info.get("RestartCount"),
        "State": {key: state[key] for key in state_fields if key in state},
    }


# ── Managed containers ────────────────────────────────────────────────────────

MANAGED_LABEL_PREFIX = "ageniusdesk."


def write_scope() -> str:
    """AGD_CONTAINERS_SCOPE: "all" opens container writes to every container, anything else is "managed"."""
    return "all" if settings.agd_containers_scope.strip().lower() == "all" else "managed"


async def _require_managed(container_id: str) -> dict:
    """Inspect data of a container a write may act on. 404 when unknown, 403 when the scope is "managed" and
    the container has no ageniusdesk.* label."""
    try:
        info = await docker.inspect_container(container_id)
    except RuntimeError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if write_scope() == "all":
        return info
    labels = (info.get("Config") or {}).get("Labels") or {}
    if not any(str(key).startswith(MANAGED_LABEL_PREFIX) for key in labels):
        audit.record("docker.container.refused", outcome="denied", container=container_id,
                     name=str(info.get("Name") or "").lstrip("/"))
        raise HTTPException(
            status_code=403,
            detail="This container was not deployed by this app. Start, stop, recreate and destroy act only on "
                   "containers with an ageniusdesk.* label unless AGD_CONTAINERS_SCOPE=all is set.",
        )
    return info


def _name_of(info: dict) -> str:
    return str(info.get("Name") or "").lstrip("/")


# ── Destroy ───────────────────────────────────────────────────────────────────


async def _container_candidate_urls(container_id: str) -> list[str]:
    """Return the set of URLs this container may be registered under.

    Builds http://localhost:<hostPort> for every TCP port mapping, plus
    http://<compose_service>:<containerPort> when the container belongs to a
    compose project.  Used to orphan-detect registered n8n instances after a
    destroy so stale entries are cleaned up automatically.
    """
    try:
        c = await docker._get_client().containers.get(container_id)
        info = await c.show()
    except Exception:
        return []

    candidates: list[str] = []
    port_bindings = (info.get("HostConfig") or {}).get("PortBindings") or {}
    service = (info.get("Config") or {}).get("Labels", {}).get("com.docker.compose.service", "")

    for port_proto, bindings in port_bindings.items():
        container_port = port_proto.split("/")[0]
        for b in bindings or []:
            host_port = b.get("HostPort", "")
            if host_port:
                candidates.append(f"http://localhost:{host_port}")
                candidates.append(f"http://127.0.0.1:{host_port}")
        if service and container_port:
            candidates.append(f"http://{service}:{container_port}")

    return candidates


def _evict_orphaned_instances(candidate_urls: list[str]) -> list[str]:
    """Remove any registered instances whose URL matches a candidate.

    Returns the names of removed instances so callers can surface them.
    """
    if not candidate_urls:
        return []
    normalised = {u.rstrip("/").lower() for u in candidate_urls}
    evicted: list[str] = []
    for inst in get_instances():
        if inst.get("url", "").rstrip("/").lower() in normalised:
            remove_instance(inst["id"])
            evicted.append(inst.get("name", inst["id"]))
    return evicted


@router.delete("/{container_id}")
async def destroy_container(
    container_id: str,
    remove_volumes: bool = Query(default=False),
):
    """Stop and permanently remove a container.

    remove_volumes=true also deletes named volumes that were bind-mounted
    into the container (data volumes for managed deployments).

    Any registered n8n instances whose URL matches a port mapping of the
    destroyed container are automatically de-registered.
    """
    info = await _require_managed(container_id)
    candidates = await _container_candidate_urls(container_id)

    try:
        removed = await docker.destroy_container(container_id, remove_volumes=remove_volumes)
    except RuntimeError as exc:
        audit.record("docker.container.destroyed", outcome="error", container=container_id, name=_name_of(info),
                     remove_volumes=remove_volumes, error=str(exc)[:300])
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    evicted = _evict_orphaned_instances(candidates)
    audit.record("docker.container.destroyed", container=container_id, name=_name_of(info),
                 remove_volumes=remove_volumes, volumes_removed=removed, instances_removed=evicted)
    return {"ok": True, "volumes_removed": removed, "instances_removed": evicted}


# ── Bundle operations (multi-container templates) ────────────────────────────


async def _bundle_members(bundle_id: str) -> list[dict]:
    """Return raw container dicts for every member of a bundle.

    Selects on the `ageniusdesk.bundle` label, which the deployer stamps on
    every spec at create time. Returns an empty list if the bundle doesn't
    exist (already destroyed, never deployed, or wrong id).
    """
    try:
        containers = await docker.list_containers(all=True)
    except RuntimeError:
        return []
    return [c for c in containers if (c.get("labels") or {}).get("ageniusdesk.bundle") == bundle_id]


@router.post("/bundle/{bundle_id:path}/sandbox-probe")
async def bundle_sandbox_probe(bundle_id: str):
    """Create a sandbox through the bundle's sandbox API, run a command in it, delete it.
    Works for the n8n-sandbox tile and for an n8n bundle deployed with the bundled sandbox."""
    try:
        template_id, instance_name = bundle_mod.parse_bundle_id(bundle_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not await _bundle_members(bundle_id):
        raise HTTPException(status_code=404, detail=f"Bundle not found: {bundle_id}")
    result = await sandbox_probe.probe_bundle(template_id, instance_name)
    audit.record("sandbox.probe", bundle=bundle_id, ok=bool(result.get("ok")))
    return result


@router.post("/bundle/{bundle_id:path}/searxng-probe")
async def bundle_searxng_probe(bundle_id: str):
    """One JSON search against the bundle's searxng member, the request n8n's web search makes."""
    try:
        template_id, instance_name = bundle_mod.parse_bundle_id(bundle_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not await _bundle_members(bundle_id):
        raise HTTPException(status_code=404, detail=f"Bundle not found: {bundle_id}")
    result = await sandbox_probe.searxng_probe_bundle(template_id, instance_name)
    audit.record("searxng.probe", bundle=bundle_id, ok=bool(result.get("ok")))
    return result


@router.get("/bundle/{bundle_id:path}")
async def get_bundle(bundle_id: str):
    """Return the member containers + metadata for a deployed bundle.

    bundle_id is `<template_id>:<instance_name>`. FastAPI's `:path` converter
    is required so the colon is preserved.
    """
    members = await _bundle_members(bundle_id)
    if not members:
        raise HTTPException(status_code=404, detail=f"Bundle not found: {bundle_id}")
    try:
        template_id, instance_name = bundle_mod.parse_bundle_id(bundle_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "bundle_id": bundle_id,
        "template_id": template_id,
        "instance_name": instance_name,
        "containers": members,
    }


@router.delete("/bundle/{bundle_id:path}")
async def destroy_bundle(
    bundle_id: str,
    remove_volumes: bool = Query(default=False),
):
    """Stop and remove every member of a bundle, then the bundle network.

    Cascade-orphan-evicts registered instances whose URL matches any member's
    port mappings.
    """
    members = await _bundle_members(bundle_id)
    if not members:
        raise HTTPException(status_code=404, detail=f"Bundle not found: {bundle_id}")

    removed_containers: list[str] = []
    volumes_removed_total = False
    evicted_total: list[str] = []

    # Destroy in reverse-topo order would be ideal, but we don't have the
    # topo here. Docker's container removal handles the dependency just fine
    # for the destroy path (containers can be removed in any order; the
    # network is removed after all members are gone).
    for c in members:
        try:
            candidates = await _container_candidate_urls(c["id_full"])
            removed = await docker.destroy_container(c["id_full"], remove_volumes=remove_volumes)
            removed_containers.append(c["name"])
            if removed:
                volumes_removed_total = True
            evicted_total.extend(_evict_orphaned_instances(candidates))
        except RuntimeError as exc:
            logger.warning("Bundle %s: failed to destroy member %s: %s", bundle_id, c["name"], exc)

    # Best-effort network teardown.
    try:
        template_id, instance_name = bundle_mod.parse_bundle_id(bundle_id)
        net_name = bundle_mod.bundle_network_name(template_id, instance_name)
        await docker._get_client()._query_json(f"networks/{net_name}", method="DELETE")
    except Exception as exc:  # noqa: BLE001
        logger.info("Bundle %s: network teardown skipped: %s", bundle_id, exc)

    audit.record("docker.bundle.destroyed", bundle=bundle_id, removed=removed_containers,
                 remove_volumes=remove_volumes, volumes_removed=volumes_removed_total,
                 instances_removed=evicted_total)
    return {
        "ok": True,
        "removed": removed_containers,
        "volumes_removed": volumes_removed_total,
        "instances_removed": evicted_total,
    }


@router.post("/bundle/{bundle_id:path}/recreate")
async def recreate_bundle_route(bundle_id: str, request: Request):
    """Pull latest images and recreate every member of a bundle in topo order.

    Returns a deploy_id; the SSE progress stream uses the same protocol as
    the initial bundle deploy.
    """
    if not await docker.ping():
        raise _docker_unavailable()

    deploy_id = deployer.new_deploy_id()
    deployer.register(deploy_id)
    asyncio.create_task(
        deployer.recreate_bundle(
            deploy_id,
            bundle_id,
            public_host=_public_host_from_request(request),
        )
    )
    audit.record("docker.bundle.recreate", bundle=bundle_id, deploy_id=deploy_id)
    return {"ok": True, "deploy_id": deploy_id, "bundle_id": bundle_id}


# ── Recreate (rolling update) ─────────────────────────────────────────────────


@router.post("/{container_id}/recreate")
async def recreate_container(container_id: str):
    """Pull the latest image and recreate the container with its current config.

    Returns a deploy_id — connect to GET /deploy/{id}/progress for SSE updates.
    """
    await _require_managed(container_id)
    try:
        config, name = await docker.get_recreate_config(container_id)
    except RuntimeError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    if not await docker.ping():
        raise _docker_unavailable()

    deploy_id = deployer.new_deploy_id()
    deployer.register(deploy_id)
    asyncio.create_task(deployer.recreate(deploy_id, config, name))
    audit.record("docker.container.recreate", container=container_id, name=name, deploy_id=deploy_id)
    return {"ok": True, "deploy_id": deploy_id, "container_name": name}


# ── Actions ───────────────────────────────────────────────────────────────────

_VALID_ACTIONS = {"start", "stop", "restart", "pause", "unpause"}


@router.post("/{container_id}/{action}")
async def container_action(container_id: str, action: str):
    if action not in _VALID_ACTIONS:
        raise HTTPException(status_code=400, detail=f"Invalid action. Choose from: {', '.join(_VALID_ACTIONS)}")
    info = await _require_managed(container_id)
    try:
        await docker.container_action(container_id, action)
    except RuntimeError as exc:
        audit.record("docker.container.action", outcome="error", container=container_id, name=_name_of(info),
                     action=action, error=str(exc)[:300])
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    audit.record("docker.container.action", container=container_id, name=_name_of(info), action=action)
    return {"ok": True, "action": action, "container_id": container_id}


# ── Log streaming (Server-Sent Events) ───────────────────────────────────────


# ── Deployment templates ──────────────────────────────────────────────────────


@router.get("/templates")
async def list_templates():
    """Return available deployment templates (n8n, etc.)."""
    return {"templates": templates.as_json()}


class _DeployRequest(BaseModel):
    template_id: str
    fields: dict[str, Any]


@router.post("/deploy")
async def start_deploy(body: _DeployRequest, request: Request):
    """Kick off a deployment. Returns a deploy_id to poll for progress via SSE."""
    template = templates.get(body.template_id)
    if template is None:
        raise HTTPException(status_code=400, detail=f"Unknown template: {body.template_id}")

    if not await docker.ping():
        raise _docker_unavailable()

    deploy_id = deployer.new_deploy_id()
    deployer.register(deploy_id)
    asyncio.create_task(
        deployer.deploy(
            deploy_id,
            body.template_id,
            body.fields,
            public_host=_public_host_from_request(request),
        )
    )
    # Field names only: values hold passwords and keys.
    audit.record("docker.deploy.started", template=body.template_id, deploy_id=deploy_id,
                 instance=str(body.fields.get("instance_name") or ""), fields=sorted(body.fields))
    return {"ok": True, "deploy_id": deploy_id}


@router.get("/deploy/{deploy_id}/progress")
async def deploy_progress(deploy_id: str):
    """SSE stream of deployment events.

    Connect with EventSource('/api/containers/deploy/{id}/progress').
    Each event.data is a JSON object:
      {"event": "step", "message": "...", "detail": "..."}
      {"event": "done", "container_id": "...", "url": "..."}
      {"event": "error", "message": "..."}
      null  — end of stream sentinel
    """
    q = deployer.get_queue(deploy_id)
    if q is None:
        raise HTTPException(status_code=404, detail="deploy_not_found")

    async def generate():
        try:
            while True:
                try:
                    item = await asyncio.wait_for(q.get(), timeout=300)
                except asyncio.TimeoutError:
                    yield "data: null\n\n"
                    break
                yield f"data: {json.dumps(item)}\n\n"
                if item is None:
                    break
        except asyncio.CancelledError:
            pass

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/{container_id}/logs")
async def stream_logs(
    container_id: str,
    tail: int = Query(default=200, ge=1, le=5000),
    follow: bool = Query(default=False),
):
    """Stream container logs as Server-Sent Events.

    Connect with EventSource in the browser:
        const es = new EventSource('/api/containers/{id}/logs?tail=200&follow=true');
        es.onmessage = e => { if (e.data === '__END__') es.close(); else log(e.data); };
    """
    async def _generate():
        try:
            async for line in docker.stream_logs(container_id, tail=tail, follow=follow):
                cleaned = line.rstrip("\n").rstrip("\r")
                if cleaned:
                    yield f"data: {json.dumps(cleaned)}\n\n"
            yield "data: \"__END__\"\n\n"
        except asyncio.CancelledError:
            pass

    return StreamingResponse(
        _generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",  # disable nginx buffering
        },
    )
