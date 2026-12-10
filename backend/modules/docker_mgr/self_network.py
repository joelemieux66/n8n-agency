"""Attach the dashboard's own container to bundle networks, so a bundle's Redis and
worker health ports answer by container name. Local Docker host only. Never raises."""

from __future__ import annotations

import json
import logging
import os
import socket
from typing import Any, Optional
from urllib.parse import urlsplit

import aiodocker

logger = logging.getLogger(__name__)

BUNDLE_NET_PREFIX = "agd-bundle-"
BUNDLE_NET_SUFFIX = "-net"


def is_bundle_network(name: str) -> bool:
    return name.startswith(BUNDLE_NET_PREFIX) and name.endswith(BUNDLE_NET_SUFFIX)


def own_hosts() -> set[str]:
    """Hostnames the dashboard itself resolves at runtime (its database)."""
    host = urlsplit(os.environ.get("DATABASE_URL", "").strip()).hostname or os.environ.get("POSTGRES_HOST", "").strip()
    return {host.lower()} if host else set()


async def self_container(docker: Any) -> Optional[dict]:
    """This process's container on the given Docker host, or None when it is not one."""
    hostname = socket.gethostname()
    try:
        info = await docker._query_json(f"containers/{hostname}/json")
    except Exception:  # noqa: BLE001
        return None
    if (info.get("Config") or {}).get("Hostname") != hostname:
        return None
    return info


async def _aliases_on(docker: Any, network: dict) -> set[str]:
    name = network.get("Name", "")
    out: set[str] = set()
    for cid in (network.get("Containers") or {}):
        try:
            info = await docker._query_json(f"containers/{cid}/json")
        except Exception:  # noqa: BLE001
            continue
        net = ((info.get("NetworkSettings") or {}).get("Networks") or {}).get(name) or {}
        out.update(a.lower() for a in (net.get("Aliases") or []))
    return out


async def join(docker: Any, network_name: str, *, extra_aliases: Optional[set[str]] = None) -> dict:
    """Connect this container to one network. Returns {joined, reason}.

    Refused when a name on that network shadows one the dashboard depends on:
    Docker DNS would then answer `postgres` with the bundle's database."""
    me = await self_container(docker)
    if me is None:
        return {"joined": False, "reason": "not_containerized"}
    if network_name in ((me.get("NetworkSettings") or {}).get("Networks") or {}):
        return {"joined": True, "reason": "already_joined"}
    try:
        network = await docker._query_json(f"networks/{network_name}")
    except Exception:  # noqa: BLE001
        return {"joined": False, "reason": "network_missing"}
    taken = (await _aliases_on(docker, network)) | {a.lower() for a in (extra_aliases or set())}
    clash = sorted(taken & own_hosts())
    if clash:
        return {"joined": False, "reason": f"name_clash:{','.join(clash)}"}
    try:
        async with docker._query(f"networks/{network_name}/connect", method="POST",
                                 data=json.dumps({"Container": me["Id"]}),
                                 headers={"Content-Type": "application/json"}):
            pass
    except aiodocker.DockerError as exc:
        return {"joined": False, "reason": f"connect_failed:{exc.status}"}
    return {"joined": True, "reason": "joined"}


async def rejoin_all() -> list[dict]:
    """Boot hook: a recreated dashboard container rejoins every bundle network on the local host."""
    from backend.modules.docker_mgr import client as docker_client  # noqa: PLC0415

    results: list[dict] = []
    try:
        docker = docker_client._get_client()
        if await self_container(docker) is None:
            return results
        for net in await docker._query_json("networks"):
            name = net.get("Name", "")
            if is_bundle_network(name):
                res = {"network": name, **(await join(docker, name))}
                results.append(res)
                logger.info("bundle network %s: %s", name, res["reason"])
    except Exception as exc:  # noqa: BLE001
        logger.info("bundle network rejoin skipped: %s", exc)
    return results
