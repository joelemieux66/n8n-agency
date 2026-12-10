"""Public API v1 router — versioned, auth-gated endpoints.

Included into a FastAPI sub-app mounted at /api/v1/ in main.py.
Docs auto-generated at /api/v1/docs by FastAPI.

Scope rules:
  read    — GET endpoints (instances, workflows, executions, errors, status)
  trigger — POST /n8n/workflows/{id}/trigger (trigger keys also satisfy read)

Webhook endpoints (/errors/webhook, /messages/webhook) accept any valid key
so n8n global error handlers can call them with a read-scoped key.
"""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from backend.auth_gate import require_agents_enabled
from backend.config import get_active_instance

from .auth import (
    installation_key,
    key_target,
    require_install_admin_key,
    require_installation_key,
    require_scope,
    verify_api_key,
)

# No prefix — the sub-app is mounted at /api/v1 which provides it.
router = APIRouter(tags=["public-api-v1"], dependencies=[Depends(key_target)])


# ── Read endpoints ────────────────────────────────────────────────────────────


@router.get("/status")
async def v1_status(_key: dict = Depends(require_scope("read"))):
    """System status and version."""
    from backend.config import load_config
    config = load_config()
    active = get_active_instance()
    return {
        "configured": bool(_key["instances"]),
        "version": "0.1.0",
        "active_instance": {
            "id": active["id"],
            "name": active["name"],
        } if active else None,
        "health_endpoints": config.get("health_endpoints", []) if installation_key(_key) else [],
    }


@router.get("/n8n/instances")
async def v1_list_instances(_key: dict = Depends(require_scope("read"))):
    """List configured n8n instances (no API keys exposed)."""
    from backend.config import get_active_instance_id
    instances = _key["instances"]
    active_id = get_active_instance_id()
    return {
        "instances": [
            {
                "id": i["id"],
                "name": i["name"],
                "active": i["id"] == active_id,
            }
            for i in instances
        ]
    }


@router.get("/n8n/workflows")
async def v1_list_workflows(
    active_only: bool = False,
    name_contains: str = "",
    limit: int = 50,
    cursor: str = "",
    _key: dict = Depends(require_scope("read")),
):
    """List workflows from the active n8n instance."""
    from backend.modules.n8n_proxy import client

    if not get_active_instance():
        raise HTTPException(status_code=404, detail="Instance not found")
    return await client.list_workflows(active_only, name_contains, limit, cursor)


@router.get("/n8n/workflows/{workflow_id}")
async def v1_get_workflow(
    workflow_id: str,
    _key: dict = Depends(require_scope("read")),
):
    """Get a single workflow by ID."""
    from backend.modules.n8n_proxy import client

    if not get_active_instance():
        raise HTTPException(status_code=404, detail="Instance not found")
    result = await client.get_workflow(workflow_id)
    if not result:
        raise HTTPException(status_code=404, detail="Workflow not found")
    return result


@router.get("/n8n/executions")
async def v1_list_executions(
    workflow_id: str = "",
    status: str = "",
    limit: int = 20,
    cursor: str = "",
    _key: dict = Depends(require_scope("read")),
):
    """List recent workflow executions."""
    from backend.modules.n8n_proxy import client

    if not get_active_instance():
        raise HTTPException(status_code=404, detail="Instance not found")
    return await client.list_executions(workflow_id, status, limit, cursor)


@router.get("/n8n/executions/{execution_id}")
async def v1_get_execution(
    execution_id: str,
    _key: dict = Depends(require_scope("read")),
):
    """Get a single execution by ID."""
    from backend.modules.n8n_proxy import client

    if not get_active_instance():
        raise HTTPException(status_code=404, detail="Instance not found")
    result = await client.get_execution(execution_id)
    if not result:
        raise HTTPException(status_code=404, detail="Execution not found")
    return result


@router.get("/errors")
async def v1_list_errors(
    limit: int = 50,
    offset: int = 0,
    workflow_id: str = "",
    range: str = "",
    _key: dict = Depends(require_scope("read")),
):
    """List recent workflow errors (paginated)."""
    from backend.config import get_active_instance_id
    from backend.modules.errors import collector

    scope = get_active_instance_id() or []
    errors = await collector.get_errors(limit, offset, workflow_id, range, scope)
    count_24h = await collector.get_error_count_24h(scope)
    return {"errors": errors, "count_24h": count_24h}


# ── Trigger endpoint ──────────────────────────────────────────────────────────


class _TriggerRequest(BaseModel):
    payload: Optional[dict] = None


@router.post("/n8n/workflows/{workflow_id}/trigger")
async def v1_trigger_workflow(
    workflow_id: str,
    req: _TriggerRequest = _TriggerRequest(),
    _key: dict = Depends(require_scope("trigger")),
):
    """Trigger a workflow by ID. Requires trigger-scoped API key."""
    from backend.modules.n8n_proxy import client

    if not get_active_instance():
        raise HTTPException(status_code=404, detail="Instance not found")
    return await client.trigger_workflow(workflow_id, req.payload)


# ── Webhook endpoints (accept any valid key) ──────────────────────────────────


class _ErrorPayload(BaseModel):
    workflow_id: str = "unknown"
    workflow_name: str = "Unknown Workflow"
    execution_id: str = ""
    node_name: str = ""
    error_message: str = "Unknown error"
    error_type: str = "Error"


@router.post("/errors/webhook")
async def v1_receive_error(
    payload: _ErrorPayload,
    _key: dict = Depends(verify_api_key),
):
    """Receive an error from an n8n global error handler workflow."""
    from backend.config import get_active_instance_id
    from backend.modules.errors import collector

    data = payload.model_dump()
    org = _key.get("org_id") or "default"
    active = get_active_instance_id() or ""
    if not active and _key.get("workspace_id"):
        raise HTTPException(status_code=404, detail="Instance not found")
    data["instance_id"] = active
    data["org_id"] = org
    error_id = await collector.store_error(data)
    return {"success": True, "error_id": error_id}


class _MessagePayload(BaseModel):
    title: str = ""
    body: str = ""
    level: str = "info"
    source: str = ""


@router.post("/messages/webhook")
async def v1_receive_message(
    payload: _MessagePayload,
    _key: dict = Depends(verify_api_key),
):
    """Receive a message from any external source."""
    from backend.modules.messages import collector

    data = payload.model_dump()
    if _key.get("workspace_id"):
        raise HTTPException(status_code=403, detail="Organization-wide key required")
    data["org_id"] = _key["org_id"]
    message_id = await collector.store_message(data)
    return {"success": True, "message_id": message_id}


# ── HA summary (S2.3) ─────────────────────────────────────────────────────────


@router.get("/ha/summary")
async def v1_ha_summary(_key: dict = Depends(require_scope("read"))):
    """Aggregated status for the Home Assistant coordinator.

    One call returns every sensor the HA DataUpdateCoordinator needs per poll.
    The aggregation lives in summary.build_ha_summary(), shared with the
    LangGraph triage agent's fleet_health tool (in-process, no self-HTTP).
    """
    from .summary import build_ha_summary

    return await build_ha_summary(include_installation_counts=installation_key(_key))


# ── Agent fleet: run-start for external callers ──────────────────────────────


def _fleet():
    """Import the fleet lazily; 503 when it is unavailable on this install."""
    try:
        from backend.modules.langgraph_agent import registry, runner, storage
        return registry, runner, storage
    except ImportError:
        raise HTTPException(status_code=503, detail="Agent fleet is not available on this install.")


class _AgentRunPayload(BaseModel):
    error_id: Optional[int] = None
    prompt: str = ""


@router.get("/agents", dependencies=[Depends(require_installation_key)])
async def v1_list_agents(_key: dict = Depends(require_scope("read"))):
    """Catalog of registered fleet agents."""
    registry, _, _ = _fleet()
    return {"agents": [a.card() for a in registry.all_agents()], "default": registry.DEFAULT_AGENT_ID}


@router.post("/agents/{agent_id}/runs", dependencies=[Depends(require_agents_enabled)])
async def v1_start_agent_run(agent_id: str, payload: _AgentRunPayload,
                             _key: dict = Depends(require_install_admin_key)):
    """Start a fleet agent run. 409 while another run is live; a HITL agent parks for approval in the UI."""
    from backend import audit

    _, runner, _ = _fleet()
    try:
        run = await runner.start(agent_id, payload.error_id, payload.prompt)
    except runner.RunStartError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from None
    audit.record("agent.run_started", source="public_api", agent_id=agent_id, run_id=run["id"])
    return {"run_id": run["id"], "run": run}


@router.get("/agents/runs/{run_id}")
async def v1_get_agent_run(run_id: str, _key: dict = Depends(require_install_admin_key)):
    """Full run record: status, event log, result."""
    _, _, storage = _fleet()
    run = await storage.get_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found.")
    return run

