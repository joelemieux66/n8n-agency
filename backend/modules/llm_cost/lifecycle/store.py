"""Postgres persistence for model lifecycle: refs, catalog, overrides, feed snapshots, status."""

from __future__ import annotations

import json
import time
from typing import Any, Optional

from backend.database import get_db
from backend.modules.llm_cost import store as cost_store

STATUS_DOC = "lifecycle:status"


def _loads(raw: Any, default: Any) -> Any:
    if raw in (None, ""):
        return default
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return default


# ── refs ───────────────────────────────────────────────────────────────────


def _ref_row(r) -> dict:
    return {
        "instance_id": r["instance_id"], "workflow_id": r["workflow_id"], "platform": r["platform"],
        "model_key": r["model_key"],
        "workflow_name": r["workflow_name"], "model_raw": r["model_raw"],
        "node_names": _loads(r["node_names_json"], []), "node_types": _loads(r["node_types_json"], []),
        "static_seen": bool(r["static_seen"]), "runtime_seen": bool(r["runtime_seen"]),
        "http_body": bool(r["http_body"]), "dynamic": bool(r["dynamic"]), "unresolved": bool(r["unresolved"]),
        "workflow_active": r["workflow_active"], "last_seen_at": r["last_seen_at"],
        "last_called_at": r["last_called_at"], "calls": int(r["calls_window"] or 0),
        "tokens_in": float(r["tokens_in_window"] or 0), "tokens_out": float(r["tokens_out_window"] or 0),
        "cost": float(r["cost_window"]) if r["cost_window"] is not None else None,
    }


async def load_refs() -> list[dict]:
    db = await get_db()
    rows = await db.fetch("SELECT * FROM llm_model_refs ORDER BY instance_id, workflow_name, platform, model_key")
    return [_ref_row(r) for r in rows]


async def write_refs(rows: list[dict]) -> None:
    """Replace every ref in one transaction."""
    db = await get_db()
    async with db.transaction() as tx:
        await tx.execute("DELETE FROM llm_model_refs")
        if rows:
            await tx.executemany(
                "INSERT INTO llm_model_refs (instance_id, workflow_id, platform, model_key, workflow_name, model_raw,"
                " node_names_json, node_types_json, static_seen, runtime_seen, http_body, dynamic, unresolved,"
                " workflow_active, last_seen_at, last_called_at, calls_window, tokens_in_window, tokens_out_window,"
                " cost_window) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,"
                " ?, ?)",
                [(r["instance_id"], r["workflow_id"], r.get("platform") or "", r["model_key"],
                  r.get("workflow_name") or "",
                  r.get("model_raw") or "", json.dumps(r.get("node_names") or []),
                  json.dumps(r.get("node_types") or []), bool(r.get("static_seen")), bool(r.get("runtime_seen")),
                  bool(r.get("http_body")), bool(r.get("dynamic")), bool(r.get("unresolved")),
                  r.get("workflow_active"), int(r.get("last_seen_at") or time.time()), r.get("last_called_at"),
                  int(r.get("calls") or 0), float(r.get("tokens_in") or 0), float(r.get("tokens_out") or 0),
                  r.get("cost")) for r in rows])


# ── catalog ────────────────────────────────────────────────────────────────


async def load_catalog() -> dict[str, dict]:
    db = await get_db()
    rows = await db.fetch("SELECT * FROM llm_model_lifecycle")
    return {r["catalog_id"]: {
        "catalog_id": r["catalog_id"], "platform": r["platform"], "model_key": r["model_key"],
        "model_id": r["model_id"], "status": r["status"],
        "deprecated_on": r["deprecated_on"], "retires_on": r["retires_on"],
        "replacements": _loads(r["replacements_json"], []), "source_url": r["source_url"],
        "sources": _loads(r["sources_json"], {}), "updated_at": r["updated_at"]} for r in rows}


async def write_catalog(rows: dict[str, dict]) -> None:
    now = int(time.time())
    db = await get_db()
    async with db.transaction() as tx:
        await tx.execute("DELETE FROM llm_model_lifecycle")
        if rows:
            await tx.executemany(
                "INSERT INTO llm_model_lifecycle (catalog_id, platform, model_key, model_id, status, deprecated_on,"
                " retires_on, replacements_json, source_url, sources_json, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?,"
                " ?, ?, ?, ?)",
                [(r["catalog_id"], r["platform"], r["model_key"], r.get("model_id") or "", r["status"],
                  r.get("deprecated_on"), r.get("retires_on"), json.dumps(r.get("replacements") or []),
                  r.get("source_url") or "", json.dumps(r.get("sources") or {}), now) for r in rows.values()])


# ── overrides ──────────────────────────────────────────────────────────────


def _override_row(r) -> dict:
    return {"model_key": r["model_key"], "status": r["status"], "deprecated_on": r["deprecated_on"],
            "retires_on": r["retires_on"], "replacements": _loads(r["replacements_json"], None),
            "ignore": bool(r["ignore"]), "alias_of": r["alias_of"], "note": r["note"],
            "updated_by": r["updated_by"], "updated_at": r["updated_at"]}


async def load_overrides() -> dict[str, dict]:
    db = await get_db()
    rows = await db.fetch("SELECT * FROM llm_lifecycle_overrides")
    return {r["model_key"]: _override_row(r) for r in rows}


async def upsert_override(key: str, values: dict, user: str = "") -> dict:
    db = await get_db()
    reps = values.get("replacements")
    await db.execute(
        "INSERT INTO llm_lifecycle_overrides (model_key, status, deprecated_on, retires_on, replacements_json, ignore,"
        " alias_of, note, updated_by, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT (model_key) DO UPDATE SET status = EXCLUDED.status, deprecated_on = EXCLUDED.deprecated_on,"
        " retires_on = EXCLUDED.retires_on, replacements_json = EXCLUDED.replacements_json,"
        " ignore = EXCLUDED.ignore, alias_of = EXCLUDED.alias_of, note = EXCLUDED.note,"
        " updated_by = EXCLUDED.updated_by, updated_at = EXCLUDED.updated_at",
        (key, values.get("status"), values.get("deprecated_on"), values.get("retires_on"),
         json.dumps(reps) if reps is not None else None, bool(values.get("ignore")), values.get("alias_of"),
         (values.get("note") or "")[:500], user[:120], int(time.time())))
    return (await load_overrides())[key]


async def delete_override(key: str) -> bool:
    db = await get_db()
    rows = await db.fetch("DELETE FROM llm_lifecycle_overrides WHERE model_key = ? RETURNING model_key", (key,))
    return bool(rows)


# ── feed snapshots + status ────────────────────────────────────────────────


async def get_feed(name: str) -> Optional[dict]:
    return await cost_store._get_doc(f"lifecycle:feed:{name}")


async def set_feed(name: str, payload: Any, at: int) -> None:
    await cost_store._set_doc(f"lifecycle:feed:{name}", {"at": at, "payload": payload})


async def get_status() -> dict:
    return await cost_store._get_doc(STATUS_DOC) or {}


async def set_status(status: dict) -> None:
    await cost_store._set_doc(STATUS_DOC, status)
