"""The in-process toolset — same six tools as agent/tools_http.py, zero HTTP.

Running inside the dashboard, the agent does not need to call its own public API
over loopback (which would require provisioning an AGD_API_KEY against ourselves).
Each tool is `async def` and calls the owning module directly; the graph's agent
node is async too, so the whole loop stays on the event loop with no
run_coroutine_threadsafe gymnastics.

Names, signatures, and docstrings are kept identical to the HTTP set: the
docstrings are the spec the model sees, and the two toolsets must be
interchangeable behind build_graph(llm, tools).
"""

from __future__ import annotations

import json as _json
import os as _os
import time as _time
from typing import Any

from langchain_core.tools import tool


@tool
async def list_recent_errors(limit: int = 10) -> list[dict]:
    """List the most recent n8n workflow errors n8n Agency has collected.

    Returns rows with id, workflow_id, workflow_name, execution_id, node_name,
    error_message, error_type, occurred_at. Start here to pick what to triage.
    """
    from backend.config import get_active_instance_id
    from backend.modules.errors import collector

    scope = get_active_instance_id() or ""
    return await collector.get_errors(limit=limit, instance_id=scope)


@tool
async def errors_for_workflow(workflow_id: str, limit: int = 20) -> list[dict]:
    """List recent errors for ONE workflow id. Use to judge whether a failure is a
    one-off or a recurring pattern."""
    from backend.config import get_active_instance_id
    from backend.modules.errors import collector

    scope = get_active_instance_id() or ""
    return await collector.get_errors(limit=limit, workflow_id=workflow_id, instance_id=scope)


@tool
async def get_workflow(workflow_id: str) -> dict:
    """Fetch a workflow's definition (its nodes, connections, settings) from the
    active n8n instance. Use to understand the node that failed and what feeds it."""
    from backend.modules.n8n_proxy import client

    return await client.get_workflow(workflow_id)


@tool
async def list_executions(workflow_id: str = "", status: str = "", limit: int = 10) -> Any:
    """List recent executions, optionally filtered by workflow_id and status
    (e.g. 'error'). Use to see how often a workflow runs and how often it fails."""
    from backend.modules.n8n_proxy import client

    return await client.list_executions(workflow_id, status, limit, fresh=True)


@tool
async def get_execution(execution_id: str) -> dict:
    """Fetch a single execution by id, including its run data / error detail. This
    is where the actual failure payload and stack live — inspect it before
    proposing a fix."""
    from backend.modules.n8n_proxy import client

    return await client.get_execution(execution_id)


@tool
async def fleet_health() -> dict:
    """Get the HA summary for the active instance: health_status, workflow_count,
    error_count_24h, last_execution_at, and agent-run counts. Use for context on
    whether this error is part of a broader outage."""
    from backend.modules.public_api.summary import build_ha_summary

    return await build_ha_summary()


TOOLS = [
    list_recent_errors,
    errors_for_workflow,
    get_workflow,
    list_executions,
    get_execution,
    fleet_health,
]


# ── Workspace (harness) tools ───────────────────────────────────────────────
#
# Async wrappers over the assistant's workspace tools so fleet agents read and
# write the same vault. Reads ship to every tool-loop agent; writes only when
# the AgentDef sets workspace_write, so a read-only agent stays read-only.


async def _ws(name: str, args: dict) -> str:
    from backend.modules.assistant.workspace_tools import execute_workspace_tool

    return await execute_workspace_tool(name, args)


@tool
async def workspace_list(path: str = "") -> str:
    """List files and folders in the workspace (the harness). `path` is an optional
    folder prefix such as 'agent/' or 'skills/'; empty lists the whole tree.
    Conventions: user/ human notes, agent/ agent scratch and reports, docs/,
    workflows/ saved n8n JSON, research/, shared/ canonical facts, skills/ n8n skills."""
    return await _ws("workspace_list", {"path": path})


@tool
async def workspace_read(path: str) -> str:
    """Read one workspace file and return its full contents. Use it for AGENTS.md
    (the instructions that steer every agent), skills/<skill>/SKILL.md, or a
    note another run left under agent/."""
    return await _ws("workspace_read", {"path": path})


@tool
async def workspace_search(query: str, tag: str = "") -> str:
    """Full-text search across the workspace (title, body, tags). Returns matching
    paths with snippets. Use it to find earlier triage notes or runbooks."""
    return await _ws("workspace_search", {"query": query, "tag": tag})


@tool
async def workspace_write(path: str, content: str) -> str:
    """Create or overwrite a workspace file (parent folders are created). Save
    triage notes under agent/triage/<workflow-or-error-id>.md and health reports
    under agent/health/<date>.md. Never write under user/."""
    return await _ws("workspace_write", {"path": path, "content": content})


@tool
async def workspace_append(path: str, content: str) -> str:
    """Append to a workspace file (created if missing). Good for a running log
    such as agent/triage/log.md."""
    return await _ws("workspace_append", {"path": path, "content": content})


@tool
async def workspace_archive(path: str) -> str:
    """Soft-delete a workspace file by moving it to the archive. Never hard-deletes."""
    return await _ws("workspace_archive", {"path": path})


WORKSPACE_READ_TOOLS = [workspace_list, workspace_read, workspace_search]
WORKSPACE_WRITE_TOOLS = [workspace_write, workspace_append, workspace_archive]


def fleet_tools(workspace_write: bool = False) -> list:
    """The toolset a tool-loop agent binds: the n8n read tools, the workspace
    reads, and the workspace writes only when the agent is allowed to write."""
    tools = [*TOOLS, *WORKSPACE_READ_TOOLS]
    if workspace_write:
        tools.extend(WORKSPACE_WRITE_TOOLS)
    return tools


# Every @tool a workspace agent may declare in its manifest, by name.
TOOL_REGISTRY = {t.name: t for t in [*TOOLS, *WORKSPACE_READ_TOOLS, *WORKSPACE_WRITE_TOOLS]}


def resolve_tools(names: list[str] | None) -> list:
    """Resolve manifest tool names to @tool objects (unknown names skipped).

    Empty/None means the read-only default (n8n reads + workspace reads), so an
    unscoped agent never gets a workspace write it did not ask for. MCP names
    (`mcp__server__tool`) resolve from the read-only cache the runner pre-warms."""
    if not names:
        return fleet_tools(workspace_write=False)
    from . import tools_mcp

    local = [TOOL_REGISTRY[n] for n in names if n in TOOL_REGISTRY]
    return local + tools_mcp.resolve_cached([n for n in names if tools_mcp.is_mcp_name(n)])


def tool_catalog() -> list[dict]:
    """[{name, description, write}] for the Code Lab register dialog."""
    writes = {t.name for t in WORKSPACE_WRITE_TOOLS}
    return [
        {"name": t.name, "description": (t.description or "").strip(), "write": t.name in writes}
        for t in TOOL_REGISTRY.values()
    ]


# ── Remediation ops (used by the Remediator agent) ──────────────────────────
#
# These are plain async helpers, NOT LLM @tools: the Remediator graph calls them
# deterministically from its apply node (snapshot -> write -> verify), rather than
# letting the model free-call a workflow-mutating tool. They live here (dashboard
# side) so the graph in agent/ stays pure; registry injects them as `ops`.

_SNAPSHOT_DIR = "/app/data/remediation-snapshots"
# Code-node script fields, newest n8n naming first.
_CODE_FIELDS = ("jsCode", "functionCode", "code", "pythonCode")


def _find_node(raw: dict, node_name: str) -> dict | None:
    for n in raw.get("nodes") or []:
        if n.get("name") == node_name:
            return n
    return None


def _code_field(node: dict) -> str:
    params = node.get("parameters") or {}
    for f in _CODE_FIELDS:
        if isinstance(params.get(f), str):
            return f
    return ""


async def _resolve_wf_id(workflow_id: str) -> str:
    """The assessor sometimes hands us an n8n EXECUTION id (all digits) instead of the
    workflow id — the triage prose is full of execution numbers and the structured
    extraction grabs one. n8n workflow ids are alphanumeric, so an all-digit id is an
    execution id: resolve it to its real workflow id before we 404 the locate/apply."""
    wid = (workflow_id or "").strip()
    if not wid or not wid.isdigit():
        return wid
    try:
        from backend.modules.n8n_proxy import client

        ex = await client.get_execution(wid)
        resolved = str((ex or {}).get("workflow_id") or "").strip()
        return resolved or wid
    except Exception:
        return wid


async def rem_locate_code(workflow_id: str, node_name: str) -> dict:
    """Find the target code node. Returns {found, field, code, workflow_name, workflow_id, error}."""
    from backend.modules.n8n_proxy import client

    workflow_id = await _resolve_wf_id(workflow_id)
    raw = await client.get_workflow_raw(workflow_id)
    if not raw:
        return {"found": False, "error": f"workflow {workflow_id} not found"}
    node = _find_node(raw, node_name)
    if node is None:
        names = [n.get("name") for n in raw.get("nodes") or []]
        return {"found": False, "error": f"node '{node_name}' not found", "nodes": names}
    field = _code_field(node)
    if not field:
        return {"found": False, "error": f"node '{node_name}' is not a code node"}
    return {
        "found": True, "field": field,
        "code": (node.get("parameters") or {}).get(field, ""),
        "workflow_name": raw.get("name", workflow_id),
        "workflow_id": workflow_id,
    }


async def rem_snapshot(workflow_id: str) -> dict:
    """Write the current raw workflow JSON to disk for one-call rollback."""
    from backend.modules.n8n_proxy import client

    raw = await client.get_workflow_raw(workflow_id)
    if not raw:
        return {"ok": False, "error": "workflow not found"}
    _os.makedirs(_SNAPSHOT_DIR, exist_ok=True)
    path = _os.path.join(_SNAPSHOT_DIR, f"{workflow_id}-{int(_time.time())}.json")
    with open(path, "w", encoding="utf-8") as f:
        _json.dump(raw, f, ensure_ascii=False, indent=2)
    return {"ok": True, "path": path}


async def rem_apply_code(workflow_id: str, node_name: str, field: str, new_code: str) -> dict:
    """Patch one code node's script and PUT the workflow back. The live write."""
    from backend.modules.n8n_proxy import client

    raw = await client.get_workflow_raw(workflow_id)
    if not raw:
        return {"success": False, "error": "workflow not found"}
    node = _find_node(raw, node_name)
    if node is None:
        return {"success": False, "error": f"node '{node_name}' not found"}
    node.setdefault("parameters", {})[field] = new_code
    return await client.put_workflow_full(workflow_id, raw)


async def rem_rerun(workflow_id: str) -> dict:
    """Best-effort re-run to confirm the fix (manual-trigger workflows may not run)."""
    from backend.modules.n8n_proxy import client

    try:
        return await client.trigger_workflow(workflow_id)
    except Exception as e:  # noqa: BLE001
        return {"success": False, "error": str(e)}


async def rem_notify(payload: dict) -> dict:
    """Page a human on Slack when the pipeline can't safely auto-remediate.

    Used by the autonomous pipeline's escalate node (not auto-fixable, or the reviewer
    kept rejecting). Routes through the notifications module so it inherits channel
    routing + coalescing; injected as an op so the graph in agent/ stays pure."""
    from backend.modules.notifications import dispatch

    reason = payload.get("reason", "escalation")
    title = payload.get("title", "Incident escalation")
    wf = payload.get("workflow_id", "")
    sev = payload.get("severity", "")
    triage = (payload.get("triage_md") or "").strip()
    proposal = (payload.get("proposal") or "").strip()

    header = f":rotating_light: *{title}*"
    parts = [f"reason: {reason}", f"severity: {sev}" if sev else "", f"workflow: `{wf}`" if wf else ""]
    meta = " · ".join(p for p in parts if p)
    body_parts = [header, meta]
    if triage:
        body_parts.append(triage[:1500])
    if proposal:
        body_parts.append("*Rejected proposal:*\n" + proposal[:1500])
    body_parts.append("_The autonomous pipeline stopped here and needs a human._")
    text = "\n\n".join(p for p in body_parts if p)

    try:
        res = await dispatch.send("incident.escalation", text)
        # A page is "delivered" if ANY configured sink accepted it. dispatch.send sets
        # the aggregate ok=False when an unconfigured sink (e.g. discord) stubs out, so
        # don't read the aggregate — a successful Slack post is a successful page.
        results = res.get("results") or {}
        ok = any(v.get("ok") for v in results.values()) if results else bool(res.get("ok"))
        return {"ok": ok, "detail": res}
    except Exception as e:  # noqa: BLE001 — escalation must never crash the graph
        return {"ok": False, "error": str(e)}


async def rem_report(payload: dict) -> dict:
    """Post an incident OUTCOME (an applied fix, a failed write, or an escalation) to
    the Slack error channel, so the whole story — error in, action out — lands in one
    place. Routes via the errors.n8n_workflow event class, whose webhook resolves to
    ERROR_REPORT_WEBHOOK_SLACK. Best-effort; never raises into the graph."""
    from backend.modules.notifications import dispatch

    kind = payload.get("kind", "update")
    wf = payload.get("workflow_id", "")
    wf_name = payload.get("workflow_name", "") or wf
    node = payload.get("node_name", "")
    summary = (payload.get("summary") or "").strip()
    header = {
        "applied": ":white_check_mark: *Auto-remediated by the incident agent*",
        "failed": ":x: *Auto-remediation failed*",
        "escalated": ":raising_hand: *Incident escalated to a human*",
    }.get(kind, ":information_source: *Incident update*")
    meta = " · ".join(
        p for p in [f"workflow: {wf_name} (`{wf}`)" if wf else "", f"node: `{node}`" if node else ""] if p
    )
    text = "\n\n".join(p for p in [header, meta, summary[:1500]] if p)
    try:
        res = await dispatch.send("errors.n8n_workflow", text)
        return {"ok": bool(res.get("ok")), "detail": res}
    except Exception as e:  # noqa: BLE001 — reporting must never crash the graph
        return {"ok": False, "error": str(e)}


# ── Audit ops (used by the Workflow Auditor) ──────────────────────────────


async def _workflow_id_for_error(error_id: int) -> str:
    from backend.database import get_db

    db = await get_db()
    cur = await db.execute("SELECT workflow_id FROM errors WHERE id = ?", (error_id,))
    row = await cur.fetchone()
    await cur.close()
    return str(row["workflow_id"]) if row else ""


async def _latest_failing_workflow_id() -> str:
    from backend.config import get_active_instance_id
    from backend.modules.errors import collector

    rows = await collector.get_errors(limit=1, instance_id=get_active_instance_id() or "")
    return str(rows[0].get("workflow_id") or "") if rows else ""


async def audit_resolve_workflow(target: str) -> dict | None:
    """Turn a run target into one raw workflow.

    "latest" = the workflow behind the newest error; all digits = an n8n Agency
    error id; otherwise an n8n workflow id, then a name fragment (first match).
    """
    from backend.modules.n8n_proxy import client

    ref = (target or "").strip()
    if not ref or ref == "latest":
        ref = await _latest_failing_workflow_id()
    elif ref.isdigit():
        ref = await _workflow_id_for_error(int(ref))
    if not ref:
        return None
    raw = await client.get_workflow_raw(ref)
    if raw:
        return raw
    listing = await client.list_workflows(name_contains=ref, limit=250, fresh=True)
    items = listing.get("workflows") or listing.get("items") or []
    if not items:
        return None
    exact = [w for w in items if (w.get("name") or "").lower() == ref.lower()]
    wid = (exact or items)[0].get("id") or ""
    return (await client.get_workflow_raw(wid)) or None if wid else None


AUDIT_OPS = {"resolve": audit_resolve_workflow}


REMEDIATION_OPS = {
    "locate": rem_locate_code,
    "snapshot": rem_snapshot,
    "apply": rem_apply_code,
    "rerun": rem_rerun,
    "notify": rem_notify,
    "report": rem_report,
}
