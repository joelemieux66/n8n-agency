"""Canonical form and fingerprint of an n8n workflow.

Two copies of a workflow on different instances never match byte for byte:
credential ids, node ids, webhook ids, canvas positions and the instance's
error workflow differ by design. The canonical form keeps what a workflow
*does* and drops what only says *where* it lives, so a fingerprint match means
"same workflow" and every difference left is a real change.

Kept: node type, version, parameters, the credential *types* a node uses,
flags such as disabled / retryOnFail / onError, notes; connections; settings.
Connection target order is kept for the legacy (v0) execution order, where n8n
runs branches in that order; under `executionOrder: v1` n8n orders branches by
canvas position, so the targets are sorted.
Dropped: node id, position, webhookId, credential ids and names, pinData,
staticData, meta, the settings' errorWorkflow, and the managed-copy sticky
note n8n Agency adds (MARKER_NODE_NAME).

Pure functions only: no I/O.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

# The sticky note a deployed copy carries. Never part of the comparison.
MARKER_NODE_NAME = "Managed by n8n Agency"
MANAGED_TAG = "managed-by-agency"

_NODE_DROP = {"id", "position", "webhookId", "credentials"}
_SETTINGS_DROP = {"errorWorkflow"}


def _clean(value: Any) -> Any:
    """Drop None values from dicts, recursively; keep everything else."""
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items() if v is not None}
    if isinstance(value, list):
        return [_clean(v) for v in value]
    return value


def is_marker(node: dict) -> bool:
    return (node.get("name") or "") == MARKER_NODE_NAME


def canonical_node(node: dict) -> dict:
    out = {k: v for k, v in node.items() if k not in _NODE_DROP and k != "name"}
    if out.get("disabled") is False:
        out.pop("disabled")
    out.setdefault("parameters", {})
    creds = node.get("credentials") or {}
    if creds:
        out["credentials"] = sorted(creds.keys())
    return _clean(out)


def ordered_connections(workflow: dict | None) -> bool:
    """Whether connection target order matters: n8n's legacy v0 execution order runs them in order."""
    return ((workflow or {}).get("settings") or {}).get("executionOrder") != "v1"


def canonical_connections(connections: dict | None, ordered: bool = False) -> dict:
    """{source node: {output type: [[targets...] per output index]}}.

    Each target list is sorted unless `ordered` (see `ordered_connections`).
    """
    out: dict[str, dict] = {}
    for src, by_type in (connections or {}).items():
        if not isinstance(by_type, dict):
            continue
        kept: dict[str, list] = {}
        for ctype, outputs in by_type.items():
            norm = []
            for targets in outputs or []:
                lst = [
                    {"node": t.get("node"), "type": t.get("type"), "index": t.get("index", 0)}
                    for t in (targets or []) if isinstance(t, dict) and t.get("node") != MARKER_NODE_NAME
                ]
                norm.append(lst if ordered else sorted(lst, key=lambda t: (str(t["node"]), str(t["type"]), t["index"])))
            while norm and not norm[-1]:
                norm.pop()
            if norm:
                kept[ctype] = norm
        if kept and src != MARKER_NODE_NAME:
            out[src] = kept
    return out


def keyed_nodes(workflow: dict) -> dict[str, dict]:
    """{node key: node} without the marker note. The key is the node name.

    n8n keeps names unique, but a workflow written through the API can repeat
    one; a repeated name gets the key "<name> (#2)", "(#3)", ... in node order so
    no node is silently dropped from a comparison or a merge.
    """
    out: dict[str, dict] = {}
    for node in workflow.get("nodes") or []:
        if not isinstance(node, dict) or is_marker(node):
            continue
        name = str(node.get("name", ""))
        key, i = name, 1
        while key in out:
            i += 1
            key = f"{name} (#{i})"
        out[key] = node
    return out


def canonical(workflow: dict) -> dict:
    """The comparable form: {name, nodes: {node key: node}, connections, settings}."""
    nodes = {key: canonical_node(node) for key, node in keyed_nodes(workflow).items()}
    settings = {k: v for k, v in (workflow.get("settings") or {}).items() if k not in _SETTINGS_DROP}
    return {
        "name": workflow.get("name", ""),
        "nodes": nodes,
        "connections": canonical_connections(workflow.get("connections"), ordered_connections(workflow)),
        "settings": _clean(settings),
    }


def fingerprint_of_canonical(canon: dict) -> str:
    # The name is not part of the fingerprint: renaming a copy is not drift in behaviour,
    # and the diff still reports it.
    body = {k: v for k, v in canon.items() if k != "name"}
    raw = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def fingerprint(workflow: dict) -> str:
    return fingerprint_of_canonical(canonical(workflow))


def credential_refs(workflow: dict) -> dict[str, dict[str, str]]:
    """{node key: {credential type: credential id (or name)}}: which credential each node uses.

    Ids only mean something on one instance, so this is for comparing two
    workflows on the same instance (the source against its published versions),
    never a copy against the template.
    """
    out: dict[str, dict[str, str]] = {}
    for key, node in keyed_nodes(workflow).items():
        refs = {}
        for ctype, ref in (node.get("credentials") or {}).items():
            refs[ctype] = str((ref.get("id") or ref.get("name") or "") if isinstance(ref, dict) else ref or "")
        if refs:
            out[key] = refs
    return out


def source_fingerprint(workflow: dict) -> str:
    """The fingerprint plus the credential each node uses, for the source workflow's versions.

    Switching a source node to another credential of the same type is a new
    version; the plain fingerprint (used for copy drift) does not see it.
    """
    raw = json.dumps({"fp": fingerprint(workflow), "creds": credential_refs(workflow)},
                     sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# What a stored template version keeps of an export: what n8n accepts on create, plus tags.
_DEFINITION_KEEP = ("name", "nodes", "connections", "settings")


def definition_from_export(export: dict) -> dict:
    """Strip an exported workflow down to its definition (drops the marker note too)."""
    d = {k: export.get(k) for k in _DEFINITION_KEEP}
    d["nodes"] = [n for n in (d.get("nodes") or []) if isinstance(n, dict) and not is_marker(n)]
    d["connections"] = {
        k: v for k, v in (d.get("connections") or {}).items() if k != MARKER_NODE_NAME
    }
    d["settings"] = d.get("settings") or {}
    d["tags"] = [t.get("name", "") for t in (export.get("tags") or [])
                 if isinstance(t, dict) and t.get("name") and t.get("name") != MANAGED_TAG]
    return d
