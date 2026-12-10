"""Postgres storage for queue and worker samples."""

from __future__ import annotations

import json
import time
from typing import Any, Optional

from backend.database import get_db
from backend.modules.queues import constants as C

COUNTS = ("waiting", "active", "delayed", "failed", "completed")


def now() -> int:
    return int(time.time())


async def insert_queue_sample(instance_id: str, s: dict) -> None:
    db = await get_db()
    await db.execute(
        """INSERT INTO queue_samples (instance_id, ts, source, waiting, active, delayed, failed, completed,
                                      redis_json, ok, error)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT (instance_id, ts, source) DO UPDATE SET
             waiting = EXCLUDED.waiting, active = EXCLUDED.active, delayed = EXCLUDED.delayed,
             failed = EXCLUDED.failed, completed = EXCLUDED.completed, redis_json = EXCLUDED.redis_json,
             ok = EXCLUDED.ok, error = EXCLUDED.error""",
        (instance_id, int(s["ts"]), s["source"], *(s.get(k) for k in COUNTS),
         json.dumps(s.get("redis") or {}), bool(s.get("ok")), s.get("error") or ""),
    )
    await db.commit()


async def insert_worker_samples(instance_id: str, ts: int, rows: list[dict]) -> None:
    db = await get_db()
    for w in rows:
        await db.execute(
            """INSERT INTO worker_samples
                 (instance_id, ts, member, role, healthy, ready, latency_ms, error, restarts, started_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT (instance_id, ts, member) DO UPDATE SET
                 role = EXCLUDED.role, healthy = EXCLUDED.healthy, ready = EXCLUDED.ready,
                 latency_ms = EXCLUDED.latency_ms, error = EXCLUDED.error,
                 restarts = EXCLUDED.restarts, started_at = EXCLUDED.started_at""",
            (instance_id, int(ts), w["member"], w.get("role") or "worker", bool(w.get("healthy")),
             bool(w.get("ready")), w.get("latency_ms"), w.get("error") or "", w.get("restarts"), w.get("started_at")),
        )
    await db.commit()


def _row(r: Any) -> dict:
    d = dict(r)
    d["redis"] = json.loads(d.pop("redis_json") or "{}")
    return d


async def latest(instance_id: str) -> dict[str, dict]:
    """Newest sample per source for one instance."""
    db = await get_db()
    async with db.execute(
        """SELECT DISTINCT ON (source) * FROM queue_samples WHERE instance_id = ?
           ORDER BY source, ts DESC""", (instance_id,)) as cur:
        return {r["source"]: _row(r) for r in await cur.fetchall()}


async def latest_workers(instance_id: str) -> list[dict]:
    db = await get_db()
    async with db.execute(
        "SELECT MAX(ts) AS ts FROM worker_samples WHERE instance_id = ?", (instance_id,)) as cur:
        r = await cur.fetchone()
    if not r or r["ts"] is None:
        return []
    async with db.execute(
        "SELECT * FROM worker_samples WHERE instance_id = ? AND ts = ? ORDER BY role, member",
        (instance_id, int(r["ts"]))) as cur:
        return [dict(x) for x in await cur.fetchall()]


async def series(instance_id: str, since: int, source: str = "", max_points: int = 2000) -> list[dict]:
    """Samples since `since`, downsampled by ts bucket when the raw count exceeds max_points."""
    db = await get_db()
    args: list[Any] = [instance_id, since]
    src = ""
    if source:
        src = " AND source = ?"
        args.append(source)
    async with db.execute(
        f"SELECT COUNT(*) AS n FROM queue_samples WHERE instance_id = ? AND ts >= ? AND ok{src}", args) as cur:
        n = int((await cur.fetchone())["n"])
    if n <= max_points:
        async with db.execute(
            f"""SELECT ts, source, waiting, active, delayed, failed, completed FROM queue_samples
                WHERE instance_id = ? AND ts >= ? AND ok{src} ORDER BY ts""", args) as cur:
            return [dict(r) for r in await cur.fetchall()]
    bucket = max(int(C.TICK_SEC), ((now() - since) // max_points) + 1)
    async with db.execute(
        f"""SELECT (ts / ?) * ? AS ts, source, MAX(waiting) AS waiting, MAX(active) AS active,
                   MAX(delayed) AS delayed, MAX(failed) AS failed, MAX(completed) AS completed
            FROM queue_samples WHERE instance_id = ? AND ts >= ? AND ok{src}
            GROUP BY 1, 2 ORDER BY 1""", [bucket, bucket, *args]) as cur:
        return [dict(r) for r in await cur.fetchall()]


async def worker_series(instance_id: str, since: int, max_points: int = 2000) -> list[dict]:
    """Worker members per tick since `since`: how many were listed and how many were ready."""
    db = await get_db()
    bucket = max(1, ((now() - since) // max_points) + 1)
    async with db.execute(
        """SELECT b AS ts, MAX(listed) AS listed, MAX(ready) AS ready FROM (
             SELECT (ts / ?) * ? AS b, ts, COUNT(*) AS listed, SUM(CASE WHEN ready THEN 1 ELSE 0 END) AS ready
             FROM worker_samples WHERE instance_id = ? AND ts >= ? AND role = 'worker' GROUP BY ts
           ) t GROUP BY b ORDER BY b""", (bucket, bucket, instance_id, since)) as cur:
        return [{"ts": int(r["ts"]), "listed": int(r["listed"] or 0), "ready": int(r["ready"] or 0)}
                for r in await cur.fetchall()]


async def window(instance_id: str, since: int) -> list[dict]:
    """Every ok sample (any source) since `since`, oldest first, for the detectors."""
    db = await get_db()
    async with db.execute(
        """SELECT ts, source, waiting, active FROM queue_samples
           WHERE instance_id = ? AND ts >= ? AND ok ORDER BY ts""", (instance_id, since)) as cur:
        return [dict(r) for r in await cur.fetchall()]


async def workers_ready_since(instance_id: str, since: int) -> Optional[bool]:
    """True when at least one worker member was ready on every worker tick in the window; None without data."""
    db = await get_db()
    async with db.execute(
        """SELECT ts, BOOL_OR(ready) AS any_ready FROM worker_samples
           WHERE instance_id = ? AND ts >= ? AND role = 'worker' GROUP BY ts""", (instance_id, since)) as cur:
        rows = await cur.fetchall()
    if not rows:
        return None
    return all(bool(r["any_ready"]) for r in rows)


async def prune(days: int = C.RETENTION_DAYS) -> int:
    db = await get_db()
    cutoff = now() - days * 86400
    cur = await db.execute("DELETE FROM queue_samples WHERE ts < ?", (cutoff,))
    n = cur.rowcount or 0
    cur = await db.execute("DELETE FROM worker_samples WHERE ts < ?", (cutoff,))
    n += cur.rowcount or 0
    await db.commit()
    return n
