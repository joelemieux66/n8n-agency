"""Persistence for instance groups, templates, versions, links and rollouts (migration 027)."""

from __future__ import annotations

import json
import uuid
from typing import Any, Optional

import asyncpg

from backend.database import get_db


def new_id() -> str:
    return uuid.uuid4().hex[:16]


def _loads(raw: Any, default: Any) -> Any:
    if raw in (None, ""):
        return default
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return default


async def _all(sql: str, params: tuple = ()) -> list[dict]:
    db = await get_db()
    cur = await db.execute(sql, params)
    rows = await cur.fetchall()
    await cur.close()
    return [dict(r) for r in rows]


async def _one(sql: str, params: tuple = ()) -> Optional[dict]:
    db = await get_db()
    cur = await db.execute(sql, params)
    row = await cur.fetchone()
    await cur.close()
    return dict(row) if row else None


async def _exec(sql: str, params: tuple = ()) -> None:
    db = await get_db()
    await db.execute(sql, params)
    await db.commit()


# ── Groups ───────────────────────────────────────────────────────────────────


async def list_groups(org_id: Optional[str]) -> list[dict]:
    where, params = ("WHERE g.org_id = ?", (org_id,)) if org_id else ("", ())
    groups = await _all(f"SELECT g.* FROM instance_groups g {where} ORDER BY lower(g.name)", params)
    if not groups:
        return []
    members = await _all(
        "SELECT group_id, instance_id, project_id, project_name FROM instance_group_members "
        "WHERE group_id = ANY(?)",
        ([g["id"] for g in groups],),
    )
    by_group: dict[str, list[dict]] = {}
    for m in members:
        by_group.setdefault(m.pop("group_id"), []).append(m)
    for g in groups:
        _with_members(g, by_group.get(g["id"], []))
    return groups


def _with_members(g: dict, members: list[dict]) -> dict:
    """`members`: [{instance_id, project_id, project_name}] ('' project = the whole instance, that is
    its team projects; "personal" = the API key owner's personal project);
    `instance_ids`: the distinct instances among them."""
    g["members"] = sorted(({"instance_id": m["instance_id"], "project_id": m.get("project_id") or "",
                            "project_name": m.get("project_name") or ""} for m in members),
                          key=lambda m: (m["instance_id"], m["project_id"]))
    g["instance_ids"] = sorted({m["instance_id"] for m in g["members"]})
    return g


def member_rows(instance_ids: list[str], members: Optional[list[dict]] = None) -> list[dict]:
    """Group members from plain instance ids plus {instance_id, project_id, project_name} rows, deduplicated."""
    out: dict[tuple, dict] = {}
    for iid in instance_ids:
        out.setdefault((iid, ""), {"instance_id": iid, "project_id": "", "project_name": ""})
    for m in members or []:
        key = (m["instance_id"], m.get("project_id") or "")
        out[key] = {"instance_id": key[0], "project_id": key[1], "project_name": m.get("project_name") or ""}
    return [out[k] for k in sorted(out)]


async def get_group(group_id: str) -> Optional[dict]:
    g = await _one("SELECT * FROM instance_groups WHERE id = ?", (group_id,))
    if g:
        rows = await _all("SELECT instance_id, project_id, project_name FROM instance_group_members "
                          "WHERE group_id = ?", (group_id,))
        _with_members(g, rows)
    return g


async def save_group(org_id: str, name: str, description: str, color: str, instance_ids: list[str],
                     group_id: Optional[str] = None, members: Optional[list[dict]] = None) -> str:
    """`instance_ids` are whole-instance members; `members` may name projects (see member_rows)."""
    db = await get_db()
    async with db.transaction() as tx:
        if group_id:
            await tx.execute(
                "UPDATE instance_groups SET name = ?, description = ?, color = ? WHERE id = ?",
                (name, description, color, group_id),
            )
            await tx.execute("DELETE FROM instance_group_members WHERE group_id = ?", (group_id,))
        else:
            group_id = new_id()
            await tx.execute(
                "INSERT INTO instance_groups (id, org_id, name, description, color) VALUES (?, ?, ?, ?, ?)",
                (group_id, org_id, name, description, color),
            )
        for m in member_rows(instance_ids, members):
            await tx.execute(
                "INSERT INTO instance_group_members (group_id, instance_id, project_id, project_name) "
                "VALUES (?, ?, ?, ?) ON CONFLICT DO NOTHING",
                (group_id, m["instance_id"], m["project_id"], m["project_name"]),
            )
    return group_id


async def delete_group(group_id: str) -> None:
    await _exec("DELETE FROM instance_groups WHERE id = ?", (group_id,))


async def group_names_by_instance(org_id: Optional[str]) -> dict[str, list[str]]:
    """Group names per target: an instance id for whole-instance members, "<instance>:<project>"
    for project members, so a group holding one project never labels the instance's other copies."""
    where, params = ("WHERE g.org_id = ?", (org_id,)) if org_id else ("", ())
    rows = await _all(
        "SELECT DISTINCT m.instance_id, m.project_id, g.name FROM instance_group_members m "
        f"JOIN instance_groups g ON g.id = m.group_id {where} ORDER BY g.name", params,
    )
    out: dict[str, list[str]] = {}
    for r in sorted(rows, key=lambda r: r["name"].lower()):
        key = f"{r['instance_id']}:{r['project_id']}" if r["project_id"] else r["instance_id"]
        out.setdefault(key, []).append(r["name"])
    return out


# ── Templates and versions ───────────────────────────────────────────────────


def _tpl(row: Optional[dict]) -> Optional[dict]:
    if row is not None:
        row["parameters"] = _loads(row.get("parameters"), [])
        row["bundle"] = _loads(row.get("bundle"), {})
    return row


async def list_templates(org_id: Optional[str]) -> list[dict]:
    where, params = ("WHERE t.org_id = ?", (org_id,)) if org_id else ("", ())
    rows = await _all(
        "SELECT t.*, "
        "(SELECT count(*) FROM template_links l WHERE l.template_id = t.id) AS link_count, "
        "(SELECT count(*) FROM template_links l WHERE l.template_id = t.id AND l.status = 'in_sync') AS in_sync, "
        "(SELECT count(*) FROM template_links l WHERE l.template_id = t.id "
        " AND l.status IN ('modified', 'diverged')) AS modified, "
        "(SELECT count(*) FROM template_links l WHERE l.template_id = t.id "
        " AND l.status IN ('update_available', 'diverged')) AS behind, "
        "(SELECT count(*) FROM template_links l WHERE l.template_id = t.id AND l.status = 'missing') AS missing "
        f"FROM workflow_templates t {where} ORDER BY lower(t.name)",
        params,
    )
    return [_tpl(r) for r in rows]


async def get_template(template_id: str) -> Optional[dict]:
    return _tpl(await _one("SELECT * FROM workflow_templates WHERE id = ?", (template_id,)))


async def set_parameters(template_id: str, parameters: list[dict]) -> None:
    await _exec(
        "UPDATE workflow_templates SET parameters = ?, updated_at = agd_now() WHERE id = ?",
        (json.dumps(parameters, ensure_ascii=False), template_id),
    )


async def create_template(org_id: str, name: str, description: str, source_instance_id: str,
                          source_workflow_id: str) -> str:
    tid = new_id()
    await _exec(
        "INSERT INTO workflow_templates (id, org_id, name, description, source_instance_id, source_workflow_id) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (tid, org_id, name, description, source_instance_id, source_workflow_id),
    )
    return tid


async def set_source_project(template_id: str, project_id: str) -> None:
    """Record the n8n project the source workflow lives in (read from n8n on each publish)."""
    await _exec("UPDATE workflow_templates SET source_project_id = ? WHERE id = ? AND source_project_id <> ?",
                (project_id or "", template_id, project_id or ""))


async def set_bundle_options(template_id: str, options: dict) -> None:
    await _exec(
        "UPDATE workflow_templates SET bundle = ?, updated_at = agd_now() WHERE id = ?",
        (json.dumps(options), template_id),
    )


async def update_template(template_id: str, name: str, description: str) -> None:
    await _exec(
        "UPDATE workflow_templates SET name = ?, description = ?, updated_at = agd_now() WHERE id = ?",
        (name, description, template_id),
    )


async def delete_template(template_id: str) -> None:
    await _exec("DELETE FROM workflow_templates WHERE id = ?", (template_id,))


async def delete_template_if_idle(template_id: str) -> bool:
    """Delete a template unless a rollout or rollback of it is active (its rows would cascade away mid-run)."""
    row = await _one(
        "DELETE FROM workflow_templates t WHERE t.id = ? AND NOT EXISTS (SELECT 1 FROM template_rollouts r "
        "WHERE r.template_id = t.id AND r.status = ANY(?)) RETURNING t.id", (template_id, list(ACTIVE)))
    return row is not None


async def add_version(template_id: str, definition: dict, fingerprint: str, note: str,
                      members: Optional[list] = None, tables: Optional[list] = None) -> int:
    db = await get_db()
    async with db.transaction() as tx:
        cur = await tx.execute(
            "UPDATE workflow_templates SET latest_version = latest_version + 1, updated_at = agd_now() "
            "WHERE id = ? RETURNING latest_version", (template_id,),
        )
        row = await cur.fetchone()
        version = int(row["latest_version"])
        await tx.execute(
            "INSERT INTO workflow_template_versions (id, template_id, version, definition, fingerprint, note, "
            "members, tables) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (new_id(), template_id, version, json.dumps(definition, ensure_ascii=False), fingerprint, note,
             json.dumps(members or [], ensure_ascii=False), json.dumps(tables or [], ensure_ascii=False)),
        )
    return version


async def get_version(template_id: str, version: int) -> Optional[dict]:
    v = await _one(
        "SELECT * FROM workflow_template_versions WHERE template_id = ? AND version = ?", (template_id, version)
    )
    if v:
        v["definition"] = _loads(v["definition"], {})
        v["members"] = _loads(v.get("members"), [])
        v["tables"] = _loads(v.get("tables"), [])
    return v


async def member_owners(source_instance_id: str, keys: list[str], exclude_template: str) -> dict[str, str]:
    """{workflow id: template name} for the workflows in `keys` another template on the same source
    instance already has, as its root or as a member of its latest version."""
    if not keys:
        return {}
    rows = await _all(
        "SELECT t.id, t.name, t.source_workflow_id, v.members FROM workflow_templates t "
        "LEFT JOIN workflow_template_versions v ON v.template_id = t.id AND v.version = t.latest_version "
        "WHERE t.source_instance_id = ? AND t.id <> ?", (source_instance_id, exclude_template),
    )
    out: dict[str, str] = {}
    wanted = set(keys)
    for r in rows:
        owned = {r["source_workflow_id"]} | {m.get("key") for m in _loads(r.get("members"), []) or []}
        for k in owned & wanted:
            out.setdefault(k, r["name"])
    return out

async def list_versions(template_id: str) -> list[dict]:
    return await _all(
        "SELECT version, fingerprint, note, created_at, "
        "(SELECT count(*) FROM jsonb_array_elements(members::jsonb)) AS member_count, "
        "(SELECT count(*) FROM jsonb_array_elements(tables::jsonb)) AS table_count "
        "FROM workflow_template_versions "
        "WHERE template_id = ? ORDER BY version DESC", (template_id,),
    )


# ── Links ────────────────────────────────────────────────────────────────────


def _link(row: Optional[dict]) -> Optional[dict]:
    if row is None:
        return None
    row["cred_map"] = _loads(row.get("cred_map"), {})
    row["status_detail"] = _loads(row.get("status_detail"), {})
    row["baseline"] = _loads(row.get("baseline"), None) or None
    row["params"] = _loads(row.get("params"), {})
    row["bundle_state"] = _loads(row.get("bundle_state"), {}) or {}
    if "template_parameters" in row:
        row["template_parameters"] = _loads(row.get("template_parameters"), [])
    return row


async def list_links(template_id: Optional[str] = None, instance_ids: Optional[list[str]] = None) -> list[dict]:
    clauses, params = [], []
    if template_id:
        clauses.append("l.template_id = ?")
        params.append(template_id)
    if instance_ids is not None:
        if not instance_ids:
            return []
        clauses.append("l.instance_id = ANY(?)")
        params.append(list(instance_ids))
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    rows = await _all(
        "SELECT l.*, t.name AS template_name, t.latest_version, t.org_id, t.parameters AS template_parameters "
        "FROM template_links l "
        f"JOIN workflow_templates t ON t.id = l.template_id {where} ORDER BY l.instance_id, l.project_name",
        tuple(params),
    )
    return [_link(r) for r in rows]


def _copy_scope(instance_ids: Optional[list[str]], org_id: Optional[str]) -> tuple[str, list]:
    clauses, params = [], []
    if instance_ids is not None:
        clauses.append("l.instance_id = ANY(?)")
        params.append(list(instance_ids))
    if org_id is not None:
        clauses.append("t.org_id = ?")
        params.append(org_id)
    return ("WHERE " + " AND ".join(clauses)) if clauses else "", params


# The columns a badge or the Overview card shows; never the baseline or values, which are most of a row.
_BADGE_COLS = (
    "l.id AS link_id, l.instance_id, l.project_id, l.project_name, l.workflow_id, l.template_id, "
    "t.name AS template_name, l.version, "
    "t.latest_version, l.status, l.change_count, l.pinned, "
    "COALESCE(l.status_detail::jsonb ->> 'summary', '') AS summary, "
    "(SELECT count(*) FROM jsonb_object_keys(COALESCE(NULLIF(l.params, ''), '{}')::jsonb)) AS value_count"
)


def _badge(row: dict) -> dict:
    out = dict(row)
    out["values"] = int(out.pop("value_count") or 0)
    return out


async def badge_rows(instance_ids: Optional[list[str]], org_id: Optional[str]) -> list[dict]:
    """Managed copies in scope, light: what the workflow list badges need."""
    if instance_ids is not None and not instance_ids:
        return []
    where, params = _copy_scope(instance_ids, org_id)
    rows = await _all(f"SELECT {_BADGE_COLS} FROM template_links l JOIN workflow_templates t ON t.id = l.template_id "
                      f"{where} ORDER BY l.instance_id", tuple(params))
    return [_badge(r) for r in rows]


async def copy_summary(instance_ids: Optional[list[str]], org_id: Optional[str], drifted: tuple,
                       top: int = 5) -> dict:
    """Counts of the copies in scope by sync status, and the most-changed drifted ones."""
    if instance_ids is not None and not instance_ids:
        return {"counts": {}, "top": []}
    where, params = _copy_scope(instance_ids, org_id)
    base = "FROM template_links l JOIN workflow_templates t ON t.id = l.template_id " + where
    counts = {r["status"]: int(r["n"]) for r in await _all(f"SELECT l.status, count(*) AS n {base} GROUP BY l.status",
                                                         tuple(params))}
    cond = ("AND" if where else "WHERE") + " l.status = ANY(?)"
    rows = await _all(f"SELECT {_BADGE_COLS} {base} {cond} ORDER BY l.change_count DESC, l.id LIMIT {int(top)}",
                      tuple(params) + (list(drifted),))
    return {"counts": counts, "top": [_badge(r) for r in rows]}


async def get_link(link_id: str) -> Optional[dict]:
    return _link(await _one(
        "SELECT l.*, t.name AS template_name, t.latest_version, t.org_id, t.parameters AS template_parameters "
        "FROM template_links l "
        "JOIN workflow_templates t ON t.id = l.template_id WHERE l.id = ?", (link_id,),
    ))


async def get_link_for(template_id: str, instance_id: str, project_id: str = "") -> Optional[dict]:
    """The copy of a template on an instance, in one of its projects ('' = no project chosen)."""
    return _link(await _one(
        "SELECT l.*, t.name AS template_name, t.latest_version, t.org_id, t.parameters AS template_parameters "
        "FROM template_links l "
        "JOIN workflow_templates t ON t.id = l.template_id "
        "WHERE l.template_id = ? AND l.instance_id = ? AND l.project_id = ?",
        (template_id, instance_id, project_id or ""),
    ))


async def upsert_link(template_id: str, instance_id: str, workflow_id: str, version: int, cred_map: dict,
                      deployed_fingerprint: str, baseline: Optional[dict] = None,
                      params: Optional[dict] = None, bundle_state: Optional[dict] = None,
                      project_id: str = "", project_name: str = "") -> str:
    """Record a deployed copy. `params` / `bundle_state` None keep the copy's as they are."""
    base = json.dumps(baseline) if baseline else ""
    existing = await get_link_for(template_id, instance_id, project_id)
    values = json.dumps(params if params is not None else (existing or {}).get("params") or {},
                        ensure_ascii=False)
    state = json.dumps(bundle_state if bundle_state is not None else (existing or {}).get("bundle_state") or {},
                       ensure_ascii=False)
    if existing:
        await _exec(
            "UPDATE template_links SET workflow_id = ?, version = ?, cred_map = ?, deployed_fingerprint = ?, "
            "baseline = ?, params = ?, bundle_state = ?, deployed_at = agd_now(), status = 'unknown', "
            "project_name = COALESCE(NULLIF(?, ''), project_name) WHERE id = ?",
            (workflow_id, version, json.dumps(cred_map), deployed_fingerprint, base, values, state, project_name,
             existing["id"]),
        )
        return existing["id"]
    link_id = new_id()
    await _exec(
        "INSERT INTO template_links (id, template_id, instance_id, project_id, project_name, workflow_id, version, "
        "cred_map, deployed_fingerprint, baseline, params, bundle_state) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (link_id, template_id, instance_id, project_id or "", project_name, workflow_id, version,
         json.dumps(cred_map), deployed_fingerprint, base, values, state),
    )
    return link_id


async def restore_link(snapshot: dict) -> None:
    """Put a link back exactly as `snapshot` recorded it."""
    await _exec(
        "INSERT INTO template_links (id, template_id, instance_id, project_id, project_name, workflow_id, version, "
        "cred_map, deployed_fingerprint, baseline, params, bundle_state, pinned, status, deployed_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'unknown', ?) "
        "ON CONFLICT (template_id, instance_id, project_id) DO UPDATE SET workflow_id = EXCLUDED.workflow_id, "
        "version = EXCLUDED.version, cred_map = EXCLUDED.cred_map, "
        "deployed_fingerprint = EXCLUDED.deployed_fingerprint, baseline = EXCLUDED.baseline, params = EXCLUDED.params, "
        "bundle_state = EXCLUDED.bundle_state, "
        "pinned = EXCLUDED.pinned, status = 'unknown', deployed_at = EXCLUDED.deployed_at",
        (snapshot["id"], snapshot["template_id"], snapshot["instance_id"], snapshot.get("project_id") or "",
         snapshot.get("project_name") or "", snapshot["workflow_id"],
         int(snapshot["version"]), json.dumps(snapshot.get("cred_map") or {}),
         snapshot.get("deployed_fingerprint", ""),
         json.dumps(snapshot["baseline"]) if snapshot.get("baseline") else "",
         json.dumps(snapshot.get("params") or {}, ensure_ascii=False),
         json.dumps(snapshot.get("bundle_state") or {}, ensure_ascii=False),
         bool(snapshot.get("pinned")), snapshot.get("deployed_at") or ""),
    )


async def delete_link(link_id: str) -> None:
    await _exec("DELETE FROM template_links WHERE id = ?", (link_id,))


async def delete_link_for(template_id: str, instance_id: str, project_id: str = "") -> None:
    await _exec("DELETE FROM template_links WHERE template_id = ? AND instance_id = ? AND project_id = ?",
                (template_id, instance_id, project_id or ""))


async def set_link_pinned(link_id: str, pinned: bool) -> None:
    await _exec("UPDATE template_links SET pinned = ? WHERE id = ?", (pinned, link_id))


async def learn_link_creds(link_id: str, filled: dict) -> None:
    """Add credentials a copy filled in on its instance to its map, in one statement.

    Only slots the map does not have yet are added: a rollout that picked a credential for a
    slot in the meantime keeps its pick, and nothing else in the map is rewritten.
    """
    await _exec("UPDATE template_links SET cred_map = "
                "(?::jsonb || COALESCE(NULLIF(cred_map, ''), '{}')::jsonb)::text WHERE id = ?",
                (json.dumps(filled), link_id))


async def set_link_status(link_id: str, status: str, change_count: int, detail: dict) -> None:
    await _exec(
        "UPDATE template_links SET status = ?, change_count = ?, status_detail = ?, checked_at = agd_now() "
        "WHERE id = ?",
        (status, change_count, json.dumps(detail, ensure_ascii=False), link_id),
    )


# ── Rollouts ─────────────────────────────────────────────────────────────────


# A template has at most one rollout in these states (migration 029's unique index).
ACTIVE = ("running", "rolling_back")
# A running rollout stamps its heartbeat this often; one silent for STALE is taken as interrupted.
HEARTBEAT_SEC = 20
STALE = "-90 seconds"
# The message of a target a restart interrupted; a rollback undoes what such a target had written.
INTERRUPTED = "Interrupted by a restart."


class Busy(Exception):
    """Another rollout or rollback of the same template is active."""


async def create_rollout(org_id: str, template_id: str, version: int, options: dict,
                         targets: list[dict]) -> str:
    rid = new_id()
    db = await get_db()
    try:
        async with db.transaction() as tx:
            await tx.execute(
                "INSERT INTO template_rollouts (id, org_id, template_id, version, options, heartbeat_at) "
                "VALUES (?, ?, ?, ?, ?, agd_now())",
                (rid, org_id, template_id, version, json.dumps(options)),
            )
            for pos, t in enumerate(targets):
                await tx.execute(
                    "INSERT INTO template_rollout_targets (id, rollout_id, instance_id, instance_name, project_id, "
                    "project_name, pos) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (new_id(), rid, t["id"], t.get("name", ""), t.get("project_id") or "",
                     t.get("project_name") or "", pos),
                )
    except asyncpg.UniqueViolationError:
        raise Busy() from None
    return rid


async def delete_rollout(rollout_id: str) -> None:
    await _exec("DELETE FROM template_rollouts WHERE id = ?", (rollout_id,))


async def set_rollout_version(rollout_id: str, version: int) -> None:
    await _exec("UPDATE template_rollouts SET version = ? WHERE id = ?", (int(version), rollout_id))


async def heartbeat(rollout_id: str) -> None:
    await _exec("UPDATE template_rollouts SET heartbeat_at = agd_now() WHERE id = ?", (rollout_id,))


async def active_rollout(template_id: str) -> Optional[dict]:
    return await _one("SELECT id, status, created_at FROM template_rollouts WHERE template_id = ? AND status = ANY(?)",
                      (template_id, list(ACTIVE)))


async def claim_for_rollback(rollout_id: str) -> bool:
    """Move a finished rollout to rolling_back. False if it is active itself; Busy if another one is."""
    try:
        row = await _one(
            "UPDATE template_rollouts SET status = 'rolling_back', heartbeat_at = agd_now() "
            "WHERE id = ? AND NOT (status = ANY(?)) RETURNING id", (rollout_id, list(ACTIVE)))
    except asyncpg.UniqueViolationError:
        raise Busy() from None
    return row is not None


async def recover_stale(template_id: Optional[str] = None) -> list[str]:
    """Halt rollouts whose heartbeat stopped (their process restarted) and fail their unfinished targets.

    A halted rollout can be rolled back, which undoes whatever it had written. Returns their ids.
    """
    where = "status = ANY(?) AND COALESCE(heartbeat_at, created_at) < agd_now(?)"
    params: list[Any] = [list(ACTIVE), STALE]
    if template_id:
        where += " AND template_id = ?"
        params.append(template_id)
    db = await get_db()
    async with db.transaction() as tx:
        cur = await tx.execute(
            f"UPDATE template_rollouts SET status = 'halted', finished_at = agd_now() WHERE {where} RETURNING id",
            tuple(params))
        ids = [r[0] for r in await cur.fetchall()]
        if ids:
            await tx.execute(
                "UPDATE template_rollout_targets SET status = 'failed', finished_at = agd_now(), message = ? "
                "WHERE rollout_id = ANY(?) AND status IN ('pending', 'running')",
                (f"{INTERRUPTED} Roll the rollout back, or roll out again.", ids))
    return ids


async def set_run_item_active(item_id: str, active: bool) -> None:
    """Record on a promotion run item whether the write left the workflow active (display only)."""
    await _exec("UPDATE promotion_run_items SET after_active = ? WHERE id = ?", (active, item_id))


async def update_target(target_row_id: str, **fields: Any) -> None:
    if not fields:
        return
    cols, params = [], []
    for k, v in fields.items():
        if k in ("unmapped",):
            v = json.dumps(v)
        if k == "prev_link":
            v = json.dumps(v) if v else ""
        if k in ("started_at", "finished_at") and v == "now":
            cols.append(f"{k} = agd_now()")
            continue
        cols.append(f"{k} = ?")
        params.append(v)
    params.append(target_row_id)
    await _exec(f"UPDATE template_rollout_targets SET {', '.join(cols)} WHERE id = ?", tuple(params))


async def finish_rollout(rollout_id: str, status: str) -> None:
    await _exec(
        "UPDATE template_rollouts SET status = ?, finished_at = agd_now() WHERE id = ?", (status, rollout_id)
    )


async def set_rollout_status(rollout_id: str, status: str) -> None:
    await _exec("UPDATE template_rollouts SET status = ? WHERE id = ?", (status, rollout_id))


def _target(row: dict) -> dict:
    row["unmapped"] = _loads(row.get("unmapped"), [])
    row["prev_link"] = _loads(row.get("prev_link"), None)
    return row


async def get_rollout(rollout_id: str) -> Optional[dict]:
    r = await _one(
        "SELECT r.*, t.name AS template_name FROM template_rollouts r "
        "JOIN workflow_templates t ON t.id = r.template_id WHERE r.id = ?", (rollout_id,),
    )
    if not r:
        return None
    r["options"] = _loads(r.get("options"), {})
    r["targets"] = [_target(t) for t in await _all(
        "SELECT * FROM template_rollout_targets WHERE rollout_id = ? ORDER BY pos", (rollout_id,),
    )]
    return r


async def list_rollouts(org_id: Optional[str], template_id: Optional[str] = None, limit: int = 50,
                        instance_ids: Optional[list[str]] = None) -> list[dict]:
    """Recent rollouts. `instance_ids` scopes them: a rollout is in scope when any of its targets is."""
    if instance_ids is not None and not instance_ids:
        return []
    clauses, params = [], []
    if org_id:
        clauses.append("r.org_id = ?")
        params.append(org_id)
    if template_id:
        clauses.append("r.template_id = ?")
        params.append(template_id)
    if instance_ids is not None:
        clauses.append("EXISTS (SELECT 1 FROM template_rollout_targets x WHERE x.rollout_id = r.id "
                       "AND x.instance_id = ANY(?))")
        params.append(list(instance_ids))
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    params.append(min(max(limit, 1), 200))
    return await _all(
        "SELECT r.id, r.template_id, r.version, r.status, r.created_at, r.finished_at, t.name AS template_name, "
        "(SELECT count(*) FROM template_rollout_targets x WHERE x.rollout_id = r.id) AS target_count, "
        "(SELECT count(*) FROM template_rollout_targets x WHERE x.rollout_id = r.id "
        " AND x.status = 'succeeded') AS succeeded, "
        "(SELECT count(*) FROM template_rollout_targets x WHERE x.rollout_id = r.id AND x.status = 'failed') "
        "AS failed, "
        "(SELECT count(*) FROM template_rollout_targets x WHERE x.rollout_id = r.id AND x.status = 'skipped') "
        "AS skipped "
        f"FROM template_rollouts r JOIN workflow_templates t ON t.id = r.template_id {where} "
        "ORDER BY r.created_at DESC LIMIT ?",
        tuple(params),
    )
