"""Messages API routes — generic notification webhook for n8n workflows."""

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from backend.modules.messages import collector
from backend.roles import require_role
from backend.webhook_guard import webhook_guard
from backend.workspaces import current_org

router = APIRouter(prefix="/api/messages", tags=["messages"])


class MessagePayload(BaseModel):
    title: str = ""
    body: str = ""
    level: str = "info"  # info | success | warning | error
    source: str = ""     # workflow name, system component, etc.


@router.post("/webhook", dependencies=[Depends(webhook_guard)])
async def receive_message(payload: MessagePayload, request: Request):
    """Receive a message from any source (n8n workflow, script, integration).

    Stored under the ingest token's org and broadcast over WebSocket so the
    dashboard surfaces it as a toast in real time.
    """
    data = payload.model_dump()
    data["org_id"] = getattr(request.state, "ingest_org", "") or "default"
    message_id = await collector.store_message(data)
    return {"success": True, "message_id": message_id}


@router.get("")
async def list_messages(limit: int = 50, offset: int = 0):
    return {"messages": await collector.get_messages(limit, offset, org_id=current_org() or "")}


@router.delete("/{message_id}", dependencies=[Depends(require_role("operator"))])
async def delete_message(message_id: int):
    deleted = await collector.delete_message(message_id, org_id=current_org() or "")
    return {"deleted": deleted}


@router.delete("", dependencies=[Depends(require_role("operator"))])
async def clear_messages(before_date: str = ""):
    return {"deleted": await collector.clear_messages(before_date, org_id=current_org() or "")}
