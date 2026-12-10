"""Derive an instance's topology from the managed Docker bundle that serves it."""

from __future__ import annotations

import re
from typing import Optional
from urllib.parse import urlparse

from backend import n8n_topology as nt

from . import client as docker
from . import hosts as hosts_mod

LOCAL_HOSTS = {"localhost", "127.0.0.1", "host.docker.internal", "0.0.0.0"}
_N8N_IMAGE = re.compile(r"(^|/)n8n(:|@|$)")
_RUNNERS_IMAGE = re.compile(r"(^|/)runners(:|@|$)")
_PROXY_IMAGE = re.compile(r"(^|/)(caddy|nginx|traefik)(:|@|$)")


def _image_family(image: str) -> str:
    """n8n | runners | postgres | redis | other, from the image reference."""
    ref = (image or "").lower()
    if _N8N_IMAGE.search(ref):
        return "n8n"
    if _RUNNERS_IMAGE.search(ref):
        return "runners"
    if "postgres" in ref:
        return "postgres"
    if "redis" in ref or "valkey" in ref:
        return "redis"
    if _PROXY_IMAGE.search(ref):
        return "proxy"
    return "other"


def _n8n_role(info: dict) -> str:
    """main | worker | webhook for an n8n-image container, from its command."""
    cmd = [str(c) for c in ((info.get("Config") or {}).get("Cmd") or [])]
    for c in cmd:
        if c in ("worker", "webhook"):
            return c
    return "main"


def compose_members(infos: list[dict]) -> list[nt.Member]:
    """Name a compose project's containers the way the bundle prober does
    (n8n, worker-N, webhook-N, runners, postgres, redis) so `from_members` can read them."""
    members: list[nt.Member] = []
    counts = {"worker": 0, "webhook": 0}
    seen: set[str] = set()
    for info in infos:
        cfg = info.get("Config") or {}
        fam = _image_family(cfg.get("Image", ""))
        if fam == "n8n":
            role = _n8n_role(info)
            if role == "main":
                name = "n8n"
            else:
                counts[role] += 1
                name = f"{role}-{counts[role]}"
        elif fam in ("runners", "postgres", "redis", "proxy"):
            name = fam
        else:
            continue
        if name in seen:
            continue
        seen.add(name)
        members.append(nt.Member(name=name, image=cfg.get("Image", ""), env=tuple(cfg.get("Env") or []),
                                 cmd=tuple(cfg.get("Cmd") or [])))
    return members


def _host_ports(info: dict) -> set[str]:
    out: set[str] = set()
    for _, bindings in ((info.get("HostConfig") or {}).get("PortBindings") or {}).items():
        for b in bindings or []:
            if b.get("HostPort"):
                out.add(str(b["HostPort"]))
    return out


def _compose_urls(info: dict) -> set[str]:
    labels = (info.get("Config") or {}).get("Labels") or {}
    service = labels.get("com.docker.compose.service", "")
    if not service:
        return set()
    return {
        f"http://{service}:{p.split('/')[0]}"
        for p in ((info.get("HostConfig") or {}).get("PortBindings") or {})
    }


def _matches(inst_url: str, info: dict, extra_hosts: set[str]) -> bool:
    try:
        u = urlparse(inst_url)
    except ValueError:
        return False
    host = (u.hostname or "").lower()
    port = str(u.port or (443 if u.scheme == "https" else 80))
    if host in LOCAL_HOSTS or host in extra_hosts:
        return port in _host_ports(info)
    return inst_url.rstrip("/").lower() in {c.lower() for c in _compose_urls(info)}


async def derive_for_instance(inst: dict, extra_hosts: Optional[set[str]] = None) -> Optional[tuple[nt.Topology, dict]]:
    """Find the n8n bundle (or compose project) whose main container answers the
    instance URL, on the local daemon first and then every registered Docker
    host, and read its topology. Returns (topology, deploy_ref) or None."""
    found = await _derive_on_host(inst, extra_hosts)
    if found is not None:
        return found
    for h in hosts_mod.list_hosts():
        aliases = set(extra_hosts or set()) | {h.hostname.lower(), h.browser_host().lower()}
        with docker.using(h.id):
            try:
                await docker.connect(h.id)
            except RuntimeError:
                continue
            found = await _derive_on_host(inst, aliases)
        if found is not None:
            topology, ref = found
            return topology, {**ref, "docker_host": h.id}
    return None


async def _derive_on_host(inst: dict, extra_hosts: Optional[set[str]] = None) -> Optional[tuple[nt.Topology, dict]]:
    try:
        containers = await docker.list_containers(all=True)
    except RuntimeError:
        return None
    bundles: dict[str, list[dict]] = {}
    for c in containers:
        labels = c.get("labels") or {}
        if labels.get("ageniusdesk.template") != "n8n" or not labels.get("ageniusdesk.bundle"):
            continue
        bundles.setdefault(labels["ageniusdesk.bundle"], []).append(c)

    hosts = {h.lower() for h in (extra_hosts or set())}
    for bundle_id, members in bundles.items():
        main = next((m for m in members if (m.get("labels") or {}).get("ageniusdesk.bundle.member") == "n8n"), None)
        if main is None:
            continue
        try:
            main_info = await docker.inspect_container(main["id_full"])
        except RuntimeError:
            continue
        if not _matches(inst.get("url", ""), main_info, hosts):
            # With webhook processors the proxy member publishes the port.
            proxy = next((m for m in members if (m.get("labels") or {}).get("ageniusdesk.bundle.member") == "proxy"),
                         None)
            if proxy is None:
                continue
            try:
                proxy_info = await docker.inspect_container(proxy["id_full"])
            except RuntimeError:
                continue
            if not _matches(inst.get("url", ""), proxy_info, hosts):
                continue
        infos = [main_info]
        for m in members:
            if m is main:
                continue
            try:
                infos.append(await docker.inspect_container(m["id_full"]))
            except RuntimeError:
                continue
        topology = nt.from_members([nt.member_from_inspect(i) for i in infos])
        deploy_ref = {
            "bundle_id": bundle_id,
            "template": "n8n",
            "instance": (main.get("labels") or {}).get("ageniusdesk.instance", ""),
            "container": main.get("name", ""),
        }
        return topology, deploy_ref
    return await _derive_from_compose(inst, containers, hosts)


async def _derive_from_compose(inst: dict, containers: list[dict], hosts: set[str]) -> Optional[tuple]:
    """Adopt: an n8n compose project (n8n's own compose files, or anyone's)
    whose main container answers the instance URL."""
    projects: dict[str, list[dict]] = {}
    for c in containers:
        labels = c.get("labels") or {}
        if labels.get("ageniusdesk.bundle") or not labels.get("com.docker.compose.project"):
            continue
        projects.setdefault(labels["com.docker.compose.project"], []).append(c)
    for project, members in projects.items():
        if not any(_image_family(m.get("image", "")) == "n8n" for m in members):
            continue
        infos = []
        for m in members:
            try:
                infos.append(await docker.inspect_container(m["id_full"]))
            except RuntimeError:
                continue
        main_info = next((i for i in infos if _image_family((i.get("Config") or {}).get("Image", "")) == "n8n"
                          and _n8n_role(i) == "main"), None)
        if main_info is None:
            continue
        # The port may be published by main or by a proxy in front of it.
        fronts = [main_info] + [i for i in infos
                                if _image_family((i.get("Config") or {}).get("Image", "")) == "proxy"]
        if not any(_matches(inst.get("url", ""), i, hosts) for i in fronts):
            continue
        topology = nt.from_members(compose_members(infos))
        main_labels = (main_info.get("Config") or {}).get("Labels") or {}
        deploy_ref = {
            "compose_project": project,
            "service": main_labels.get("com.docker.compose.service", ""),
            "container": (main_info.get("Name") or "").lstrip("/"),
            "adopted": True,
        }
        return topology, deploy_ref
    return None
