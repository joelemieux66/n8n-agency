"""Postgres storage for alerts, owners, destinations, watches and the outbox."""

from __future__ import annotations

import json
import secrets
import time
from typing import Any, Optional
from urllib.parse import urlparse

from backend.config import decrypt_value, encrypt_value
from backend.database import get_db
from backend.modules.alerts import constants as C


def now() -> int:
    return int(time.time())


def _row(r, json_field: str = "evidence_json", out: str = "evidence") -> dict:
    d = dict(r)
    if json_field in d:
        try:
            d[out] = json.loads(d.pop(json_field) or "{}")
        except ValueError:
            d[out] = None
    return d


# ── alerts ───────────────────────────────────────────────────────────────────


async def open_or_touch(kind: str, severity: str, dedup_key: str, instance_id: str, workflow_id: str,
                        workflow_name: str, title: str, evidence: dict, at: int,
                        finding_id: Optional[int] = None, count_failure: bool = False) -> tuple[dict, bool]:
    """Insert an open alert or touch the open one on the same key. Returns (alert, opened)."""
    db = await get_db()
    rows = await db.fetch(
        """INSERT INTO alerts (kind, severity, state, instance_id, workflow_id, workflow_name, dedup_key, finding_id,
                               title, opened_at, last_seen_at, failure_count, evidence_json)
           VALUES (?, ?, 'open', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT (dedup_key) WHERE state <> 'closed' DO UPDATE SET
             last_seen_at = EXCLUDED.last_seen_at,
             severity = EXCLUDED.severity,
             failure_count = alerts.failure_count + EXCLUDED.failure_count,
             workflow_name = CASE WHEN EXCLUDED.workflow_name <> '' THEN EXCLUDED.workflow_name
                                  ELSE alerts.workflow_name END,
             evidence_json = EXCLUDED.evidence_json
           RETURNING *, (xmax = 0) AS inserted""",
        (kind, severity, instance_id, workflow_id, workflow_name or "", dedup_key, finding_id, title, at, at,
         1 if count_failure else 0, json.dumps(evidence, default=str)),
    )
    await db.commit()
    d = _row(rows[0])
    return d, bool(d.pop("inserted"))


async def get_alert(alert_id: int) -> Optional[dict]:
    db = await get_db()
    rows = await db.fetch("SELECT * FROM alerts WHERE id = ?", (alert_id,))
    return _row(rows[0]) if rows else None


async def open_by_key(dedup_key: str) -> Optional[dict]:
    db = await get_db()
    rows = await db.fetch("SELECT * FROM alerts WHERE dedup_key = ? AND state <> 'closed'", (dedup_key,))
    return _row(rows[0]) if rows else None


async def list_open(kind: str = "") -> list[dict]:
    db = await get_db()
    sql = "SELECT * FROM alerts WHERE state <> 'closed'"
    params: list[Any] = []
    if kind:
        sql += " AND kind = ?"
        params.append(kind)
    return [_row(r) for r in await db.fetch(sql + " ORDER BY opened_at DESC", tuple(params))]


async def list_for_workflow(instance_id: str, workflow_id: str, include_closed: bool = False) -> list[dict]:
    db = await get_db()
    sql = "SELECT * FROM alerts WHERE instance_id = ? AND workflow_id = ?"
    if not include_closed:
        sql += " AND state <> 'closed'"
    rows = await db.fetch(sql + " ORDER BY opened_at DESC LIMIT 100", (instance_id, workflow_id))
    return [_row(r) for r in rows]


async def closed_exists(dedup_key: str) -> bool:
    db = await get_db()
    rows = await db.fetch("SELECT 1 FROM alerts WHERE dedup_key = ? AND state = 'closed' LIMIT 1", (dedup_key,))
    return bool(rows)


async def update_alert(alert_id: int, **fields: Any) -> None:
    if not fields:
        return
    if "evidence" in fields:
        fields["evidence_json"] = json.dumps(fields.pop("evidence"), default=str)
    db = await get_db()
    sets = ", ".join(f"{k} = ?" for k in fields)
    await db.execute(f"UPDATE alerts SET {sets} WHERE id = ?", (*fields.values(), alert_id))
    await db.commit()


async def close_alert(alert_id: int, reason: str, at: int) -> None:
    await update_alert(alert_id, state="closed", closed_at=at, close_reason=reason)


async def list_alerts(
    instance_ids: Optional[list[str]], kind: str = "", state: str = "", limit: int = 100
) -> list[dict]:
    if instance_ids is not None and not instance_ids:
        return []
    db = await get_db()
    sql = "SELECT * FROM alerts WHERE 1=1"
    params: list[Any] = []
    if instance_ids is not None:
        sql += " AND (instance_id = ANY(?) OR instance_id = '')"
        params.append(list(instance_ids))
    if kind:
        sql += " AND kind = ?"
        params.append(kind)
    if state == "open":
        sql += " AND state <> 'closed'"
    elif state:
        sql += " AND state = ?"
        params.append(state)
    sql += " ORDER BY opened_at DESC LIMIT ?"
    params.append(max(1, min(int(limit), 500)))
    return [_row(r) for r in await db.fetch(sql, tuple(params))]


# ── owners ───────────────────────────────────────────────────────────────────


async def list_owners(instance_id: str, workflow_id: str) -> list[dict]:
    db = await get_db()
    rows = await db.fetch(
        "SELECT * FROM workflow_owners WHERE instance_id = ? AND workflow_id = ? ORDER BY role, created_at, id",
        (instance_id, workflow_id),
    )
    return [dict(r) for r in rows]


async def add_owner(instance_id: str, workflow_id: str, role: str, name: str, email: str, slack_user_id: str,
                    by: str) -> dict:
    db = await get_db()
    if role == "primary":
        await db.execute(
            "DELETE FROM workflow_owners WHERE instance_id = ? AND workflow_id = ? AND role = 'primary'",
            (instance_id, workflow_id),
        )
    rows = await db.fetch(
        """INSERT INTO workflow_owners
             (instance_id, workflow_id, role, name, email, slack_user_id, confirmed_by, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?) RETURNING *""",
        (instance_id, workflow_id, role, name, email or "", slack_user_id or "", by, now()),
    )
    await db.commit()
    return dict(rows[0])


async def get_owner(owner_id: int) -> dict | None:
    db = await get_db()
    rows = await db.fetch("SELECT * FROM workflow_owners WHERE id = ?", (owner_id,))
    return dict(rows[0]) if rows else None


async def delete_owner(owner_id: int) -> bool:
    db = await get_db()
    res = await db.execute("DELETE FROM workflow_owners WHERE id = ?", (owner_id,))
    await db.commit()
    return bool(getattr(res, "rowcount", 0))


async def owned_workflow_keys() -> set[tuple[str, str]]:
    db = await get_db()
    rows = await db.fetch("SELECT DISTINCT instance_id, workflow_id FROM workflow_owners WHERE slack_user_id <> ''")
    return {(r["instance_id"], r["workflow_id"]) for r in rows}


# ── per-workflow settings ────────────────────────────────────────────────────


async def failure_alerts_enabled(instance_id: str, workflow_id: str) -> bool:
    db = await get_db()
    rows = await db.fetch(
        "SELECT failure_alerts FROM alert_automation_settings WHERE instance_id = ? AND workflow_id = ?",
        (instance_id, workflow_id),
    )
    return bool(rows and rows[0]["failure_alerts"])


async def set_failure_alerts(instance_id: str, workflow_id: str, on: bool) -> None:
    db = await get_db()
    await db.execute(
        """INSERT INTO alert_automation_settings (instance_id, workflow_id, failure_alerts, updated_at)
           VALUES (?, ?, ?, ?)
           ON CONFLICT (instance_id, workflow_id) DO UPDATE SET failure_alerts = EXCLUDED.failure_alerts,
             updated_at = EXCLUDED.updated_at""",
        (instance_id, workflow_id, on, now()),
    )
    await db.commit()


async def enabled_workflows(instance_id: str) -> set[str]:
    db = await get_db()
    rows = await db.fetch(
        "SELECT workflow_id FROM alert_automation_settings WHERE instance_id = ? AND failure_alerts", (instance_id,)
    )
    return {r["workflow_id"] for r in rows}


# ── destinations ─────────────────────────────────────────────────────────────


def _dest_row(r, with_config: bool = False) -> dict:
    d = dict(r)
    enc = d.pop("config_encrypted", "")
    d["readable"] = True
    if with_config:
        try:
            d["config"] = json.loads(decrypt_value(enc) or "{}") if enc else {}
        except Exception:
            d["config"] = None
            d["readable"] = False
    return d


def host_of(url: str) -> str:
    try:
        return urlparse(url).hostname or ""
    except Exception:
        return ""


async def list_destinations(with_config: bool = False) -> list[dict]:
    db = await get_db()
    rows = await db.fetch("SELECT * FROM alert_destinations ORDER BY created_at")
    return [_dest_row(r, with_config) for r in rows]


async def get_destination(dest_id: str, with_config: bool = False) -> Optional[dict]:
    db = await get_db()
    rows = await db.fetch("SELECT * FROM alert_destinations WHERE id = ?", (dest_id,))
    return _dest_row(rows[0], with_config) if rows else None


async def create_destination(dtype: str, name: str, config: dict) -> dict:
    db = await get_db()
    dest_id = "dst_" + secrets.token_hex(6)
    at = now()
    await db.execute(
        """INSERT INTO alert_destinations (id, type, name, enabled, config_encrypted, host, created_at, updated_at)
           VALUES (?, ?, ?, TRUE, ?, ?, ?, ?)""",
        (dest_id, dtype, name, encrypt_value(json.dumps(config)),
         host_of(config.get("url") or config.get("webhook_url") or ""), at, at),
    )
    await db.commit()
    return await get_destination(dest_id)


async def update_destination(dest_id: str, *, name: Optional[str] = None, enabled: Optional[bool] = None,
                             config: Optional[dict] = None, last_delivery_state: Optional[str] = None,
                             touch: bool = True) -> Optional[dict]:
    db = await get_db()
    sets: list[str] = []
    vals: list[Any] = []
    if name is not None:
        sets.append("name = ?")
        vals.append(name)
    if enabled is not None:
        sets.append("enabled = ?")
        vals.append(enabled)
    if config is not None:
        sets.append("config_encrypted = ?")
        vals.append(encrypt_value(json.dumps(config)))
        sets.append("host = ?")
        vals.append(host_of(config.get("url") or config.get("webhook_url") or ""))
    if last_delivery_state is not None:
        sets.append("last_delivery_state = ?")
        vals.append(last_delivery_state)
    if touch:
        sets.append("updated_at = ?")
        vals.append(now())
    if not sets:
        return await get_destination(dest_id)
    vals.append(dest_id)
    await db.execute(f"UPDATE alert_destinations SET {', '.join(sets)} WHERE id = ?", tuple(vals))
    await db.commit()
    return await get_destination(dest_id)


async def delete_destination(dest_id: str) -> bool:
    db = await get_db()
    await db.execute(
        "DELETE FROM alert_notifications WHERE recipient_kind = 'destination' AND recipient_key = ?", (dest_id,)
    )
    res = await db.execute("DELETE FROM alert_destinations WHERE id = ?", (dest_id,))
    await db.commit()
    return bool(getattr(res, "rowcount", 0))


# ── subscriptions and the catch-all ──────────────────────────────────────────


async def list_subscriptions() -> list[dict]:
    db = await get_db()
    return [dict(r) for r in await db.fetch("SELECT * FROM alert_subscriptions ORDER BY id")]


async def create_subscription(destination_id: str, scope_type: str, scope_id: str, kinds: str, min_severity: str,
                              recoveries: bool, frequency: str, scope_filter: str = "") -> dict:
    db = await get_db()
    rows = await db.fetch(
        """INSERT INTO alert_subscriptions
             (destination_id, scope_type, scope_id, scope_filter, kinds, min_severity, recoveries, frequency,
              created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING *""",
        (destination_id, scope_type, scope_id, scope_filter, kinds, min_severity, recoveries, frequency, now()),
    )
    await db.commit()
    return dict(rows[0])


async def delete_subscription(sub_id: int) -> bool:
    db = await get_db()
    res = await db.execute("DELETE FROM alert_subscriptions WHERE id = ?", (sub_id,))
    await db.commit()
    return bool(getattr(res, "rowcount", 0))


async def catch_all_destination_ids() -> list[str]:
    db = await get_db()
    rows = await db.fetch(
        "SELECT destination_id FROM alert_subscriptions WHERE scope_type = 'fleet' AND scope_filter = 'unowned'"
        " ORDER BY id"
    )
    return [r["destination_id"] for r in rows]


async def set_catch_all(destination_ids: list[str], min_severity: str = "low") -> list[str]:
    db = await get_db()
    await db.execute("DELETE FROM alert_subscriptions WHERE scope_type = 'fleet' AND scope_filter = 'unowned'")
    for did in destination_ids:
        await db.execute(
            """INSERT INTO alert_subscriptions
                 (destination_id, scope_type, scope_id, scope_filter, kinds, min_severity, recoveries, frequency,
                  created_at)
               VALUES (?, 'fleet', 'all', 'unowned', ?, ?, TRUE, 'immediate', ?)""",
            (did, ",".join(C.KINDS), min_severity, now()),
        )
    await db.commit()
    return await catch_all_destination_ids()


# ── outbox ───────────────────────────────────────────────────────────────────


def idempotency_key(alert_id: Optional[int], transition: str, recipient_key: str, at: int) -> str:
    bucket = at // C.NOTIFY_MIN_GAP_SEC
    return f"{alert_id or 'none'}|{transition}|{recipient_key}|{bucket}"


async def enqueue(alert_id: Optional[int], transition: str, route: str, subscription_id: Optional[int],
                  recipient_kind: str, recipient_key: str, channel: str, payload: dict, at: int,
                  state: str = "pending", error: str = "") -> Optional[int]:
    """One row per transition per recipient. A re-run inside the bucket inserts nothing."""
    db = await get_db()
    rows = await db.fetch(
        """INSERT INTO alert_notifications
             (alert_id, transition, route, subscription_id, recipient_kind, recipient_key, channel, payload_json,
              state, attempts, not_before, last_error, idempotency_key, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?)
           ON CONFLICT (idempotency_key) DO NOTHING RETURNING id""",
        (alert_id, transition, route, subscription_id, recipient_kind, recipient_key, channel,
         json.dumps(payload, default=str), state, at, error[:C.DELIVERY_ERROR_MAX_LENGTH],
         idempotency_key(alert_id, transition, f"{recipient_kind}:{recipient_key}", at), at, at),
    )
    await db.commit()
    return int(rows[0]["id"]) if rows else None


async def due_rows(at: int, limit: int = C.DELIVERY_BATCH) -> list[dict]:
    db = await get_db()
    rows = await db.fetch(
        """SELECT * FROM alert_notifications WHERE state IN ('pending', 'failed') AND not_before <= ?
           ORDER BY not_before LIMIT ?""",
        (at, limit),
    )
    return [_row(r, "payload_json", "payload") for r in rows]


async def claim(row_id: int, expected_updated_at: int, next_not_before: int, at: int) -> bool:
    """Count the attempt before the send, in one compare-and-swap."""
    db = await get_db()
    res = await db.execute(
        """UPDATE alert_notifications SET attempts = attempts + 1, not_before = ?, updated_at = ?
           WHERE id = ? AND updated_at = ? AND state IN ('pending', 'failed')""",
        (next_not_before, at, row_id, expected_updated_at),
    )
    await db.commit()
    return bool(getattr(res, "rowcount", 0))


async def settle(row_id: int, expected_updated_at: int, state: str, error: str, at: int) -> bool:
    db = await get_db()
    res = await db.execute(
        "UPDATE alert_notifications SET state = ?, last_error = ?, updated_at = ? WHERE id = ? AND updated_at = ?",
        (state, error[:C.DELIVERY_ERROR_MAX_LENGTH], at, row_id, expected_updated_at),
    )
    await db.commit()
    return bool(getattr(res, "rowcount", 0))


async def sweep_outbox(at: int) -> int:
    db = await get_db()
    res = await db.execute(
        """DELETE FROM alert_notifications WHERE id IN (
             SELECT id FROM alert_notifications
             WHERE state NOT IN ('pending', 'failed') AND created_at < ? ORDER BY created_at LIMIT ?)""",
        (at - C.OUTBOX_RETENTION_SEC, C.OUTBOX_SWEEP_BATCH),
    )
    await db.commit()
    return int(getattr(res, "rowcount", 0) or 0)


async def destination_recent_states(dest_id: str, since_updated: int, limit: int) -> list[str]:
    db = await get_db()
    rows = await db.fetch(
        """SELECT state FROM alert_notifications
           WHERE recipient_kind = 'destination' AND recipient_key = ? AND state IN ('sent', 'dead')
             AND created_at >= ? AND last_error NOT IN ('destination_disabled')
           ORDER BY created_at DESC LIMIT ?""",
        (dest_id, since_updated, limit),
    )
    return [r["state"] for r in rows]


async def log_page(bucket: str, page: int, instance_ids: Optional[list[str]]) -> dict:
    """A page of ALERTS, each carrying every delivery the outbox still holds for it."""
    db = await get_db()
    having = {
        "not_sent": "HAVING BOOL_OR(n.state = 'dead')",
        "retrying": "HAVING NOT BOOL_OR(n.state = 'dead') AND BOOL_OR(n.state IN ('pending', 'failed'))",
        "sent": "HAVING BOOL_AND(n.state = 'sent')",
        "all": "",
    }.get(bucket, "HAVING BOOL_OR(n.state = 'dead')")
    where = "WHERE n.alert_id IS NOT NULL"
    params: list[Any] = []
    if instance_ids is not None:
        where += " AND (a.instance_id = ANY(?) OR a.instance_id = '')"
        params.append(list(instance_ids))
    groups = await db.fetch(
        f"""SELECT n.alert_id, MAX(n.created_at) AS newest, COUNT(*) AS deliveries
            FROM alert_notifications n JOIN alerts a ON a.id = n.alert_id
            {where} GROUP BY n.alert_id {having}
            ORDER BY newest DESC, n.alert_id DESC LIMIT ? OFFSET ?""",
        (*params, C.LOG_PAGE_SIZE, max(0, page - 1) * C.LOG_PAGE_SIZE),
    )
    total_rows = await db.fetch(
        f"""SELECT COUNT(*) AS c FROM (SELECT n.alert_id FROM alert_notifications n JOIN alerts a ON a.id = n.alert_id
            {where} GROUP BY n.alert_id {having}) g""",
        tuple(params),
    )
    ids = [int(g["alert_id"]) for g in groups]
    out = []
    if ids:
        alerts = {a["id"]: _row(a) for a in await db.fetch("SELECT * FROM alerts WHERE id = ANY(?)", (ids,))}
        deliveries = await db.fetch(
            "SELECT * FROM alert_notifications WHERE alert_id = ANY(?) ORDER BY created_at", (ids,)
        )
        by_alert: dict[int, list[dict]] = {}
        for d in deliveries:
            row = _row(d, "payload_json", "payload")
            row["subject"] = (row.get("payload") or {}).get("title") if isinstance(row.get("payload"), dict) else None
            row.pop("payload", None)
            by_alert.setdefault(int(d["alert_id"]), []).append(row)
        for aid in ids:
            a = alerts.get(aid)
            if not a:
                continue
            rows = by_alert.get(aid, [])
            recips: dict[str, dict] = {}
            for r in rows:
                key = f"{r['recipient_kind']}:{r['recipient_key']}"
                rec = recips.setdefault(key, {
                    "recipient_kind": r["recipient_kind"], "recipient_key": r["recipient_key"],
                    "route": r["route"], "channel": r["channel"], "deliveries": [],
                })
                rec["deliveries"].append({k: r[k] for k in ("id", "transition", "state", "attempts", "last_error",
                                                            "created_at", "updated_at", "not_before")})
            states = [r["state"] for r in rows]
            retrying = any(s in ("pending", "failed") for s in states)
            b = "not_sent" if "dead" in states else "retrying" if retrying else "sent"
            sent_to = sum(1 for rec in recips.values() if all(d["state"] == "sent" for d in rec["deliveries"]))
            prev = await db.fetch(
                """SELECT closed_at FROM alerts WHERE dedup_key = ? AND state = 'closed' AND id <> ?
                   ORDER BY closed_at DESC LIMIT 1""",
                (a["dedup_key"], aid),
            )
            prev_closed = int(prev[0]["closed_at"]) if prev and prev[0]["closed_at"] else None
            flapping = prev_closed is not None and a["opened_at"] - prev_closed <= C.FLAP_REOPEN_WINDOW_SEC
            out.append({
                "alert": a, "bucket": b, "recipient_count": len(recips), "sent_count": sent_to,
                "transitions": sorted({r["transition"] for r in rows}), "recipients": list(recips.values()),
                "subject": next((r["subject"] for r in reversed(rows) if r.get("subject")), None),
                "flapping": flapping,
            })
    return {"alerts": out, "total": int(total_rows[0]["c"]) if total_rows else 0, "page": page,
            "page_size": C.LOG_PAGE_SIZE, "filter": bucket}
