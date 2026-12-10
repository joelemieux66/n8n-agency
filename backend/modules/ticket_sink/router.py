"""Ticket sink API routes."""

import logging
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from backend import audit
from backend.auth_gate import require_role
from backend.config import get_active_instance_id
from backend.modules.ticket_sink import service
from backend.workspaces import current_workspace, scope_filter

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/ticket-sink", tags=["ticket-sink"])


class TestFirePayload(BaseModel):
    workflow_id: str = "ticket-sink-test"
    workflow_name: str = "Ticket Sink Test"
    node_name: str = "Test Node"
    error_type: str = "TestError"
    error_message: str = "Synthetic error fired from the ticket-sink test endpoint."


@router.get("/status", dependencies=[Depends(require_role("viewer"))])
async def status(workspace: str = Depends(current_workspace)):
    cfg = service.sink_config()
    mappings = await service.list_mappings(limit=1000, scope=scope_filter(workspace))
    return {
        "enabled": cfg["enabled"],
        "mcp_url_set": bool(cfg["mcp_url"]),
        "client_id_set": bool(cfg["client_id"]),
        "reply_interval_min": cfg["reply_interval_min"],
        "groups_tracked": len(mappings),
    }


@router.get("/mappings", dependencies=[Depends(require_role("viewer"))])
async def mappings(limit: int = 100, workspace: str = Depends(current_workspace)):
    return await service.list_mappings(limit=min(max(limit, 1), 1000), scope=scope_filter(workspace))


@router.post("/test-fire", dependencies=[Depends(require_role("operator"))])
async def test_fire(payload: TestFirePayload):
    """Run a synthetic error through the sink synchronously and report the action.

    Requires the sink enabled and configured; creates a real PSA ticket.
    """
    cfg = service.sink_config()
    if not cfg["enabled"]:
        raise HTTPException(status_code=409, detail="ticket sink is disabled (AGD_TICKET_SINK_ENABLED)")
    if not cfg["mcp_url"] or not cfg["client_id"]:
        raise HTTPException(status_code=409, detail="ITOPS_MCP_URL / AGD_TICKET_SINK_CLIENT_ID not configured")

    error = {
        "instance_id": get_active_instance_id() or "",
        "workflow_id": payload.workflow_id,
        "workflow_name": payload.workflow_name,
        "node_name": payload.node_name,
        "error_type": payload.error_type,
        "error_message": payload.error_message,
        "execution_id": "",
        "occurred_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
    }
    try:
        result = await service.handle_error(error)
    except Exception as e:
        audit.record("ticket_sink.test_fire", outcome="failed")
        raise HTTPException(status_code=502, detail=f"sink failed: {e}") from None
    result = result or {"action": "skipped"}
    audit.record("ticket_sink.test_fire", outcome=result.get("action"), ticket_id=result.get("ticket_id"))
    return result
