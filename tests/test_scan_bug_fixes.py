"""Four correctness fixes from the full-repo scan of 2026-12-11.

- Leader locks hold their own connection, never one from the app pool, and drop leadership when it dies.
- "Export all" and "Download backup" follow n8n's cursor and refuse with 502 instead of an empty or cut backup.
- Daily LLM spend is grouped by the providers' UTC day, whatever the reader's time zone.
- A workspace or fleet meter counts each instance from the scope's own start, not the instance's.
"""

import time

import httpx
import pytest
import respx
from httpx import Response

from backend import jobs
from backend.config import add_instance, set_active_instance
from backend.modules.insights import consumption

DAY = 86_400
N8N = "http://n8n.test:5678"


# ── Leader locks ─────────────────────────────────────────────────────────────


class _Conn:
    def __init__(self, locked=True, broken=False):
        self.locked, self.broken, self.closed = locked, broken, False

    async def fetchval(self, sql, *args, **kw):
        if self.broken:
            raise ConnectionError("gone")
        return self.locked if "advisory" in sql else 1

    async def execute(self, sql, *args):
        return "OK"

    def is_closed(self):
        return self.closed

    async def close(self, timeout=None):
        self.closed = True

    def terminate(self):
        self.closed = True


def _connect_returning(conn, monkeypatch):
    import asyncpg

    async def connect(*a, **kw):
        return conn

    monkeypatch.setattr(asyncpg, "connect", connect)


async def test_a_lock_taken_keeps_its_own_connection(monkeypatch):
    conn = _Conn(locked=True)
    _connect_returning(conn, monkeypatch)
    lock = jobs.AdvisoryLock("t", 1)
    assert await lock.try_acquire() and lock.held and not conn.closed
    await lock.release()
    assert conn.closed and not lock.held


async def test_a_lock_not_taken_or_failing_leaves_no_connection_open(monkeypatch):
    busy = _Conn(locked=False)
    _connect_returning(busy, monkeypatch)
    assert not await jobs.AdvisoryLock("t", 1).try_acquire()
    assert busy.closed
    broken = _Conn(broken=True)
    _connect_returning(broken, monkeypatch)
    assert not await jobs.AdvisoryLock("t", 1).try_acquire()
    assert broken.closed


async def test_a_dead_lock_connection_drops_leadership(monkeypatch):
    conn = _Conn(locked=True)
    _connect_returning(conn, monkeypatch)
    lock = jobs.AdvisoryLock("t", 1)
    await lock.try_acquire()
    assert await lock.alive()
    conn.broken = True
    assert not await lock.alive() and not lock.held and conn.closed


async def test_the_leader_loop_never_touches_the_app_pool(monkeypatch):
    conn = _Conn(locked=True)
    _connect_returning(conn, monkeypatch)

    async def no_pool():
        raise AssertionError("the leader lock must not use the app pool")

    monkeypatch.setattr("backend.database.get_db", no_pool)
    loop = jobs.LeaderLoop("t", 1, 60, lambda: None)
    assert await loop._try_lead() and loop.leader
    await loop._release()
    assert not loop.leader and conn.closed


# ── Export all / backup ──────────────────────────────────────────────────────


@pytest.fixture
def n8n_active(tmp_data_dir):
    add_instance({"id": "inst-x", "name": "x", "url": N8N, "api_key": "k"})
    set_active_instance("inst-x")


async def test_export_follows_the_cursor_past_250(n8n_active):
    from backend.modules.n8n_proxy import client

    pages = [{"data": [{"id": str(i)} for i in range(250)], "nextCursor": "p2"},
             {"data": [{"id": str(i)} for i in range(250, 400)], "nextCursor": None}]
    with respx.mock(assert_all_called=False) as m:
        m.get(f"{N8N}/api/v1/workflows").mock(side_effect=[Response(200, json=pages[0]), Response(200, json=pages[1])])
        got = await client.export_all_workflows()
    assert len(got) == 400


async def test_a_refused_export_is_a_502_not_an_empty_backup(n8n_active):
    import importlib

    router_mod = importlib.import_module("backend.modules.n8n_proxy.router")
    with respx.mock(assert_all_called=False) as m:
        m.get(f"{N8N}/api/v1/workflows").mock(return_value=Response(401, json={"message": "unauthorized"}))
        with pytest.raises(router_mod.HTTPException) as exc:
            await router_mod._export_all_or_502(False)
    assert exc.value.status_code == 502


async def test_an_unreachable_n8n_is_a_502(n8n_active):
    import importlib

    router_mod = importlib.import_module("backend.modules.n8n_proxy.router")
    with respx.mock(assert_all_called=False) as m:
        m.get(f"{N8N}/api/v1/workflows").mock(side_effect=httpx.ConnectError("down"))
        with pytest.raises(router_mod.HTTPException) as exc:
            await router_mod._export_all_or_502(False)
    assert exc.value.status_code == 502


# ── Daily LLM spend ──────────────────────────────────────────────────────────


async def test_daily_spend_keeps_each_utc_days_own_last_total(test_db):
    """At UTC-5 the old query kept the next UTC day's first hours as the day's total."""
    from backend.modules.llm_cost import store
    from backend.modules.llm_cost.models import Snapshot, Spend

    await store.create_source("src", "demo", "Fake", {})
    day = (int(time.time()) // DAY - 2) * DAY
    # Day D: totals rise to 9.0 at 23:00 UTC. Day D+1: 0.4 at 03:00 UTC (still D's evening at UTC-5).
    for ts, amount in ((day + 10 * 3600, 3.0), (day + 23 * 3600, 9.0), (day + DAY + 3 * 3600, 0.4)):
        await store.record_history(Snapshot("src", "F", ts, spend=(Spend("today", amount),)), 900)
    rows = await store.daily_spend(["src"], "today", 5)
    by_day = {r["day"]: r["amount"] for r in rows}
    d0 = time.strftime("%Y-%m-%d", time.gmtime(day))
    assert by_day[d0] == 9.0


# ── Consumption meter per scope ──────────────────────────────────────────────


def test_a_later_scope_counts_from_its_own_start():
    now = 200 * DAY
    fleet_start, inst_start = 100 * DAY, 150 * DAY
    # Snapshot from the earliest start covering the instance (the fleet's); buckets split at the instance's start.
    snaps = [{"instance_id": "x", "reporting_status": "reporting", "successful": 300, "total": 330, "failed": 30,
              "window_start": fleet_start, "window_end": now}]
    buckets = [
        {"instance_id": "x", "bucket_start": fleet_start, "bucket_end": inst_start, "successful": 200, "total": 210,
         "failed": 10},
        {"instance_id": "x", "bucket_start": inst_start, "bucket_end": now, "successful": 100, "total": 120,
         "failed": 20},
    ]
    fleet = consumption._scoped_snapshots(snaps, buckets, fleet_start)
    inst = consumption._scoped_snapshots(snaps, buckets, inst_start)
    assert fleet[0]["successful"] == 300
    assert (inst[0]["successful"], inst[0]["total"], inst[0]["failed"]) == (100, 120, 20)


def test_without_buckets_that_far_back_the_snapshot_is_marked_partial():
    snaps = [{"instance_id": "x", "reporting_status": "reporting", "successful": 5, "total": 5, "failed": 0,
              "window_start": 50 * DAY, "window_end": 60 * DAY}]
    out = consumption._scoped_snapshots(snaps, [], 10 * DAY)
    assert out[0]["partial"] and out[0]["successful"] == 5


def test_backfill_puts_a_bucket_edge_at_every_meter_start():
    assert consumption._anchors([{"period_start": 30 * DAY, "period_days": 30},
                                 {"period_start": 10 * DAY, "period_days": 30}], 100 * DAY) == [10 * DAY, 30 * DAY]
