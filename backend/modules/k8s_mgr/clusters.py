"""Cluster registry: one row per cluster in the `k8s_clusters` state store, secrets by $ref only.

Unbound (no database) the store is data/clusters.json.
"""

from __future__ import annotations

import re
import secrets
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, Optional

from backend import config as cfg
from backend import state_store

CLUSTERS_FILE = Path("data/clusters.json")

AUTH_MODES = ("kubeconfig", "aws-iam")
SECRET_MODES = ("managed", "external")
_ID_RE = re.compile(r"[^a-z0-9-]+")


@dataclass
class Cluster:
    id: str
    name: str
    kubeconfig_ref: str = ""            # $SECRET holding the kubeconfig text
    context: str = ""                   # kubeconfig context; "" = current-context
    namespace_prefix: str = "n8n-"
    ingress_class: str = ""             # "", "nginx", "alb", "traefik", ...
    cert_issuer: str = ""               # cert-manager ClusterIssuer name
    cert_arn: str = ""                  # ACM certificate ARN (alb)
    storage_class: str = ""
    host_suffix: str = ""               # e.g. ".n8n.example.com"; release + suffix = default host
    auth: str = "kubeconfig"            # kubeconfig | aws-iam
    aws_region: str = ""
    aws_cluster_name: str = ""
    aws_access_key_ref: str = ""        # $SECRET
    aws_secret_key_ref: str = ""        # $SECRET
    secrets: str = "managed"            # managed (we write k8s Secrets) | external (ESO owns them)
    notes: str = ""
    archived: bool = False
    extra: dict = field(default_factory=dict)

    def validate(self) -> list[str]:
        errs = []
        if not self.name.strip():
            errs.append("name is required")
        if self.auth not in AUTH_MODES:
            errs.append(f"auth must be one of {AUTH_MODES}")
        if self.secrets not in SECRET_MODES:
            errs.append(f"secrets must be one of {SECRET_MODES}")
        for key in ("kubeconfig_ref", "aws_access_key_ref", "aws_secret_key_ref"):
            v = getattr(self, key)
            if v and not v.startswith("$"):
                errs.append(f"{key} must be a $SECRET reference")
        if self.auth == "kubeconfig" and not self.kubeconfig_ref:
            errs.append("kubeconfig_ref is required for kubeconfig auth")
        if self.auth == "aws-iam":
            if not self.aws_region or not self.aws_cluster_name:
                errs.append("aws_region and aws_cluster_name are required for aws-iam auth")
        if not re.fullmatch(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?-?", self.namespace_prefix or "x"):
            errs.append("namespace_prefix must be a DNS label prefix")
        return errs

    def public(self) -> dict:
        """The record without anything that could carry a value: refs are names, not secrets."""
        return asdict(self)


def to_cluster(d: dict) -> Cluster:
    known = {f.name for f in fields(Cluster)}
    return Cluster(**{k: v for k, v in d.items() if k in known})


_store = state_store.RowStore(
    "k8s_clusters", "k8s_clusters", file=state_store.JsonListFile(lambda: CLUSTERS_FILE, "clusters"))
state_store.import_file("clusters.json", lambda: CLUSTERS_FILE, _store)


def _load() -> list[dict]:
    return list(_store.all().values())


def list_clusters(include_archived: bool = False) -> list[Cluster]:
    out = [to_cluster(r) for r in _load()]
    return out if include_archived else [c for c in out if not c.archived]


def get_cluster(cluster_id: str) -> Optional[Cluster]:
    for r in _load():
        if r.get("id") == cluster_id and not r.get("archived"):
            return to_cluster(r)
    return None


def mint_id(name: str) -> str:
    base = _ID_RE.sub("-", name.strip().lower()).strip("-") or "cluster"
    existing = {r.get("id") for r in _load()}
    cid = base
    while cid in existing:
        cid = f"{base}-{secrets.token_hex(2)}"
    return cid


def add_cluster(data: dict) -> Cluster:
    c = to_cluster({**data, "id": data.get("id") or mint_id(data.get("name", ""))})
    problems = c.validate()
    if problems:
        raise ValueError("; ".join(problems))
    with state_store.LOCK:
        if c.id in _store:
            raise ValueError(f"cluster id {c.id} already exists")
        _store.put(c.id, asdict(c))
    return c


def update_cluster(cluster_id: str, updates: dict) -> Cluster:
    """Merge `updates` into one live cluster under a row lock. KeyError when it is unknown or archived."""
    done: list[Cluster] = []

    def _merge(row):
        if not isinstance(row, dict) or row.get("archived"):
            return None
        c = to_cluster({**row, **{k: v for k, v in updates.items() if k not in ("id", "archived")}})
        problems = c.validate()
        if problems:
            raise ValueError("; ".join(problems))
        done.append(c)
        return asdict(c)

    _store.mutate(cluster_id, _merge)
    if not done:
        raise KeyError(cluster_id)
    return done[-1]


def archive_cluster(cluster_id: str) -> bool:
    """Archive, never delete: the record stays with archived=true."""
    done: list[bool] = []

    def _archive(row):
        if not isinstance(row, dict) or row.get("archived"):
            return None
        done.append(True)
        return {**row, "archived": True}

    _store.mutate(cluster_id, _archive)
    return bool(done)


def resolve(c: Cluster, ref: str) -> str:
    """Resolve one of the cluster's $refs to its value (never logged, never stored)."""
    return cfg.resolve_ref(ref) if ref else ""


def namespace_for(c: Cluster, release: str) -> str:
    return f"{c.namespace_prefix}{release}"[:63].rstrip("-")


def default_host(c: Cluster, release: str) -> str:
    return f"{release}{c.host_suffix}" if c.host_suffix else ""


def export_public(rows: Optional[list[Cluster]] = None) -> list[dict]:
    return [c.public() for c in (rows if rows is not None else list_clusters())]


def value_or_none(v: Any) -> Any:
    return v if v not in ("", None) else None
