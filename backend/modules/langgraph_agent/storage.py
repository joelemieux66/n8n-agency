"""Persistence for LangGraph triage runs.

One row per run. `events` holds the full broadcast event log as JSON so a past
run replays the exact tool-call timeline the live WebSocket stream showed (and
doubles as demo insurance: a known-good run survives a refresh).
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from backend.database import get_db

# Columns returned in list views (omit the big text blobs).
_LIST_COLS = (
    "id, agent_id, workspace_id, target, prompt, model, status, trace_url, "
    "total_tokens, total_cost, error, created_at, updated_at"
)


def new_id() -> str:
    # Full UUID4: doubles as the LangSmith run id (config["run_id"]), which must
    # be a parseable UUID, not a short hex slug.
    return str(uuid.uuid4())


async def create_run(agent_id: str, target: str, prompt: str, model: str,
                     workspace_id: str = "all") -> dict[str, Any]:
    db = await get_db()
    run_id = new_id()
    await db.execute(
        "INSERT INTO langgraph_runs (id, agent_id, target, prompt, model, status, workspace_id) "
        "VALUES (?, ?, ?, ?, ?, 'running', ?)",
        (run_id, agent_id, target, prompt, model, workspace_id),
    )
    await db.commit()
    return await get_run(run_id)


async def update_run(run_id: str, **fields: Any) -> dict[str, Any] | None:
    if not fields:
        return await get_run(run_id)
    sets = []
    vals: list[Any] = []
    for k, v in fields.items():
        if isinstance(v, (dict, list)):
            v = json.dumps(v, ensure_ascii=False)
        sets.append(f"{k} = ?")
        vals.append(v)
    sets.append("updated_at = agd_now()")
    vals.append(run_id)
    db = await get_db()
    await db.execute(f"UPDATE langgraph_runs SET {', '.join(sets)} WHERE id = ?", vals)
    await db.commit()
    return await get_run(run_id)


async def get_run(run_id: str) -> dict[str, Any] | None:
    db = await get_db()
    cur = await db.execute("SELECT * FROM langgraph_runs WHERE id = ?", (run_id,))
    row = await cur.fetchone()
    await cur.close()
    return _row_to_dict(row) if row else None


async def list_runs(limit: int = 100, agent_id: str = "", workspace_id: str = "") -> list[dict[str, Any]]:
    """Recent runs. `workspace_id` scopes to the runs started under that scope;
    runs started fleet-wide stay visible only under `all`."""
    db = await get_db()
    capped = min(max(limit, 1), 500)
    clauses, params = [], []
    if agent_id:
        clauses.append("agent_id = ?")
        params.append(agent_id)
    if workspace_id:
        clauses.append("workspace_id = ?")
        params.append(workspace_id)
    where = f"WHERE {' AND '.join(clauses)} " if clauses else ""
    cur = await db.execute(
        f"SELECT {_LIST_COLS} FROM langgraph_runs {where}ORDER BY created_at DESC LIMIT ?",
        (*params, capped),
    )
    rows = await cur.fetchall()
    await cur.close()
    return [dict(r) for r in rows]


async def delete_run(run_id: str) -> bool:
    db = await get_db()
    cur = await db.execute("DELETE FROM langgraph_runs WHERE id = ?", (run_id,))
    await db.commit()
    return cur.rowcount > 0


def _row_to_dict(row) -> dict[str, Any]:
    d = dict(row)
    raw = d.get("events")
    try:
        d["events"] = json.loads(raw) if raw else []
    except (json.JSONDecodeError, TypeError):
        d["events"] = []
    rep = d.get("report")
    try:
        parsed = json.loads(rep) if rep else None
        d["report"] = parsed if isinstance(parsed, dict) and parsed else None
    except (json.JSONDecodeError, TypeError):
        d["report"] = None
    detail = d.get("usage_detail")
    try:
        d["usage_detail"] = json.loads(detail) if detail else {}
    except (json.JSONDecodeError, TypeError):
        d["usage_detail"] = {}
    return d
