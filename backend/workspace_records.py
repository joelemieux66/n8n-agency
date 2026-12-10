"""Workspace records in Postgres (login spec phase 6, workspaces spec section 9).

The `workspaces` table is the record. `backend.config` keeps a process-wide
copy for the sync readers (`get_workspaces`, `instance_ids_in`, ...) that
every route and module calls; every write here refreshes that copy. One
process, one copy: a second process would need its own refresh.
"""

from __future__ import annotations

import json
from typing import Any, Optional

from backend import config
from backend.colors import clean_color, require_color
from backend.db import Database

COLS = "id, org_id, name, color, projects_json, seq, created_at, archived_at"


def _row(r: Any) -> dict:
    d = dict(r)
    # A stored colour that is not a plain CSS colour reads as empty.
    d["color"] = clean_color(d.get("color"))
    try:
        d["projects"] = json.loads(d.pop("projects_json") or "{}")
    except ValueError:
        d["projects"] = {}
    return d


async def refresh(db: Database) -> list[dict]:
    """Reload the process copy from the table."""
    rows = [_row(r) for r in await db.fetch(f"SELECT {COLS} FROM workspaces WHERE archived_at IS NULL")]
    config.set_workspace_cache(rows)
    return rows


async def _loaded(db: Database) -> None:
    if not config.workspace_cache_loaded():
        await refresh(db)


async def _taken(db: Database) -> set[str]:
    """Every id ever used, archived included: an id is never reissued."""
    return {r["id"] for r in await db.fetch("SELECT id FROM workspaces")}


async def get(db: Database, workspace_id: str) -> Optional[dict]:
    rows = await db.fetch(f"SELECT {COLS} FROM workspaces WHERE id = ? AND archived_at IS NULL", (workspace_id,))
    return _row(rows[0]) if rows else None


async def create(
    db: Database, *, org_id: str, name: str, color: str = "", workspace_id: Optional[str] = None
) -> dict:
    """A new workspace in `org_id`. The id is derived from the name (`Acme` -> `ws_acme`) unless given."""
    name = (name or "").strip()
    if not name:
        raise ValueError("A workspace needs a name")
    color = require_color(color)
    taken = await _taken(db)
    if workspace_id:
        if workspace_id in taken:
            raise ValueError(f"Workspace id '{workspace_id}' is taken")
    else:
        workspace_id = config.new_workspace_id(name, taken)
    await db.execute(
        "INSERT INTO workspaces (id, org_id, name, color) VALUES (?, ?, ?, ?)",
        (workspace_id, org_id, name, color or ""),
    )
    await db.commit()
    await refresh(db)
    return config.get_workspace(workspace_id)


async def update(db: Database, workspace_id: str, *, name: str, color: str = "") -> dict:
    """Rename or recolour (`default` included). A rename with no colour keeps the one it had."""
    name = (name or "").strip()
    if not name:
        raise ValueError("A workspace needs a name")
    color = require_color(color)
    await _loaded(db)
    if not config.workspace_exists(workspace_id):
        raise ValueError(f"Unknown workspace '{workspace_id}'")
    await db.execute(
        "UPDATE workspaces SET name = ?, color = COALESCE(NULLIF(?, ''), color) WHERE id = ?",
        (name, color or "", workspace_id),
    )
    await db.commit()
    await refresh(db)
    return config.get_workspace(workspace_id)


async def archive(db: Database, workspace_id: str) -> None:
    """Retire a workspace. Refuses `default`, an org's last workspace and one still holding instances."""
    if workspace_id == config.DEFAULT_WORKSPACE_ID:
        raise ValueError("The default workspace cannot be deleted")
    await _loaded(db)
    ws = config.get_workspace(workspace_id)
    if ws is None:
        raise ValueError(f"Unknown workspace '{workspace_id}'")
    held = config.instance_ids_in(workspace_id)
    if held:
        raise ValueError(f"Workspace '{workspace_id}' still holds {len(held)} instance(s)")
    if len(config.get_workspaces(ws["org_id"])) <= 1:
        raise ValueError("An organization keeps at least one workspace")
    await db.execute("UPDATE workspaces SET archived_at = agd_now() WHERE id = ?", (workspace_id,))
    await db.commit()
    await refresh(db)


async def set_project(db: Database, workspace_id: str, instance_id: str, project: dict) -> None:
    """Record {id, name} of the n8n team project for (workspace, instance)."""
    ws = await get(db, workspace_id)
    if ws is None:
        raise ValueError(f"Unknown workspace '{workspace_id}'")
    projects = dict(ws["projects"])
    projects[instance_id] = {"id": str(project["id"]), "name": project.get("name", "")}
    await db.execute("UPDATE workspaces SET projects_json = ? WHERE id = ?", (json.dumps(projects), workspace_id))
    await db.commit()
    await refresh(db)


async def remove_project(db: Database, workspace_id: str, instance_id: str) -> bool:
    ws = await get(db, workspace_id)
    if ws is None or instance_id not in ws["projects"]:
        return False
    projects = dict(ws["projects"])
    del projects[instance_id]
    await db.execute("UPDATE workspaces SET projects_json = ? WHERE id = ?", (json.dumps(projects), workspace_id))
    await db.commit()
    await refresh(db)
    return True


async def ensure_for_org(db: Database, org_id: str, *, slug: str = "") -> dict:
    """The org's first workspace, created when missing: `default` for org default, else `ws_<org slug>`."""
    rows = await db.fetch(
        "SELECT id FROM workspaces WHERE org_id = ? AND archived_at IS NULL ORDER BY seq LIMIT 1",
        (org_id,),
    )
    if rows:
        return await get(db, rows[0]["id"])
    if org_id == config.DEFAULT_ORG_ID:
        await db.execute(
            "INSERT INTO workspaces (id, org_id, name, color) VALUES (?, ?, 'Default', '#ff6d5a') "
            "ON CONFLICT (id) DO NOTHING",
            (config.DEFAULT_WORKSPACE_ID, org_id),
        )
        await db.commit()
        await refresh(db)
        return await get(db, config.DEFAULT_WORKSPACE_ID)
    wid = config.new_workspace_id(slug or org_id, await _taken(db))
    return await create(db, org_id=org_id, name="Default", workspace_id=wid)


async def import_from_config(db: Database) -> dict[str, int]:
    """Bootstrap step. Once: config.json workspace entries become rows under org default
    (the file is left in place, flagged `workspaces_imported`). Every boot: each live org
    has a workspace, and the process copy is loaded."""
    imported = 0
    cfg = config.load_config()
    if not cfg.get("workspaces_imported"):
        for entry in cfg.get("workspaces", []) or []:
            wid = entry.get("id")
            if not wid:
                continue
            await db.execute(
                "INSERT INTO workspaces (id, org_id, name, color, projects_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, COALESCE(NULLIF(?, ''), agd_now())) "
                "ON CONFLICT (id) DO UPDATE SET name = EXCLUDED.name, "
                "color = CASE WHEN EXCLUDED.color <> '' THEN EXCLUDED.color ELSE workspaces.color END, "
                "projects_json = EXCLUDED.projects_json",
                (wid, config.DEFAULT_ORG_ID, (entry.get("name") or wid).strip(), clean_color(entry.get("color")),
                 json.dumps(entry.get("projects") or {}), entry.get("created_at") or ""),
            )
            imported += 1
        cfg["workspaces_imported"] = True
        config.save_config(cfg)
    orgs_made = 0
    for r in await db.fetch(
        "SELECT id, slug FROM orgs WHERE deleted_at IS NULL "
        "AND id NOT IN (SELECT org_id FROM workspaces WHERE archived_at IS NULL)"
    ):
        await ensure_for_org(db, r["id"], slug=r["slug"])
        orgs_made += 1
    await db.commit()
    await refresh(db)
    return {"imported": imported, "orgs": orgs_made}
