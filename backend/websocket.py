"""WebSocket connection manager for real-time updates."""

import json
import logging
import time
from typing import Any

from fastapi import WebSocket
from starlette.requests import HTTPConnection

from backend.auth import access, middleware
from backend.config import get_instance_by_id, org_of_instance, workspace_of
from backend.roles import is_install_admin

logger = logging.getLogger(__name__)

# Agent run events: installation administrators only, in every mode.
FLEET_EVENTS = frozenset({"langgraph:run", "agent.started", "agent.completed"})

# Seconds a socket's loaded session is reused for delivery. A revoked session, or a changed role
# or grant, stops receiving within this bound. The /ws loop reads fresh every 30 seconds.
SESSION_CACHE_SECONDS = 5.0


def _clock() -> float:
    return time.monotonic()


class ConnectionManager:
    def __init__(self):
        self._connections: list[WebSocket] = []
        self._orgs: dict[int, str | None] = {}  # id(ws) -> the session's org; None = unrestricted
        self._sessions: dict[WebSocket, tuple[float, dict | None]] = {}  # socket -> (loaded at, session)

    async def connect(self, ws: WebSocket, org_id: str | None = None) -> None:
        await ws.accept()
        self._connections.append(ws)
        self._orgs[id(ws)] = org_id
        logger.info("WebSocket connected (%d total)", len(self._connections))

    def disconnect(self, ws: WebSocket) -> None:
        if ws in self._connections:
            self._connections.remove(ws)
        self._orgs.pop(id(ws), None)
        self._sessions.pop(ws, None)
        logger.info("WebSocket disconnected (%d total)", len(self._connections))

    async def session_context(self, ws: WebSocket) -> dict | None:
        """Passive reads enforce expiry without keeping an idle session alive."""
        ctx = await middleware.load_session(ws, passive=True)
        if not ctx or not ctx.get("membership") or middleware.mfa_enrollment_required(ctx):
            return None
        return ctx

    async def still_authorized(self, ws: WebSocket) -> bool:
        org = self._orgs.get(id(ws))
        if org is None:
            return ws in self._connections
        ctx = await self._load(ws)
        return bool(ctx and ctx["org_id"] == org)

    async def _load(self, ws: WebSocket) -> dict | None:
        """Read the socket's session from the store and remember it."""
        ctx = await self.session_context(ws)
        if ws in self._connections:
            self._sessions[ws] = (_clock(), ctx)
        return ctx

    async def _delivery_context(self, ws: WebSocket) -> dict | None:
        """The socket's session for delivery: the remembered one while it is fresh, else a new read."""
        hit = self._sessions.get(ws)
        if hit and _clock() - hit[0] < SESSION_CACHE_SECONDS:
            return hit[1]
        return await self._load(ws)

    async def broadcast(self, event: str, data: Any) -> None:
        """Authorize delivery against the session, org and workspace grants, read at most SESSION_CACHE_SECONDS ago.

        An event belongs to the org in its `org_id`, else to the org of its `instance_id`.
        An event with neither is an installation event and goes to installation administrators.
        """
        message = json.dumps({"event": event, "data": data})
        payload = data if isinstance(data, dict) else {}
        iid = payload.get("instance_id")
        instance = get_instance_by_id(iid) if iid else None
        target = payload.get("org_id") or (org_of_instance(instance) if instance else None)
        install_event = event in FLEET_EVENTS or target is None
        for ws in tuple(self._connections):
            if ws not in self._connections:
                continue
            held = self._orgs[id(ws)]
            try:
                if held is not None:
                    if not install_event and target != held:
                        continue
                    ctx = await self._delivery_context(ws)
                    if not ctx or ctx["org_id"] != held:
                        self.disconnect(ws)
                        await ws.close(code=4401)
                        continue
                    if install_event:
                        if not is_install_admin(HTTPConnection({**ws.scope, "agd_session": ctx})):
                            continue
                    elif iid:
                        if not instance or org_of_instance(instance) != held:
                            continue
                        if not access.workspace_role(ctx, workspace_of(instance)):
                            continue
                    elif access.visible_workspaces(ctx, []) is not None:
                        # Org-wide data cannot be attributed to a member's limited workspaces.
                        continue
                elif event in FLEET_EVENTS and not is_install_admin(ws):
                    continue
                await ws.send_text(message)
            except Exception:
                self.disconnect(ws)
                try:
                    await ws.close(code=1011)
                except Exception:
                    pass

    @property
    def count(self) -> int:
        return len(self._connections)


manager = ConnectionManager()
