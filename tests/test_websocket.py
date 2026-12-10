"""Tests for backend.websocket — ConnectionManager."""

import json
from unittest.mock import AsyncMock

import pytest

from backend.websocket import ConnectionManager


class TestConnectionManager:
    """Test WebSocket connection management."""

    async def test_connect_increments_count(self):
        mgr = ConnectionManager()
        ws = AsyncMock()
        await mgr.connect(ws)
        assert mgr.count == 1
        ws.accept.assert_awaited_once()

    async def test_disconnect_decrements_count(self):
        mgr = ConnectionManager()
        ws = AsyncMock()
        await mgr.connect(ws)
        mgr.disconnect(ws)
        assert mgr.count == 0

    async def test_multiple_connections(self):
        mgr = ConnectionManager()
        ws1, ws2, ws3 = AsyncMock(), AsyncMock(), AsyncMock()
        await mgr.connect(ws1)
        await mgr.connect(ws2)
        await mgr.connect(ws3)
        assert mgr.count == 3

    async def test_broadcast_sends_to_all(self):
        mgr = ConnectionManager()
        ws1, ws2 = AsyncMock(), AsyncMock()
        await mgr.connect(ws1)
        await mgr.connect(ws2)

        await mgr.broadcast("error", {"id": 1, "msg": "test"})

        expected = json.dumps({"event": "error", "data": {"id": 1, "msg": "test"}})
        ws1.send_text.assert_awaited_once_with(expected)
        ws2.send_text.assert_awaited_once_with(expected)

    async def test_broadcast_removes_stale_connections(self):
        mgr = ConnectionManager()
        good_ws = AsyncMock()
        stale_ws = AsyncMock()
        stale_ws.send_text.side_effect = Exception("connection closed")

        await mgr.connect(good_ws)
        await mgr.connect(stale_ws)
        assert mgr.count == 2

        await mgr.broadcast("ping", {})
        # Stale connection should be removed
        assert mgr.count == 1

    async def test_broadcast_empty_no_error(self):
        mgr = ConnectionManager()
        # Broadcasting to zero connections should not raise
        await mgr.broadcast("event", {"data": True})
        assert mgr.count == 0

    async def test_count_property(self):
        mgr = ConnectionManager()
        assert mgr.count == 0
        ws = AsyncMock()
        await mgr.connect(ws)
        assert mgr.count == 1


@pytest.fixture
def clock(monkeypatch):
    """A clock the test moves by hand, in place of the manager's monotonic one."""
    from backend import websocket

    now = {"t": 1000.0}
    monkeypatch.setattr(websocket, "_clock", lambda: now["t"])
    return now


async def test_revoked_socket_receives_no_further_org_messages(monkeypatch, clock):
    """A revoked session gets nothing once the remembered session is older than the bound."""
    from backend.websocket import SESSION_CACHE_SECONDS

    assert 0 < SESSION_CACHE_SECONDS <= 5  # the bound docs/security.md states
    manager = ConnectionManager()
    ws = AsyncMock()
    await manager.connect(ws, org_id="one")
    live = {"org_id": "one", "membership": {"org_role": "owner"}}
    load = AsyncMock(side_effect=[live, None])
    monkeypatch.setattr(manager, "session_context", load)
    await manager.broadcast("message", {"org_id": "one", "body": "before"})
    assert ws.send_text.await_count == 1
    # Revoked now. Just past the bound the store is read again and the socket is closed.
    clock["t"] += SESSION_CACHE_SECONDS
    await manager.broadcast("message", {"org_id": "one", "body": "after"})
    assert ws.send_text.await_count == 1
    assert manager.count == 0
    ws.close.assert_awaited_once_with(code=4401)
    assert load.await_count == 2


async def test_session_is_read_once_per_socket_inside_the_bound(monkeypatch, clock):
    from backend.websocket import SESSION_CACHE_SECONDS

    manager = ConnectionManager()
    sockets = [AsyncMock(), AsyncMock()]
    for ws in sockets:
        await manager.connect(ws, org_id="one")
    load = AsyncMock(return_value={"org_id": "one", "membership": {"org_role": "owner"}})
    monkeypatch.setattr(manager, "session_context", load)
    for n in range(20):
        await manager.broadcast("message", {"org_id": "one", "body": n})
        clock["t"] += SESSION_CACHE_SECONDS / 40
    assert all(ws.send_text.await_count == 20 for ws in sockets)
    assert load.await_count == len(sockets)
    clock["t"] += SESSION_CACHE_SECONDS
    await manager.broadcast("message", {"org_id": "one", "body": "later"})
    assert load.await_count == 2 * len(sockets)


async def test_the_thirty_second_check_always_reads_the_store(monkeypatch, clock):
    """still_authorized is the revocation check: it never trusts the remembered session."""
    manager = ConnectionManager()
    ws = AsyncMock()
    await manager.connect(ws, org_id="one")
    live = {"org_id": "one", "membership": {"org_role": "owner"}}
    load = AsyncMock(side_effect=[live, None])
    monkeypatch.setattr(manager, "session_context", load)
    await manager.broadcast("message", {"org_id": "one", "body": "before"})
    assert await manager.still_authorized(ws) is False
    assert load.await_count == 2
    # What it read replaces the remembered session, so the next event is refused without waiting.
    await manager.broadcast("message", {"org_id": "one", "body": "after"})
    assert ws.send_text.await_count == 1 and manager.count == 0
    ws.close.assert_awaited_once_with(code=4401)


async def test_a_changed_grant_applies_inside_the_bound(monkeypatch, clock):
    from backend import websocket
    from backend.websocket import SESSION_CACHE_SECONDS

    monkeypatch.setattr(websocket.middleware.settings, "agd_auth_mode", "cloud")
    monkeypatch.setattr(websocket, "get_instance_by_id", lambda iid: {"workspace_id": "mine", "org_id": "one"})
    monkeypatch.setattr(websocket, "org_of_instance", lambda inst: inst["org_id"])
    monkeypatch.setattr(websocket, "workspace_of", lambda inst: inst["workspace_id"])
    manager = ConnectionManager()
    ws = AsyncMock()
    ws.scope = {"type": "websocket", "headers": []}
    await manager.connect(ws, org_id="one")
    granted = {"org_id": "one", "membership": {"org_role": "member", "workspace_roles": {"mine": "viewer"}}}
    removed = {"org_id": "one", "membership": {"org_role": "member", "workspace_roles": {"other": "viewer"}}}
    monkeypatch.setattr(manager, "session_context", AsyncMock(side_effect=[granted, removed]))
    await manager.broadcast("queues:sample", {"instance_id": "i"})
    assert ws.send_text.await_count == 1
    clock["t"] += SESSION_CACHE_SECONDS
    await manager.broadcast("queues:sample", {"instance_id": "i"})
    assert ws.send_text.await_count == 1 and manager.count == 1


async def test_a_closed_socket_leaves_no_remembered_session(monkeypatch, clock):
    manager = ConnectionManager()
    ws = AsyncMock()
    await manager.connect(ws, org_id="one")
    monkeypatch.setattr(manager, "session_context",
                        AsyncMock(return_value={"org_id": "one", "membership": {"org_role": "owner"}}))
    await manager.broadcast("message", {"org_id": "one"})
    assert ws in manager._sessions
    manager.disconnect(ws)
    assert manager._sessions == {}
    # A read that finishes after the socket went away is not remembered.
    await manager._load(ws)
    assert manager._sessions == {}


async def test_untagged_and_foreign_workspace_events_never_reach_a_member(monkeypatch):
    from backend import websocket

    monkeypatch.setattr(websocket.middleware.settings, "agd_auth_mode", "cloud")
    mgr = ConnectionManager()
    ws = AsyncMock()
    ws.scope = {"type": "websocket", "headers": []}
    await mgr.connect(ws, org_id="one")
    ctx = {"org_id": "one", "membership": {"org_role": "member", "workspace_roles": {"mine": "viewer"}}}
    monkeypatch.setattr(mgr, "session_context", AsyncMock(return_value=ctx))
    monkeypatch.setattr(websocket, "get_instance_by_id", lambda iid: {"workspace_id": iid, "org_id": "one"})
    monkeypatch.setattr(websocket, "org_of_instance", lambda inst: inst["org_id"])
    monkeypatch.setattr(websocket, "workspace_of", lambda inst: inst["workspace_id"])
    await mgr.broadcast("agent.started", {"prompt": "private"})
    await mgr.broadcast("error", {"org_id": "one", "instance_id": "other"})
    await mgr.broadcast("error", {"org_id": "two", "instance_id": "mine"})
    await mgr.broadcast("error", {"org_id": "one", "instance_id": "mine"})
    ws.send_text.assert_awaited_once()
    assert json.loads(ws.send_text.await_args.args[0])["data"] == {"org_id": "one", "instance_id": "mine"}


# ── Events without an org_id: the instance's org, else installation administrators ──

INSTANCE_EVENTS = {
    "queues:sample": {"instance_id": "i-one", "queue": {"waiting": 2}},
    "otel:trace": {"instance_id": "i-one", "trace_ids": ["t1"], "spans": 3},
    "otel:silent": {"instance_id": "i-one", "trace_id": "t1", "execution_id": "7", "nodes": []},
    "backfill_progress": {"instance_id": "i-one", "done": 1, "total": 4},
    "backfill_done": {"instance_id": "i-one", "summary": {}},
}
INSTALL_EVENTS = {
    "llm_cost:update": {"sourceId": "s1", "health": "ok", "observedAt": 1},
    "llm_cost:alerts": {"alerts": []},
    "llm_cost:lifecycle": {"at": 1},
}


async def _sockets(monkeypatch, mgr):
    """One socket per kind of signed-in user in a two-tenant install. Instance `i-one` is org one's."""
    from backend import websocket

    monkeypatch.setattr(websocket.middleware.settings, "agd_auth_mode", "cloud")
    monkeypatch.setattr(websocket.middleware.settings, "agd_admin_token", "")
    instances = {"i-one": {"workspace_id": "ws-one", "org_id": "one"}}
    monkeypatch.setattr(websocket, "get_instance_by_id", instances.get)
    monkeypatch.setattr(websocket, "org_of_instance", lambda inst: inst["org_id"])
    monkeypatch.setattr(websocket, "workspace_of", lambda inst: inst["workspace_id"])
    sessions = {
        "one_owner": ("one", {"org_role": "owner"}),
        "one_member": ("one", {"org_role": "member", "workspace_roles": {"ws-one": "viewer"}}),
        "one_elsewhere": ("one", {"org_role": "member", "workspace_roles": {"ws-other": "viewer"}}),
        "two_owner": ("two", {"org_role": "owner"}),
        "install_admin": ("default", {"org_role": "owner"}),
        "install_member": ("default", {"org_role": "member", "workspace_roles": {"*": "operator"}}),
    }
    contexts = {}
    out = {}
    for name, (org, membership) in sessions.items():
        ws = AsyncMock()
        ws.scope = {"type": "websocket", "headers": []}
        await mgr.connect(ws, org_id=org)
        contexts[id(ws)] = {"org_id": org, "membership": membership}
        out[name] = ws
    edge = AsyncMock()
    edge.scope = {"type": "websocket", "headers": []}
    await mgr.connect(edge)
    out["unrestricted"] = edge

    async def context(ws):
        return contexts[id(ws)]

    monkeypatch.setattr(mgr, "session_context", context)
    return out


def _received(sockets) -> set[str]:
    return {name for name, ws in sockets.items() if ws.send_text.await_count}


@pytest.mark.parametrize("event", sorted(INSTANCE_EVENTS))
async def test_instance_event_reaches_the_owning_org_only(monkeypatch, event):
    mgr = ConnectionManager()
    sockets = await _sockets(monkeypatch, mgr)
    await mgr.broadcast(event, INSTANCE_EVENTS[event])
    assert _received(sockets) == {"one_owner", "one_member", "unrestricted"}
    assert mgr.count == len(sockets)


@pytest.mark.parametrize("event", sorted(INSTALL_EVENTS))
async def test_installation_event_reaches_installation_administrators_only(monkeypatch, event):
    mgr = ConnectionManager()
    sockets = await _sockets(monkeypatch, mgr)
    await mgr.broadcast(event, INSTALL_EVENTS[event])
    assert _received(sockets) == {"install_admin", "unrestricted"}
    assert mgr.count == len(sockets)


async def test_event_for_an_unknown_instance_is_an_installation_event(monkeypatch):
    mgr = ConnectionManager()
    sockets = await _sockets(monkeypatch, mgr)
    await mgr.broadcast("otel:trace", {"instance_id": "unknown:abc", "trace_ids": ["t"], "spans": 1})
    assert _received(sockets) == {"install_admin", "unrestricted"}


def test_every_event_the_backend_emits_is_covered_or_tagged():
    """A new broadcast without an org or an instance in its payload must be a deliberate installation event."""
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    emitted = set()
    for path in [*root.joinpath("backend").rglob("*.py"), *root.joinpath("modules").rglob("*.py")]:
        emitted.update(re.findall(r"manager\.broadcast\(\s*[\"']([\w:.\-]+)[\"']", path.read_text(encoding="utf-8")))
    from backend.websocket import FLEET_EVENTS

    org_tagged = {"error", "message", "n8n_event"}
    module_install_events = {"youtube-research:job"}
    known = set(INSTANCE_EVENTS) | set(INSTALL_EVENTS) | set(FLEET_EVENTS) | org_tagged | module_install_events
    assert emitted - known == set()
