"""Readable diff and three-way merge of n8n workflows.

`diff(base, other)` answers "what is different in `other` compared to `base`"
in terms an operator reads: nodes added, removed or modified (by node name),
and for a modified node each field that changed, as a dotted path with the
value before and after. Connections and settings are listed the same way.

`merge(base, theirs, mine)` applies the template's changes (base -> theirs) to
a copy that may carry local edits (base -> mine). It merges per node, and
inside a node per top-level field and top-level parameter key. When both sides
changed the same field differently it reports a conflict and returns no
workflow: nothing is guessed.

Both work on full workflow dicts; comparisons go through the canonical form, so
credential ids, positions and node ids never count as changes.

Pure functions only: no I/O.
"""

from __future__ import annotations

import copy
from typing import Any

from backend.modules.n8n_templates.fingerprint import (
    canonical,
    canonical_connections,
    canonical_node,
    credential_refs,
    is_marker,
    keyed_nodes,
    ordered_connections,
)

_MISSING = object()


# ── Diff ─────────────────────────────────────────────────────────────────────


def _flatten(value: Any, prefix: str = "") -> dict[str, Any]:
    """{dotted path: leaf}. Lists of scalars stay one leaf; lists of dicts are indexed."""
    if isinstance(value, dict):
        if not value:
            return {prefix: {}} if prefix else {}
        out: dict[str, Any] = {}
        for k, v in value.items():
            out.update(_flatten(v, f"{prefix}.{k}" if prefix else str(k)))
        return out
    if isinstance(value, list) and value and all(isinstance(v, dict) for v in value):
        out = {}
        for i, v in enumerate(value):
            out.update(_flatten(v, f"{prefix}[{i}]"))
        return out
    return {prefix: value}


def _field_changes(before: dict, after: dict) -> list[dict[str, Any]]:
    fb, fa = _flatten(before), _flatten(after)
    changes = []
    for path in sorted(set(fb) | set(fa)):
        b, a = fb.get(path, _MISSING), fa.get(path, _MISSING)
        if b == a:
            continue
        entry: dict[str, Any] = {
            "path": path,
            "before": None if b is _MISSING else b,
            "after": None if a is _MISSING else a,
            "change": "added" if b is _MISSING else "removed" if a is _MISSING else "modified",
        }
        if any(isinstance(v, str) and "\n" in v for v in (entry["before"], entry["after"])):
            entry["multiline"] = True
        changes.append(entry)
    return changes


def _node_fields(node: dict) -> dict:
    """A canonical node with parameters prefixed, so paths read `parameters.url`."""
    return dict(node)


def _edges(conns: dict) -> set[tuple[str, str, int, str, str, int]]:
    out = set()
    for src, by_type in conns.items():
        for ctype, outputs in by_type.items():
            for idx, targets in enumerate(outputs):
                for t in targets:
                    out.add((src, ctype, idx, str(t["node"]), str(t["type"]), int(t["index"])))
    return out


def _edge_entry(e: tuple, change: str) -> dict[str, Any]:
    entry: dict[str, Any] = {"from": e[0], "output": e[2], "kind": e[1], "to": e[3], "change": change}
    # The target port, when it is not the default first main input (a Merge node's input 2, an AI port).
    if e[4] != "main" or e[5] != 0:
        entry["to_kind"], entry["to_input"] = e[4], e[5]
    return entry


def _target_key(t: dict) -> tuple:
    return (str(t["node"]), str(t["type"]), t["index"])


def _reordered(bc: dict, oc: dict) -> list[dict[str, Any]]:
    """Output slots whose targets are the same but in another order (only kept for v0 workflows)."""
    out = []
    for src in sorted(set(bc) & set(oc)):
        for ctype in sorted(set(bc[src]) & set(oc[src])):
            for idx, (bt, ot) in enumerate(zip(bc[src][ctype], oc[src][ctype])):
                if bt != ot and sorted(bt, key=_target_key) == sorted(ot, key=_target_key):
                    out.append({"from": src, "output": idx, "kind": ctype,
                                "to": ", ".join(str(t["node"]) for t in ot), "change": "reordered"})
    return out


def _credential_changes(base_wf: dict, other_wf: dict) -> list[dict[str, Any]]:
    """Nodes present on both sides whose credential of one type points at another credential."""
    bref, oref = credential_refs(base_wf), credential_refs(other_wf)
    bnodes, onodes = keyed_nodes(base_wf), keyed_nodes(other_wf)
    out = []
    for key in sorted(set(bref) & set(oref)):
        for ctype in sorted(set(bref[key]) & set(oref[key])):
            if bref[key][ctype] != oref[key][ctype]:
                b = (bnodes[key].get("credentials") or {}).get(ctype)
                o = (onodes[key].get("credentials") or {}).get(ctype)
                out.append({"node": key, "cred_type": ctype,
                            "before": (b.get("name") if isinstance(b, dict) else None) or bref[key][ctype],
                            "after": (o.get("name") if isinstance(o, dict) else None) or oref[key][ctype]})
    return out


def diff(base_wf: dict, other_wf: dict, credentials: bool = False) -> dict[str, Any]:
    """What `other_wf` changes compared to `base_wf`.

    `credentials=True` also reports a node switched to another credential of the
    same type. Only meaningful for two workflows on one instance (the source
    against a published version): a copy's credential ids differ by design.
    """
    base, other = canonical(base_wf), canonical(other_wf)
    positions = _positions(other_wf) | {k: v for k, v in _positions(base_wf).items()
                                        if k not in _positions(other_wf)}
    types = {k: n.get("type", "") for wf in (base_wf, other_wf) for k, n in keyed_nodes(wf).items()}

    nodes: list[dict[str, Any]] = []
    for name in sorted(set(base["nodes"]) | set(other["nodes"])):
        b, o = base["nodes"].get(name), other["nodes"].get(name)
        if b == o:
            continue
        if b is None:
            entry = {"name": name, "change": "added", "fields": _field_changes({}, _node_fields(o))}
        elif o is None:
            entry = {"name": name, "change": "removed", "fields": _field_changes(_node_fields(b), {})}
        else:
            entry = {"name": name, "change": "modified", "fields": _field_changes(_node_fields(b), _node_fields(o))}
        entry["type"] = types.get(name, "")
        nodes.append(entry)

    eb, eo = _edges(base["connections"]), _edges(other["connections"])
    connections = (
        [_edge_entry(e, "added") for e in sorted(eo - eb)]
        + [_edge_entry(e, "removed") for e in sorted(eb - eo)]
        + _reordered(base["connections"], other["connections"])
    )

    settings = _field_changes(base["settings"], other["settings"])
    renamed = base["name"] != other["name"]

    summary = {
        "nodes_added": sum(1 for n in nodes if n["change"] == "added"),
        "nodes_removed": sum(1 for n in nodes if n["change"] == "removed"),
        "nodes_modified": sum(1 for n in nodes if n["change"] == "modified"),
        "connections_changed": len(connections),
        "settings_changed": len(settings),
        "renamed": renamed,
    }
    summary["total"] = (summary["nodes_added"] + summary["nodes_removed"] + summary["nodes_modified"]
                        + summary["connections_changed"] + summary["settings_changed"] + int(renamed))
    cred_changes = _credential_changes(base_wf, other_wf) if credentials else []
    for c in cred_changes:
        node = next((n for n in nodes if n["name"] == c["node"]), None)
        if node is None:
            node = {"name": c["node"], "change": "modified", "fields": [], "type": types.get(c["node"], "")}
            nodes.append(node)
        node["fields"].append({"path": f"credentials.{c['cred_type']}", "before": c["before"], "after": c["after"],
                               "change": "modified"})
    if credentials:
        summary["credentials_changed"] = len(cred_changes)
        summary["total"] += len(cred_changes)
    return {
        "summary": summary,
        "nodes": nodes,
        "connections": connections,
        "settings": settings,
        "name": {"before": base["name"], "after": other["name"]} if renamed else None,
        # Every node of either side, with where to draw it and how it changed.
        "map": _map(base, other, positions, types, nodes),
    }


def _positions(wf: dict) -> dict[str, list]:
    out = {}
    for key, n in keyed_nodes(wf).items():
        pos = n.get("position")
        if isinstance(pos, list) and len(pos) == 2:
            out[key] = pos
    return out


def _map(base: dict, other: dict, positions: dict, types: dict, nodes: list) -> dict[str, Any]:
    state = {n["name"]: n["change"] for n in nodes}
    items = []
    for name in sorted(set(base["nodes"]) | set(other["nodes"])):
        items.append({
            "name": name,
            "type": types.get(name, ""),
            "position": positions.get(name, [0, 0]),
            "change": state.get(name, "unchanged"),
        })
    edges = [{"from": e[0], "to": e[3]} for e in sorted(_edges(base["connections"]) | _edges(other["connections"]))]
    return {"nodes": items, "edges": edges}


def summarize(d: dict) -> str:
    """One line for a list badge: '2 nodes modified, 1 node added, 1 connection changed'."""
    s = d["summary"]
    parts = []
    for key, label in (("nodes_modified", "node modified"), ("nodes_added", "node added"),
                       ("nodes_removed", "node removed"), ("connections_changed", "connection changed"),
                       ("settings_changed", "setting changed"),
                       ("credentials_changed", "credential switched")):
        n = s.get(key, 0)
        if n:
            word = label.replace("node ", "nodes ").replace("connection ", "connections ").replace(
                "setting ", "settings ").replace("credential ", "credentials ") if n > 1 else label
            parts.append(f"{n} {word}")
    if s["renamed"]:
        parts.append("renamed")
    return ", ".join(parts) or "no changes"


# ── Three-way merge ──────────────────────────────────────────────────────────


def _nodes_by_name(wf: dict) -> dict[str, dict]:
    return keyed_nodes(wf)


def _same(a: dict | None, b: dict | None) -> bool:
    if a is None or b is None:
        return a is b
    return canonical_node(a) == canonical_node(b)


def _merge_dict_keys(base: dict, theirs: dict, mine: dict, where: str, conflicts: list) -> dict:
    """Per-key three-way merge of one level of a dict."""
    out = copy.deepcopy(mine)
    for key in set(base) | set(theirs) | set(mine):
        b, t, m = base.get(key, _MISSING), theirs.get(key, _MISSING), mine.get(key, _MISSING)
        if t == b or t == m:
            continue  # template did not change it, or both made the same change
        if m == b:
            if t is _MISSING:
                out.pop(key, None)
            else:
                out[key] = copy.deepcopy(t)
            continue
        conflicts.append({"where": where, "field": key, "base": _plain(b), "template": _plain(t), "local": _plain(m)})
    return out


def _plain(v: Any) -> Any:
    return None if v is _MISSING else v


def _merge_creds(name: str, b: dict, t: dict, m: dict, conflicts: list) -> Any:
    """Credentials of a node both sides changed, compared by type like the canonical form.

    Credential ids differ per instance by design (the template's are remapped, the
    copy's may be switched by hand), so only the set of types can conflict; the
    copy's ref stays for every type the result still uses.
    """
    bc, tc, mc = (b.get("credentials") or {}), (t.get("credentials") or {}), (m.get("credentials") or {})
    if set(tc) == set(bc):
        result = mc
    elif set(mc) == set(bc) or set(mc) == set(tc):
        result = {**tc, **{k: v for k, v in mc.items() if k in tc}}
    else:
        conflicts.append({"where": f"node '{name}'", "field": "credentials", "base": sorted(bc),
                          "template": sorted(tc), "local": sorted(mc)})
        return _MISSING
    return copy.deepcopy(result) if result else _MISSING


def _merge_node(name: str, b: dict, t: dict, m: dict, conflicts: list) -> dict:
    """Both sides changed this node: merge top-level fields, and parameters per key."""
    before = len(conflicts)
    creds = _merge_creds(name, b, t, m, conflicts)
    skip = {"parameters", "id", "position", "name", "webhookId", "credentials"}
    bt = {k: v for k, v in b.items() if k not in skip}
    tt = {k: v for k, v in t.items() if k not in skip}
    mt = {k: v for k, v in m.items() if k not in skip}
    merged_top = _merge_dict_keys(bt, tt, mt, f"node '{name}'", conflicts)
    params = _merge_dict_keys(b.get("parameters") or {}, t.get("parameters") or {}, m.get("parameters") or {},
                              f"node '{name}' parameters", conflicts)
    if len(conflicts) > before:
        return m
    out = {**merged_top, "parameters": params, "name": m.get("name", name)}
    if creds is not _MISSING:
        out["credentials"] = creds
    for k in ("id", "position", "webhookId"):
        if k in m:
            out[k] = m[k]
    return out


def merge(base_wf: dict, theirs_wf: dict, mine_wf: dict) -> tuple[dict | None, list[dict]]:
    """Apply base -> theirs onto mine. Returns (merged workflow, []) or (None, conflicts).

    The merged workflow starts from `mine` (its ids, positions, credentials and
    any marker note stay) and takes the template's changes where the copy left
    that part alone.
    """
    conflicts: list[dict] = []
    bn, tn, mn = _nodes_by_name(base_wf), _nodes_by_name(theirs_wf), _nodes_by_name(mine_wf)
    result: dict[str, dict] = {}
    for name in list(mn) + [n for n in tn if n not in mn]:
        b, t, m = bn.get(name), tn.get(name), mn.get(name)
        if _same(t, b):
            if m is not None:
                result[name] = m
            continue
        if _same(m, b):
            if t is not None:
                node = copy.deepcopy(t)
                if m is not None:
                    for k in ("id", "position", "webhookId"):
                        if k in m:
                            node[k] = m[k]
                    # Credential ids are not part of _same: the copy's credential stays for every
                    # type the template still uses (a hand-switched one included).
                    mine_creds = {k: v for k, v in (m.get("credentials") or {}).items()
                                  if k in (node.get("credentials") or {})}
                    if mine_creds:
                        node["credentials"] = {**node["credentials"], **mine_creds}
                result[name] = node
            continue
        if _same(m, t):
            if m is not None:
                result[name] = m
            continue
        if b is None or t is None or m is None:
            what = ("added on both sides with different content" if b is None
                    else "removed by the template but changed locally" if t is None
                    else "changed by the template but removed locally")
            conflicts.append({"where": f"node '{name}'", "field": "", "base": None, "template": None,
                              "local": None, "note": what})
            continue
        result[name] = _merge_node(name, b, t, m, conflicts)

    ordered = any(ordered_connections(w) for w in (base_wf, theirs_wf, mine_wf))
    bc = canonical_connections(base_wf.get("connections"), ordered)
    tc = canonical_connections(theirs_wf.get("connections"), ordered)
    mc_raw = {k: v for k, v in (mine_wf.get("connections") or {}).items()}
    mc = canonical_connections(mc_raw, ordered)
    tc_raw = theirs_wf.get("connections") or {}
    conns = copy.deepcopy(mc_raw)
    for src in set(bc) | set(tc) | set(mc):
        b, t, m = bc.get(src), tc.get(src), mc.get(src)
        if t == b or t == m:
            continue
        if m == b:
            if t is None:
                conns.pop(src, None)
            else:
                conns[src] = copy.deepcopy(tc_raw.get(src))
            continue
        conflicts.append({"where": f"connections from '{src}'", "field": "", "base": b, "template": t, "local": m})

    # settings.errorWorkflow is a workflow id on the copy's own instance (the deploy sets it per
    # copy), so it never conflicts: the copy keeps its value.
    def _no_err(s: dict) -> dict:
        return {k: v for k, v in (s or {}).items() if k != "errorWorkflow"}

    mine_settings = mine_wf.get("settings") or {}
    settings = _merge_dict_keys(_no_err(base_wf.get("settings")), _no_err(theirs_wf.get("settings")),
                                _no_err(mine_settings), "settings", conflicts)
    if "errorWorkflow" in mine_settings:
        settings["errorWorkflow"] = mine_settings["errorWorkflow"]

    name = mine_wf.get("name", "")
    if theirs_wf.get("name") != base_wf.get("name") and mine_wf.get("name") == base_wf.get("name"):
        name = theirs_wf.get("name", name)

    if conflicts:
        return None, conflicts
    markers = [n for n in (mine_wf.get("nodes") or []) if isinstance(n, dict) and is_marker(n)]
    merged = dict(mine_wf)
    merged["name"] = name
    merged["nodes"] = list(result.values()) + markers
    merged["connections"] = conns
    merged["settings"] = settings
    return merged, []
