"""Notifications module HTTP API."""

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from backend.database import get_db
from backend.modules.notifications import dispatch
from backend.roles import require_install_role

router = APIRouter(prefix="/api/notifications", tags=["notifications"])

# The routes table is one per install, so its writes need an installation operator.
_WRITE = [Depends(require_install_role("operator"))]


class SendPayload(BaseModel):
    event_class: str
    text: str
    blocks: list[dict] | None = None
    embeds: list[dict] | None = None
    thread_ts: str | None = None


class RouteConfig(BaseModel):
    slack_channel: str | None = None
    discord_channel: str | None = None
    severity: str | None = None
    enabled: int | None = None
    coalesce_seconds: int | None = None


async def init_routes() -> None:
    """Initialize default notification routes. Called from the app lifespan."""
    await dispatch.ensure_default_routes()


@router.post("/send", dependencies=_WRITE)
async def send(payload: SendPayload) -> dict[str, Any]:
    return await dispatch.send(
        event_class=payload.event_class,
        text=payload.text,
        blocks=payload.blocks,
        embeds=payload.embeds,
        thread_ts=payload.thread_ts,
    )


@router.get("/config")
async def list_config() -> dict[str, Any]:
    db = await get_db()
    async with db.execute("SELECT * FROM notification_routes ORDER BY event_class") as cur:
        rows = await cur.fetchall()
    return {"routes": [dict(r) for r in rows]}


@router.patch("/config/{event_class}", dependencies=_WRITE)
async def update_route(event_class: str, cfg: RouteConfig) -> dict[str, Any]:
    db = await get_db()
    sets, vals = [], []
    for field in ("slack_channel", "discord_channel", "severity", "enabled", "coalesce_seconds"):
        val = getattr(cfg, field)
        if val is not None:
            sets.append(f"{field} = ?")
            vals.append(val)
    if not sets:
        return {"ok": False, "reason": "no-fields"}
    vals.append(event_class)
    sets.append("updated_at = agd_now()")
    await db.execute(f"UPDATE notification_routes SET {', '.join(sets)} WHERE event_class = ?", vals)
    await db.commit()
    return {"ok": True}


@router.post("/test/{event_class}", dependencies=_WRITE)
async def test_send(event_class: str) -> dict[str, Any]:
    return await dispatch.send(
        event_class=event_class,
        text=f":test_tube: Test notification for `{event_class}` from n8n Agency",
    )
