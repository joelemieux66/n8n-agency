"""Second-brain unified search: local notes + configured Qdrant collections + ops data.

Ops data = rows from the `errors` and `messages` tables (dashboard.db). They
live inside the dashboard so searching them here lets the assistant / operator
find "that HubSpot auth failure from last Tuesday" without leaving the view.
"""

import asyncio
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from backend.database import get_db
from backend.modules.notes import index as notes_index
from backend.modules.notes import storage as notes_storage
from backend.modules.second_brain import qdrant
from backend.roles import require_install_admin

router = APIRouter(prefix="/api/second-brain", tags=["second-brain"], dependencies=[Depends(require_install_admin)])


class QuickNotePayload(BaseModel):
    content: str
    inbox: str = "user/inbox.md"


@router.get("/search")
async def search(q: str, limit: int = 10) -> dict[str, Any]:
    """Fan-out across the whole local context surface: notes FTS, Qdrant
    hybrid semantic, errors, messages, agent_runs. Each source runs
    concurrently and isolates its own failures — one dead backend never
    kills the response."""
    if not q.strip():
        return {
            "query": q,
            "notes": [],
            "memory": {"results": []},
            "errors": [],
            "messages": [],
            "agent_runs": [],
        }

    notes_results, mem_results, err_results, msg_results, runs_results = await asyncio.gather(
        _notes_search(q, limit),
        qdrant.search(q, limit=limit),
        _errors_search(q, limit),
        _messages_search(q, limit),
        _agent_runs_search(q, limit),
        return_exceptions=True,
    )
    if isinstance(notes_results, Exception):
        notes_results = [{"error": str(notes_results)}]
    if isinstance(mem_results, Exception):
        mem_results = {"error": str(mem_results), "results": []}
    if isinstance(err_results, Exception):
        err_results = [{"error": str(err_results)}]
    if isinstance(msg_results, Exception):
        msg_results = [{"error": str(msg_results)}]
    if isinstance(runs_results, Exception):
        runs_results = [{"error": str(runs_results)}]

    return {
        "query": q,
        "notes": notes_results,
        "memory": mem_results,
        "errors": err_results,
        "messages": msg_results,
        "agent_runs": runs_results,
    }


async def _notes_search(q: str, limit: int) -> list[dict]:
    try:
        return await notes_index.search(q, limit=limit) or []
    except Exception as e:
        return [{"error": str(e)}]


async def _errors_search(q: str, limit: int) -> list[dict]:
    needle = f"%{q.strip()}%"
    try:
        db = await get_db()
        cur = await db.execute(
            "SELECT id, workflow_id, workflow_name, execution_id, node_name, "
            "error_message, error_type, occurred_at "
            "FROM errors "
            "WHERE error_message LIKE ? OR workflow_name LIKE ? OR node_name LIKE ? "
            "ORDER BY occurred_at DESC LIMIT ?",
            (needle, needle, needle, limit),
        )
        return [dict(r) for r in await cur.fetchall()]
    except Exception as e:
        return [{"error": str(e)}]


async def _messages_search(q: str, limit: int) -> list[dict]:
    needle = f"%{q.strip()}%"
    try:
        db = await get_db()
        cur = await db.execute(
            "SELECT id, title, body, level, source, occurred_at "
            "FROM messages "
            "WHERE title LIKE ? OR body LIKE ? OR source LIKE ? "
            "ORDER BY occurred_at DESC LIMIT ?",
            (needle, needle, needle, limit),
        )
        return [dict(r) for r in await cur.fetchall()]
    except Exception as e:
        return [{"error": str(e)}]


async def _agent_runs_search(q: str, limit: int) -> list[dict]:
    """Search the agent_runs ledger — every Claude/SDK agent invocation gets
    a row with prompt, result, subagent_type, status. Lets the operator find
    "that triage run from yesterday" without leaving the view."""
    needle = f"%{q.strip()}%"
    try:
        db = await get_db()
        cur = await db.execute(
            "SELECT id, session_id, subagent_type, description, status, "
            "started_at, ended_at, duration_ms, "
            "substr(coalesce(prompt, ''), 1, 280) AS prompt_excerpt, "
            "substr(coalesce(result, ''), 1, 280) AS result_excerpt "
            "FROM agent_runs "
            "WHERE description LIKE ? OR prompt LIKE ? OR result LIKE ? "
            "OR subagent_type LIKE ? OR error LIKE ? "
            "ORDER BY started_at DESC LIMIT ?",
            (needle, needle, needle, needle, needle, limit),
        )
        return [dict(r) for r in await cur.fetchall()]
    except Exception as e:
        return [{"error": str(e)}]


@router.get("/recent")
async def recent(limit: int = 20) -> dict[str, Any]:
    try:
        tree = notes_storage.list_tree()
    except Exception as e:
        return {"error": str(e), "recent": []}
    files = _flatten_files(tree)
    files.sort(key=lambda f: f.get("mtime", 0), reverse=True)
    return {"recent": files[:limit]}


def _flatten_files(node, out=None):
    if out is None:
        out = []
    if isinstance(node, dict):
        if node.get("type") == "file":
            out.append(node)
        for child in node.get("children") or []:
            _flatten_files(child, out)
    elif isinstance(node, list):
        for child in node:
            _flatten_files(child, out)
    return out


@router.post("/quick-note")
async def quick_note(payload: QuickNotePayload) -> dict[str, Any]:
    from datetime import datetime
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    line = f"\n- {stamp} — {payload.content.strip()}\n"
    try:
        await notes_storage.append(payload.inbox, line)
        return {"ok": True, "inbox": payload.inbox, "stamp": stamp}
    except Exception as e:
        return {"ok": False, "error": str(e)}


@router.get("/stats")
async def stats() -> dict[str, Any]:
    try:
        tree = notes_storage.list_tree()
    except Exception:
        tree = []
    files = _flatten_files(tree)
    qdrant_url, collections, _ = qdrant._config()
    return {
        "notes_count": len(files),
        "qdrant_configured": qdrant.configured(),
        "qdrant_collection": collections,
        "qdrant_url": qdrant_url,
    }
