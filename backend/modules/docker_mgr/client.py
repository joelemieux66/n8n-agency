"""Async Docker client — thin wrapper around aiodocker.

One aiodocker.Docker instance per Docker host, selected by the `using()`
context (default: the local daemon at /var/run/docker.sock, or DOCKER_HOST).
Remote hosts come from the registry (`hosts.py`): TCP with client TLS, or an
SSH tunnel to the remote socket (`tunnels.py`). All functions raise
RuntimeError if Docker is unreachable.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
import os
import ssl
import stat
import tempfile
from typing import AsyncGenerator, Iterator

import aiodocker

from . import hosts as hosts_mod

logger = logging.getLogger(__name__)

_clients: dict[str, aiodocker.Docker] = {}
_tls_dirs: dict[str, str] = {}
_current: contextvars.ContextVar[str] = contextvars.ContextVar("agd_docker_host", default=hosts_mod.LOCAL_ID)


def current_host() -> str:
    return _current.get()


def set_host(host_id: str) -> contextvars.Token:
    return _current.set(host_id or hosts_mod.LOCAL_ID)


def reset_host(token: contextvars.Token) -> None:
    _current.reset(token)


@contextlib.contextmanager
def using(host_id: str) -> Iterator[None]:
    """Run the enclosed calls against one Docker host. Tasks created inside inherit it."""
    token = set_host(host_id)
    try:
        yield
    finally:
        reset_host(token)


def _tls_context(h: hosts_mod.DockerHost) -> ssl.SSLContext | None:
    """Client TLS from the store: PEMs written mode-600 under a private dir for the client's life."""
    ca = hosts_mod.resolve(h.tls_ca_ref)
    cert = hosts_mod.resolve(h.tls_cert_ref)
    key = hosts_mod.resolve(h.tls_key_ref)
    if not (ca or cert):
        return None
    d = _tls_dirs.get(h.id) or tempfile.mkdtemp(prefix=f"agd-docker-tls-{h.id}-")
    os.chmod(d, 0o700)
    _tls_dirs[h.id] = d
    paths = {}
    for name, text in (("ca.pem", ca), ("cert.pem", cert), ("key.pem", key)):
        if text:
            p = os.path.join(d, name)
            with open(p, "w", encoding="utf-8") as fh:
                fh.write(text)
            os.chmod(p, stat.S_IRUSR | stat.S_IWUSR)
            paths[name] = p
    ctx = ssl.create_default_context(cafile=paths.get("ca.pem"))
    if "cert.pem" in paths and "key.pem" in paths:
        ctx.load_cert_chain(paths["cert.pem"], paths["key.pem"])
    return ctx


NO_LOCAL_SOCKET = "Docker is not connected: no container engine socket is mounted"


def _connect_local() -> aiodocker.Docker:
    """The local daemon. RuntimeError when no socket is mounted and DOCKER_HOST is unset."""
    try:
        return aiodocker.Docker()
    except ValueError as exc:
        raise RuntimeError(NO_LOCAL_SOCKET) from exc


def _connect_tcp(h: hosts_mod.DockerHost) -> aiodocker.Docker:
    ctx = _tls_context(h)
    scheme = "https" if ctx is not None else "http"
    return aiodocker.Docker(url=f"{scheme}://{h.hostname}:{h.port}", ssl_context=ctx)


async def _connect(host_id: str) -> aiodocker.Docker:
    if host_id == hosts_mod.LOCAL_ID:
        return _connect_local()
    h = hosts_mod.get_host(host_id)
    if h is None:
        raise RuntimeError(f"Docker host {host_id!r} is not registered")
    if h.kind == "tcp":
        return _connect_tcp(h)
    from . import tunnels

    t = await tunnels.ensure(h)
    return aiodocker.Docker(url=t.url)


def _get_client() -> aiodocker.Docker:
    """The client for the current host. Local connects lazily here; remote hosts
    are connected by `connect()` first (the router's host dependency does it)."""
    host_id = current_host()
    c = _clients.get(host_id)
    if c is None:
        if host_id != hosts_mod.LOCAL_ID:
            raise RuntimeError(f"Docker host {host_id!r} is not connected")
        c = _clients[host_id] = _connect_local()
    return c


async def connect(host_id: str | None = None) -> aiodocker.Docker:
    """Ensure a client for `host_id` (default: current) exists and return it."""
    host_id = host_id or current_host()
    c = _clients.get(host_id)
    if c is None:
        c = _clients[host_id] = await _connect(host_id)
    return c


async def disconnect(host_id: str) -> None:
    c = _clients.pop(host_id, None)
    if c is not None:
        await c.close()
    d = _tls_dirs.pop(host_id, None)
    if d:
        import shutil

        shutil.rmtree(d, ignore_errors=True)
    from . import tunnels

    t = tunnels.get(host_id)
    if t:
        await tunnels.close_tunnel(t)


async def close() -> None:
    for host_id in list(_clients):
        await disconnect(host_id)


async def ping() -> bool:
    """Return True if the current host's Docker daemon is reachable."""
    try:
        await (await connect()).system.info()
        return True
    except Exception:
        return False


def _normalize(raw: dict) -> dict:
    labels = raw.get("Labels") or {}
    seen_ports: set[str] = set()
    ports: list[str] = []
    for p in raw.get("Ports") or []:
        if p.get("PublicPort"):
            key = f"{p['PublicPort']}→{p['PrivatePort']}/{p['Type']}"
        else:
            key = f"{p['PrivatePort']}/{p['Type']}"
        if key not in seen_ports:
            seen_ports.add(key)
            ports.append(key)

    names = raw.get("Names") or []
    name = names[0].lstrip("/") if names else raw.get("Id", "")[:12]

    return {
        "id": raw["Id"][:12],
        "id_full": raw["Id"],
        "name": name,
        "image": raw.get("Image", ""),
        "state": raw.get("State", ""),
        "status": raw.get("Status", ""),
        "created": raw.get("Created", 0),
        "ports": ports,
        "compose_project": labels.get("com.docker.compose.project", ""),
        "compose_service": labels.get("com.docker.compose.service", ""),
        "labels": labels,
    }


async def list_containers(all: bool = True) -> list[dict]:
    try:
        containers = await _get_client().containers.list(all=all)
        return [_normalize(c._container) for c in containers]
    except Exception as exc:
        raise RuntimeError(f"Docker list failed: {exc}") from exc


async def inspect_container(container_id: str) -> dict:
    try:
        c = await _get_client().containers.get(container_id)
        return await c.show()
    except Exception as exc:
        raise RuntimeError(f"Inspect failed: {exc}") from exc


async def container_action(container_id: str, action: str) -> None:
    """Perform start | stop | restart | pause | unpause on a container."""
    try:
        c = await _get_client().containers.get(container_id)
        if action == "start":
            await c.start()
        elif action == "stop":
            await c.stop()
        elif action == "restart":
            await c.restart()
        elif action == "pause":
            await c.pause()
        elif action == "unpause":
            await c.unpause()
        else:
            raise ValueError(f"Unknown action: {action}")
    except (RuntimeError, ValueError):
        raise
    except Exception as exc:
        raise RuntimeError(f"Action '{action}' failed: {exc}") from exc


async def stream_logs(
    container_id: str,
    tail: int = 200,
    follow: bool = False,
) -> AsyncGenerator[str, None]:
    """Yield log lines from a container. follow=True streams indefinitely."""
    try:
        c = await _get_client().containers.get(container_id)
        if follow:
            # c.log(follow=True) returns an async generator directly -- no await.
            async for line in c.log(stdout=True, stderr=True, follow=True, tail=tail):
                yield line if isinstance(line, str) else line.decode("utf-8", errors="replace")
        else:
            # c.log(follow=False) returns a coroutine that resolves to List[str] -- must await.
            lines = await c.log(stdout=True, stderr=True, follow=False, tail=tail)
            for line in lines:
                yield line if isinstance(line, str) else line.decode("utf-8", errors="replace")
    except asyncio.CancelledError:
        pass
    except Exception as exc:
        yield f"[ERROR] Log stream failed: {exc}\n"


async def list_images() -> list[dict]:
    try:
        images = await _get_client().images.list()
        result = []
        for img in images:
            raw = img._image if hasattr(img, "_image") else img
            tags = raw.get("RepoTags") or []
            result.append({
                "id": raw.get("Id", "")[:19],
                "tags": [t for t in tags if t != "<none>:<none>"],
                "size_mb": round(raw.get("Size", 0) / 1_048_576, 1),
                "created": raw.get("Created", 0),
            })
        return result
    except Exception as exc:
        raise RuntimeError(f"Image list failed: {exc}") from exc


async def destroy_container(container_id: str, remove_volumes: bool = False) -> list[str]:
    """Stop (if running) then remove a container. Returns names of removed volumes."""
    try:
        c = await _get_client().containers.get(container_id)
        info = await c.show()
    except Exception as exc:
        raise RuntimeError(f"Container not found: {exc}") from exc

    vol_names: list[str] = []
    if remove_volumes:
        binds = (info.get("HostConfig") or {}).get("Binds") or []
        vol_names = [b.split(":")[0] for b in binds if not b.startswith("/")]

    state = (info.get("State") or {}).get("Status", "")
    if state in ("running", "restarting", "paused"):
        try:
            await c.stop()
        except Exception:
            pass  # Best effort; force delete below will catch it.
    try:
        await c.delete()
    except Exception:
        # Docker refuses to remove a "restarting" container without force.
        # Crash-loops land here. Force removal so the bundle destroy path
        # doesn't get stuck on a misconfigured member.
        await c.delete(force=True)

    removed: list[str] = []
    for vol in vol_names:
        try:
            await _get_client()._query_json(f"volumes/{vol}", method="DELETE")
            removed.append(vol)
        except Exception:
            pass
    return removed


async def get_recreate_config(container_id: str) -> tuple[dict, str]:
    """Inspect a container and return the config needed to recreate it."""
    try:
        c = await _get_client().containers.get(container_id)
        info = await c.show()
    except Exception as exc:
        raise RuntimeError(f"Container not found: {exc}") from exc

    name = info["Name"].lstrip("/")
    config = {
        "Image": info["Config"]["Image"],
        "Env": info["Config"].get("Env") or [],
        "Labels": info["Config"].get("Labels") or {},
        "HostConfig": info["HostConfig"],
    }
    return config, name


async def system_info() -> dict:
    try:
        info = await _get_client().system.info()
        return {
            "containers": info.get("Containers", 0),
            "running": info.get("ContainersRunning", 0),
            "paused": info.get("ContainersPaused", 0),
            "stopped": info.get("ContainersStopped", 0),
            "images": info.get("Images", 0),
            "docker_version": info.get("ServerVersion", ""),
            "os": info.get("OperatingSystem", ""),
            "arch": info.get("Architecture", ""),
            "memory_gb": round(info.get("MemTotal", 0) / 1_073_741_824, 1),
        }
    except Exception as exc:
        raise RuntimeError(f"System info failed: {exc}") from exc
