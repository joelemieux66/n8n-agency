"""Template bundles: the workflows and Data Tables a template's root workflow refers to.

A workflow names other workflows and tables by id, and every instance has its own ids. This
module finds those references and rewrites them through a map (source id -> target id), the
way the credential map rewrites credential ids. It is pure: no n8n calls, no database.

References handled (spec docs/specs/2026-12-08-template-bundles.md):

- Execute Workflow (`n8n-nodes-base.executeWorkflow`) and Call n8n Workflow tool
  (`@n8n/n8n-nodes-langchain.toolWorkflow`): `parameters.workflowId`, a string id (v1) or a
  resource locator `{"__rl": true, "value", "mode", "cachedResultName", "cachedResultUrl"}`,
  when `parameters.source` is `database` (the default).
- `settings.errorWorkflow`: a string id (the template's error workflow policy decides it).
- `settings.callerIds` under `callerPolicy = workflowsFromAList`: comma-separated ids.
- Data Table nodes (`n8n-nodes-base.dataTable`, and any node type ending in `dataTableTool`):
  `parameters.dataTableId`, a resource locator.

An id given as an expression (`=...`) is not knowable before run time: never rewritten, reported.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
from typing import Any, Iterable, Optional

CALL_TYPES = ("n8n-nodes-base.executeWorkflow", "@n8n/n8n-nodes-langchain.toolWorkflow")


def max_members() -> int:
    try:
        return max(1, int(os.environ.get("AGD_TEMPLATE_BUNDLE_MAX", "25")))
    except ValueError:
        return 25


ERROR_POLICIES = ("instance", "bundle", "none")


def default_options() -> dict:
    """What a new template starts with."""
    return {"include_subworkflows": True, "data_tables": True, "error_workflow": "instance"}


def options_of(template: Optional[dict]) -> dict:
    """The template's bundle options. A template made before bundles has none: everything off,
    so it keeps deploying exactly as it did until someone turns bundling on."""
    raw = (template or {}).get("bundle") or {}
    if not isinstance(raw, dict):
        raw = {}
    policy = raw.get("error_workflow")
    return {"include_subworkflows": bool(raw.get("include_subworkflows")),
            "data_tables": bool(raw.get("data_tables")),
            "error_workflow": policy if policy in ERROR_POLICIES else "instance"}


# ── Reading references ───────────────────────────────────────────────────────


def _is_table_node(node_type: str) -> bool:
    return node_type == "n8n-nodes-base.dataTable" or node_type.endswith("dataTableTool")


def _id_of(value: Any) -> tuple[str, bool]:
    """(id, is_expression) of a workflowId / dataTableId parameter, string or resource locator."""
    raw = value.get("value") if isinstance(value, dict) else value
    if raw is None:
        return "", False
    s = str(raw).strip()
    if s.startswith("="):
        return s, True
    return s, False


def _caller_ids(settings: dict) -> list[str]:
    if settings.get("callerPolicy") != "workflowsFromAList":
        return []
    return [x.strip() for x in str(settings.get("callerIds") or "").split(",") if x.strip()]


def refs(definition: dict) -> dict:
    """Every reference `definition` makes to another workflow or a Data Table.

    {"calls": [{node, id}], "tables": [{node, id, name}], "error_workflow": id,
     "caller_ids": [id], "expressions": [{node, kind}], "unsupported": [{node, id}]}

    `unsupported` lists n8n (API) nodes that name a workflow by id: that id is the source's,
    and it is neither followed nor rewritten.
    """
    out: dict[str, Any] = {"calls": [], "tables": [], "error_workflow": "", "caller_ids": [], "expressions": [],
                           "unsupported": []}
    for n in definition.get("nodes") or []:
        if not isinstance(n, dict):
            continue
        t = str(n.get("type") or "")
        p = n.get("parameters") or {}
        if t in CALL_TYPES:
            if (p.get("source") or "database") != "database":
                continue
            wid, expr = _id_of(p.get("workflowId"))
            if expr:
                out["expressions"].append({"node": n.get("name", ""), "kind": "workflow"})
            elif wid:
                out["calls"].append({"node": n.get("name", ""), "id": wid})
        elif t == "n8n-nodes-base.n8n" and p.get("workflowId"):
            wid, expr = _id_of(p.get("workflowId"))
            if expr:
                out["expressions"].append({"node": n.get("name", ""), "kind": "workflow"})
            elif wid:
                out["unsupported"].append({"node": n.get("name", ""), "id": wid})
        elif _is_table_node(t):
            ref = p.get("dataTableId")
            tid, expr = _id_of(ref)
            if expr:
                out["expressions"].append({"node": n.get("name", ""), "kind": "table"})
            elif tid:
                name = ref.get("cachedResultName", "") if isinstance(ref, dict) else ""
                out["tables"].append({"node": n.get("name", ""), "id": tid, "name": name})
    settings = definition.get("settings") or {}
    out["error_workflow"] = str(settings.get("errorWorkflow") or "")
    out["caller_ids"] = _caller_ids(settings)
    return out


def called_ids(definition: dict) -> list[str]:
    """Workflow ids `definition` calls, in order, once each."""
    seen: list[str] = []
    for c in refs(definition)["calls"]:
        if c["id"] not in seen:
            seen.append(c["id"])
    return seen


def table_ids(definitions: Iterable[dict]) -> list[str]:
    seen: list[str] = []
    for d in definitions:
        for t in refs(d)["tables"]:
            if t["id"] not in seen:
                seen.append(t["id"])
    return seen


# ── Rewriting references ─────────────────────────────────────────────────────


def _rewrite_locator(value: Any, mapping: dict, names: dict, url_prefix: str) -> Any:
    if isinstance(value, dict):
        old = str(value.get("value") or "")
        if old.startswith("=") or old not in mapping:
            return value
        new = dict(value)
        new["value"] = mapping[old]
        if "cachedResultUrl" in new:
            new["cachedResultUrl"] = f"{url_prefix}{mapping[old]}"
        if names.get(mapping[old]):
            new["cachedResultName"] = names[mapping[old]]
        return new
    s = str(value) if value is not None else ""
    return mapping.get(s, value) if s and not s.startswith("=") else value


def rewrite(definition: dict, wf_map: dict, table_map: Optional[dict] = None,
            names: Optional[dict] = None, keep: Iterable[str] = ()) -> tuple[dict, list[str]]:
    """`definition` with workflow and table ids mapped; ids not in a map are left as they are.

    `names` (new id -> name) refreshes `cachedResultName`. `settings.errorWorkflow` is mapped
    when the map knows it (the caller has already set it by the template's error policy).
    `callerIds` keep the ids the map knows (mapped) and the ids in `keep` (bundle workflows not
    written yet, mapped on a later pass); any other is dropped, with a note, since it names a
    workflow on the source instance.
    """
    wf_map = {str(k): str(v) for k, v in (wf_map or {}).items() if k and v}
    table_map = {str(k): str(v) for k, v in (table_map or {}).items() if k and v}
    names = names or {}
    keep = set(keep) | set(wf_map.values())  # ids already on the target stay in a caller list
    out = copy.deepcopy(definition)
    notes: list[str] = []
    for n in out.get("nodes") or []:
        if not isinstance(n, dict):
            continue
        t = str(n.get("type") or "")
        p = n.get("parameters")
        if not isinstance(p, dict):
            continue
        if t in CALL_TYPES and (p.get("source") or "database") == "database" and "workflowId" in p:
            p["workflowId"] = _rewrite_locator(p["workflowId"], wf_map, names, "/workflow/")
        elif _is_table_node(t) and "dataTableId" in p and table_map:
            p["dataTableId"] = _rewrite_locator(p["dataTableId"], table_map, names, "/projects/")
            loc = p["dataTableId"]
            if isinstance(loc, dict) and "cachedResultUrl" in loc:
                loc.pop("cachedResultUrl", None)  # the URL carries a project id that differs per instance
    settings = out.get("settings")
    if isinstance(settings, dict):
        ids = _caller_ids(settings)
        if ids:
            kept = [wf_map.get(i, i) for i in ids if i in wf_map or i in keep]
            dropped = [i for i in ids if i not in wf_map and i not in keep]
            if dropped:
                notes.append(f"Caller list: {len(dropped)} workflow(s) outside the template dropped.")
            settings["callerIds"] = ",".join(kept)
        err = str(settings.get("errorWorkflow") or "")
        if err in wf_map:
            settings["errorWorkflow"] = wf_map[err]
    return out, notes


def invert(mapping: dict) -> dict:
    return {v: k for k, v in (mapping or {}).items() if k and v}


# ── Order and fingerprints ───────────────────────────────────────────────────


def callees_first(members: list[dict]) -> list[dict]:
    """Members ordered so a workflow comes after the ones it calls (cycles keep their input order)."""
    by_key = {m["key"]: m for m in members}
    done: list[str] = []
    visiting: set[str] = set()

    def visit(key: str) -> None:
        if key in done or key in visiting or key not in by_key:
            return
        visiting.add(key)
        for callee in called_ids(by_key[key].get("definition") or {}):
            visit(callee)
        visiting.discard(key)
        done.append(key)

    for m in members:
        visit(m["key"])
    return [by_key[k] for k in done]


def version_fingerprint(root_fp: str, members: list[dict], tables: list[dict]) -> str:
    """One fingerprint for a version: the root's, plus each member's and each table's schema.

    A template with no members keeps its root fingerprint, so versions from before bundles compare the same."""
    if not members and not tables:
        return root_fp
    parts = {
        "root": root_fp,
        "members": sorted((m["key"], m.get("role", "sub"), m.get("fingerprint", "")) for m in members),
        "tables": sorted((t["key"], json.dumps(table_schema(t), sort_keys=True)) for t in tables),
    }
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


def table_schema(table: dict) -> dict:
    cols = sorted((c.get("index", 0), c.get("name", ""), c.get("type", "string")) for c in table.get("columns") or [])
    return {"name": table.get("name", ""), "columns": [{"name": n, "type": t} for _, n, t in cols]}
