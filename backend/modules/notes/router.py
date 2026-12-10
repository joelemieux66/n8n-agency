"""FastAPI routes for the notes vault.

API contract frozen by docs/specs/second-brain-integration-2026-04-18.md §2.
Do not add new endpoints or change response shapes without updating the spec.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from backend.modules.notes import index as _index
from backend.modules.notes import storage
from backend.modules.telemetry import record as _record_event
from backend.roles import require_install_admin

logger = logging.getLogger(__name__)


# The notes API and assistant harness share one installation-wide vault.
router = APIRouter(prefix="/api/notes", tags=["notes"], dependencies=[Depends(require_install_admin)])


class WriteRequest(BaseModel):
    content: str


class AppendRequest(BaseModel):
    content: str


@router.get("/tree")
async def get_tree():
    storage.ensure_vault()
    return storage.list_tree()


@router.get("/search")
async def search_notes(q: str = "", tag: str = "", limit: int = 30):
    storage.ensure_vault()
    results = await _index.search(q, tag=tag or None, limit=min(max(limit, 1), 200))
    await _record_event("note_search", query_len=len(q), tag=tag or None, results=len(results))
    return {"results": results}


@router.get("/tags")
async def list_tags():
    storage.ensure_vault()
    return {"tags": await _index.list_tags()}


@router.post("/reindex")
async def reindex():
    """Drop and rebuild the full-text index from disk. Use after editing
    files directly (e.g. via Obsidian sync) to pick up external changes."""
    storage.ensure_vault()
    return await _index.rebuild_index(storage.VAULT_DIR)


# Catch-all must come AFTER specific sub-paths so /tree etc. don't match first.
@router.get("/{path:path}/backlinks")
async def get_backlinks(path: str):
    storage.ensure_vault()
    vp = _resolve_or_400(path)
    return {"backlinks": await _index.backlinks(vp.rel)}


@router.get("/{path:path}")
async def read_note(path: str):
    storage.ensure_vault()
    try:
        vp = _resolve_or_400(path)
        content = storage.read(path)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Note not found")
    await _record_event("note_read", path=vp.rel)
    return {"path": vp.rel, "content": content}


@router.put("/{path:path}")
async def write_note(path: str, req: WriteRequest):
    storage.ensure_vault()
    _resolve_or_400(path)
    result = await storage.write(path, req.content)
    await _record_event("note_write", path=result.get("path"), size=result.get("size", 0))
    return result


@router.post("/{path:path}/append")
async def append_note(path: str, req: AppendRequest):
    storage.ensure_vault()
    _resolve_or_400(path)
    result = await storage.append(path, req.content)
    await _record_event("note_write", path=result.get("path"), size=result.get("size", 0), op="append")
    return result


@router.delete("/{path:path}")
async def delete_note(path: str):
    storage.ensure_vault()
    try:
        _resolve_or_400(path)
        return await storage.archive(path)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Note not found")


def _resolve_or_400(path: str):
    try:
        return storage.resolve(path)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
