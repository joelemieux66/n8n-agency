"""Persistence for promotion runs and their per-workflow rollback snapshots."""

from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from typing import Any

from backend.database import get_db

_RUN_COLS = (
    "id, source_instance_id, target_instance_id, source_name, target_name, "
    "status, replace_mode, created_at, rolled_back_at"
)


def new_id() -> str:
    return uuid.uuid4().hex[:16]


async def create_run(source: dict, target: dict, replace: bool) -> str:
    db = await get_db()
    run_id = new_id()
    await db.execute(
        "INSERT INTO promotion_runs "
        "(id, source_instance_id, target_instance_id, source_name, target_name, replace_mode) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (run_id, source["id"], target["id"], source.get("name", ""), target.get("name", ""), replace),
    )
    await db.commit()
    return run_id


async def add_item(
    run_id: str,
    source_workflow_id: str,
    target_workflow_id: str,
    name: str,
    action: str,
    snapshot: dict,
    before_active: bool,
    after_active: bool,
) -> str:
    db = await get_db()
    item_id = new_id()
    await db.execute(
        "INSERT INTO promotion_run_items "
        "(id, run_id, source_workflow_id, target_workflow_id, name, action, snapshot, "
        "before_active, after_active) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            item_id, run_id, source_workflow_id, target_workflow_id, name, action,
            json.dumps(snapshot, ensure_ascii=False), before_active, after_active,
        ),
    )
    await db.commit()
    return item_id


async def get_run(run_id: str) -> dict[str, Any] | None:
    db = await get_db()
    cur = await db.execute(f"SELECT {_RUN_COLS} FROM promotion_runs WHERE id = ?", (run_id,))
    row = await cur.fetchone()
    await cur.close()
    if not row:
        return None
    run = dict(row)
    cur = await db.execute(
        "SELECT * FROM promotion_run_items WHERE run_id = ? ORDER BY seq NULLS FIRST, id", (run_id,)
    )
    rows = await cur.fetchall()
    await cur.close()
    run["items"] = [_item_to_dict(r) for r in rows]
    return run


async def list_runs(limit: int = 50, instance_ids: "Sequence[str] | None" = None) -> list[dict[str, Any]]:
    """Recent runs. `instance_ids` scopes to a workspace: a run is in scope when
    either end of the promotion is, so a shared build instance promoting into a
    client still shows up for that client."""
    db = await get_db()
    capped = min(max(limit, 1), 500)
    where, params = "", []
    if instance_ids is not None:
        if not instance_ids:
            return []
        where = "WHERE source_instance_id = ANY(?) OR target_instance_id = ANY(?) "
        params = [list(instance_ids), list(instance_ids)]
    cur = await db.execute(
        f"SELECT {_RUN_COLS}, "
        "(SELECT count(*) FROM promotion_run_items i WHERE i.run_id = r.id) AS item_count, "
        "(SELECT count(*) FROM promotion_run_items i "
        " WHERE i.run_id = r.id AND i.rolled_back_at IS NULL) AS pending_count "
        f"FROM promotion_runs r {where}ORDER BY created_at DESC LIMIT ?",
        (*params, capped),
    )
    rows = await cur.fetchall()
    await cur.close()
    return [dict(r) for r in rows]


async def mark_item_rolled_back(item_id: str, error: str = "") -> None:
    db = await get_db()
    if error:
        await db.execute(
            "UPDATE promotion_run_items SET rollback_error = ? WHERE id = ?", (error, item_id)
        )
    else:
        await db.execute(
            "UPDATE promotion_run_items SET rolled_back_at = agd_now(), rollback_error = '' WHERE id = ?",
            (item_id,),
        )
    await db.commit()


async def set_run_status(run_id: str, status: str) -> None:
    db = await get_db()
    if status == "rolled_back":
        await db.execute(
            "UPDATE promotion_runs SET status = ?, rolled_back_at = agd_now() WHERE id = ?",
            (status, run_id),
        )
    else:
        await db.execute("UPDATE promotion_runs SET status = ? WHERE id = ?", (status, run_id))
    await db.commit()


def _item_to_dict(row) -> dict[str, Any]:
    d = dict(row)
    raw = d.get("snapshot")
    try:
        d["snapshot"] = json.loads(raw) if raw else {}
    except (json.JSONDecodeError, TypeError):
        d["snapshot"] = {}
    return d
