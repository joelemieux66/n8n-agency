"""Docker host registry: one row per host in the `docker_hosts` state store, credentials by $ref only.

Unbound (no database) the store is data/docker_hosts.json.

The daemon the dashboard sits on is the implicit host "local" and is never
stored. Remote hosts are reached over TCP with client TLS or over an SSH
tunnel to the remote socket (spec 2026-09-07 phase 6a).
"""

from __future__ import annotations

import re
import secrets
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

from backend import config as cfg
from backend import state_store

HOSTS_FILE = Path("data/docker_hosts.json")
LOCAL_ID = "local"
KINDS = ("tcp", "ssh")
_ID_RE = re.compile(r"[^a-z0-9-]+")


@dataclass
class DockerHost:
    id: str
    name: str
    kind: str = "ssh"                  # tcp | ssh
    url: str = ""                      # tcp://host:2376 | ssh://user@host[:22]
    public_host: str = ""              # hostname browsers use for published ports; "" = url host
    tls_ca_ref: str = ""               # $SECRET (PEM), tcp only
    tls_cert_ref: str = ""             # $SECRET (PEM), tcp only
    tls_key_ref: str = ""              # $SECRET (PEM), tcp only
    ssh_key_ref: str = ""              # $SECRET (private key text), ssh only
    ssh_socket: str = "/var/run/docker.sock"
    notes: str = ""
    archived: bool = False

    def validate(self) -> list[str]:
        errs = []
        if not self.name.strip():
            errs.append("name is required")
        if self.kind not in KINDS:
            errs.append(f"kind must be one of {KINDS}")
        u = urlparse(self.url)
        if self.kind == "tcp":
            if u.scheme not in ("tcp", "https", "http") or not u.hostname:
                errs.append("url must look like tcp://host:2376")
            if bool(self.tls_cert_ref) != bool(self.tls_key_ref):
                errs.append("tls_cert_ref and tls_key_ref go together")
        if self.kind == "ssh":
            if u.scheme != "ssh" or not u.hostname or not u.username:
                errs.append("url must look like ssh://user@host[:port]")
            if not self.ssh_key_ref:
                errs.append("ssh_key_ref is required for ssh hosts")
        for key in ("tls_ca_ref", "tls_cert_ref", "tls_key_ref", "ssh_key_ref"):
            v = getattr(self, key)
            if v and not v.startswith("$"):
                errs.append(f"{key} must be a $SECRET reference")
        return errs

    @property
    def hostname(self) -> str:
        return urlparse(self.url).hostname or ""

    @property
    def port(self) -> int:
        u = urlparse(self.url)
        return u.port or (22 if self.kind == "ssh" else 2376)

    @property
    def user(self) -> str:
        return urlparse(self.url).username or ""

    def browser_host(self) -> str:
        return self.public_host.strip() or self.hostname

    def public(self) -> dict:
        return asdict(self)


def to_host(d: dict) -> DockerHost:
    known = {f.name for f in fields(DockerHost)}
    return DockerHost(**{k: v for k, v in d.items() if k in known})


_store = state_store.RowStore(
    "docker_hosts", "docker_hosts", file=state_store.JsonListFile(lambda: HOSTS_FILE, "hosts"))
state_store.import_file("docker_hosts.json", lambda: HOSTS_FILE, _store)


def _load() -> list[dict]:
    return list(_store.all().values())


def list_hosts(include_archived: bool = False) -> list[DockerHost]:
    rows = [to_host(r) for r in _load()]
    return rows if include_archived else [h for h in rows if not h.archived]


def get_host(host_id: str) -> Optional[DockerHost]:
    for r in _load():
        if r.get("id") == host_id and not r.get("archived"):
            return to_host(r)
    return None


def mint_id(name: str) -> str:
    base = _ID_RE.sub("-", name.strip().lower()).strip("-") or "host"
    if base == LOCAL_ID:
        base = "host-local"
    taken = {r.get("id") for r in _load()}
    hid = base
    while hid in taken:
        hid = f"{base}-{secrets.token_hex(2)}"
    return hid


def add_host(data: dict) -> DockerHost:
    h = to_host({**data, "id": data.get("id") or mint_id(data.get("name", ""))})
    if h.id == LOCAL_ID:
        raise ValueError("'local' is the dashboard's own daemon and cannot be registered")
    errs = h.validate()
    if errs:
        raise ValueError("; ".join(errs))
    with state_store.LOCK:
        if h.id in _store:
            raise ValueError(f"host {h.id!r} already exists")
        _store.put(h.id, asdict(h))
    return h


def update_host(host_id: str, updates: dict) -> DockerHost:
    """Merge `updates` into one host under a row lock. KeyError when the host is unknown."""
    done: list[DockerHost] = []

    def _merge(row):
        if not isinstance(row, dict):
            return None
        h = to_host({**row, **{k: v for k, v in updates.items() if k not in ("id",)}})
        errs = h.validate()
        if errs:
            raise ValueError("; ".join(errs))
        done.append(h)
        return asdict(h)

    _store.mutate(host_id, _merge)
    if not done:
        raise KeyError(host_id)
    return done[-1]


def archive_host(host_id: str) -> bool:
    """Archive, never delete: the row stays with archived=true."""
    done: list[bool] = []

    def _archive(row):
        if not isinstance(row, dict) or row.get("archived"):
            return None
        done.append(True)
        return {**row, "archived": True}

    _store.mutate(host_id, _archive)
    return bool(done)


def resolve(ref: str) -> str:
    """Resolve a $ref through the store; '' when unset or unresolved."""
    if not ref:
        return ""
    v = cfg.resolve_ref(ref)
    return "" if v.startswith("$") else v


def export_public(rows: Optional[list[DockerHost]] = None) -> list[dict]:
    return [h.public() for h in (rows if rows is not None else list_hosts())]
