"""n8n event ingest and the per-instance event source (push vs poll).

Push: a licensed instance streams events to POST /api/n8n/events/ingest/{id}
with a per-instance bearer that AGD minted when it registered the destination.
Poll: nothing changes; the errors module keeps discovering failures on demand.
"""

import logging
import secrets
import uuid
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from backend import audit, features, n8n_capabilities
from backend.auth_gate import require_role, require_trusted_request
from backend.config import (
    decrypt_value,
    get_active_instance_id,
    get_instance_by_id,
    org_of_instance_id,
    promote_to_secret,
    update_instance,
)
from backend.modules.errors import collector
from backend.modules.n8n_events import n8n_api, store
from backend.websocket import manager
from backend.workspaces import current_workspace, in_scope, scope_filter

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/n8n/events", tags=["n8n-events"])

GROUPS = ("n8n.workflow", "n8n.audit", "n8n.node", "n8n.ai", "n8n.queue", "n8n.worker", "n8n.runner")
DEFAULT_GROUPS = ["n8n.workflow", "n8n.audit"]
FAILURE_EVENTS = {"n8n.workflow.failed": "WorkflowFailed", "n8n.workflow.crashed": "WorkflowCrashed"}
_READ = [Depends(require_trusted_request), Depends(require_role("viewer"))]
_WRITE = [Depends(require_trusted_request), Depends(require_role("operator"))]


class SourceRequest(BaseModel):
    event_source: str
    callback_url: Optional[str] = None
    groups: Optional[list[str]] = None


def _inst_in_scope(instance_id: str, workspace: str) -> dict:
    inst = get_instance_by_id(instance_id)
    if not inst or not in_scope(instance_id, workspace):
        raise HTTPException(status_code=404, detail=f"Instance '{instance_id}' not found in workspace '{workspace}'")
    return inst


def _scope(instance_id: str, workspace: str) -> Optional[list[str]]:
    """None = fleet-wide, [] = nothing, else explicit ids (same rules as errors)."""
    ids = scope_filter(workspace)
    if instance_id in ("all", ""):
        return ids
    if instance_id == "active":
        active = get_active_instance_id() or ""
        return [active] if ids is None or active in ids else ids
    if ids is not None and instance_id not in ids:
        raise HTTPException(status_code=404, detail=f"Instance '{instance_id}' is not in workspace '{workspace}'")
    return [instance_id]


def _normalize(event: dict) -> dict:
    p = event.get("payload") if isinstance(event.get("payload"), dict) else {}
    return {
        "event_id": str(event.get("id") or uuid.uuid4()),
        "event_name": str(event.get("eventName")),
        "ts": str(event.get("ts") or ""),
        "workflow_id": str(p.get("workflowId") or ""),
        "execution_id": str(p.get("executionId") or ""),
        "actor": str(p.get("_email") or p.get("userEmail") or p.get("userId") or ""),
        "payload": audit.scrub(p),
    }


async def _incident_hook(fn: str, *args) -> None:
    """Failure incidents for opted-in workflows; a hook failure never bounces the delivery."""
    try:
        from backend.modules.alerts import incidents
    except Exception:
        return
    try:
        await getattr(incidents, fn)(*args)
    except Exception:
        logger.exception("alert incident hook %s failed", fn)


async def _fan_out(inst: dict, row: dict) -> None:
    name, p = row["event_name"], row["payload"]
    instance_id = inst["id"]
    if name in FAILURE_EVENTS:
        exec_id = row["execution_id"]
        if not (exec_id and await collector.execution_id_exists(exec_id, instance_id)):
            await collector.store_error(
                {
                    "instance_id": instance_id,
                    "workflow_id": row["workflow_id"] or "unknown",
                    "workflow_name": p.get("workflowName") or "Unknown Workflow",
                    "execution_id": exec_id,
                    "node_name": p.get("lastNodeExecuted") or "",
                    "error_message": p.get("errorMessage") or name,
                    "error_type": FAILURE_EVENTS[name],
                }
            )
        await _incident_hook("on_failure", instance_id, row["workflow_id"] or "", p.get("workflowName") or "",
                             exec_id, p.get("lastNodeExecuted") or "", p.get("errorMessage") or name,
                             FAILURE_EVENTS[name])
    elif name == "n8n.workflow.success":
        await _incident_hook("on_success", instance_id, row["workflow_id"] or "")
    elif name.startswith("n8n.audit."):
        audit.record(name, instance_id=instance_id, n8n_actor=row["actor"], workflow_id=row["workflow_id"])
    await manager.broadcast(
        "n8n_event",
        {
            "instance_id": instance_id,
            "org_id": org_of_instance_id(instance_id),
            "event_name": name,
            "ts": row["ts"],
            "workflow_id": row["workflow_id"],
            "workflow_name": p.get("workflowName") or "",
            "execution_id": row["execution_id"],
            "actor": row["actor"],
        },
    )


@router.post("/ingest/{instance_id}", status_code=202)
async def ingest(instance_id: str, request: Request):
    """n8n webhook destination target. Auth = per-instance bearer, not the AGD session."""
    inst = get_instance_by_id(instance_id)
    if not inst or inst.get("event_source") != "push":
        raise HTTPException(status_code=404, detail="Push events are not enabled for this instance")
    expected = decrypt_value(inst.get("events_token") or "")
    auth = request.headers.get("authorization", "")
    presented = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    if not expected or not presented or not secrets.compare_digest(presented, expected):
        raise HTTPException(status_code=401, detail="Bad ingest token")
    try:
        body = await request.json()
    except Exception:
        return {"accepted": 0, "duplicate": 0, "rejected": 1}
    events = body if isinstance(body, list) else [body]
    rows = [_normalize(e) for e in events if isinstance(e, dict) and e.get("eventName")]
    inserted = await store.insert_events(instance_id, rows)
    for row in inserted:
        try:
            await _fan_out(inst, row)
        except Exception:  # never let a consumer failure bounce the delivery
            logger.exception("n8n event fan-out failed for %s", row["event_name"])
    return {"accepted": len(inserted), "duplicate": len(rows) - len(inserted), "rejected": len(events) - len(rows)}


@router.get("", dependencies=_READ)
async def list_events(
    instance_id: str = "all",
    prefix: str = "",
    hours: int = 24,
    limit: int = 200,
    workflow_id: str = "",
    workspace: str = Depends(current_workspace),
):
    ids = _scope(instance_id, workspace)
    rows = await store.list_events(ids, prefix=prefix, hours=hours, limit=limit, workflow_id=workflow_id)
    return {"events": rows, "workspace": workspace}


@router.get("/summary", dependencies=_READ)
async def summary(workspace: str = Depends(current_workspace)):
    ids = scope_filter(workspace)
    stats = await store.summary(ids)
    return {"instances": stats, "workspace": workspace}


def _push_availability(inst: dict) -> Optional[dict]:
    """Read push availability from the capability record; None means never probed."""
    known = n8n_capabilities.feature_available(inst, "log_streaming")
    if known is None:
        return None
    if known:
        return {"available": True, "reason": ""}
    return {"available": False, "reason": n8n_capabilities.unavailable_reason(inst, "log_streaming")}


@router.get("/instances/{instance_id}/source", dependencies=_READ)
async def get_source(instance_id: str, request: Request, workspace: str = Depends(current_workspace)):
    inst = _inst_in_scope(instance_id, workspace)
    probe = _push_availability(inst)
    if probe is None:
        probe = await n8n_api.probe(inst)
    stats = (await store.summary([instance_id])).get(
        instance_id, {"count_24h": 0, "failed_24h": 0, "last_event_at": None}
    )
    return {
        "instance_id": instance_id,
        "event_source": inst.get("event_source") or "poll",
        "push_available": probe["available"],
        "push_reason": probe.get("reason", ""),
        "destination_id": inst.get("events_destination_id") or "",
        "callback_url": inst.get("events_callback_url") or "",
        "groups": inst.get("events_groups") or DEFAULT_GROUPS,
        "available_groups": list(GROUPS),
        "default_callback_url": str(request.base_url).rstrip("/"),
        **stats,
    }


@router.put("/instances/{instance_id}/source", dependencies=_WRITE)
async def set_source(instance_id: str, body: SourceRequest, workspace: str = Depends(current_workspace)):
    inst = _inst_in_scope(instance_id, workspace)
    if body.event_source not in ("poll", "push"):
        raise HTTPException(status_code=400, detail="event_source must be 'poll' or 'push'")
    previous = inst.get("events_destination_id") or ""

    if body.event_source == "poll":
        removed = await n8n_api.delete_destination(inst, previous) if previous else False
        update_instance(instance_id, {"event_source": "poll", "events_destination_id": ""})
        audit.record("n8n.events.source", instance_id=instance_id, event_source="poll", destination_removed=removed)
        return {"event_source": "poll", "destination_removed": removed}

    features.require("log_streaming")
    callback = (body.callback_url or "").strip().rstrip("/")
    if not callback.startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="callback_url must be the http(s) URL n8n can reach AGD at")
    groups = [g for g in (body.groups or DEFAULT_GROUPS) if g in GROUPS] or DEFAULT_GROUPS
    probe = await n8n_api.probe(inst)
    if not probe["available"]:
        raise HTTPException(status_code=409, detail=probe.get("reason") or "Log streaming unavailable")
    if previous:
        await n8n_api.delete_destination(inst, previous)
    token = secrets.token_urlsafe(32)
    ref = promote_to_secret(token, "N8N_EVENTS", context=inst.get("name", instance_id))
    ingest_url = f"{callback}/api/n8n/events/ingest/{instance_id}"
    try:
        dest = await n8n_api.create_destination(
            inst, ingest_url, token, groups, label=f"n8n Agency ({inst.get('name', instance_id)})"
        )
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"n8n refused the destination: {e}")
    update_instance(
        instance_id,
        {
            "event_source": "push",
            "events_token": ref,
            "events_destination_id": str(dest.get("id") or ""),
            "events_callback_url": callback,
            "events_groups": groups,
        },
    )
    audit.record(
        "n8n.events.source", instance_id=instance_id, event_source="push", destination_id=dest.get("id"), groups=groups
    )
    return {"event_source": "push", "destination_id": dest.get("id"), "groups": groups, "ingest_url": ingest_url}


def event_source_of(inst: dict) -> dict[str, Any]:
    """Fields the instance list exposes."""
    return {"event_source": inst.get("event_source") or "poll"}
