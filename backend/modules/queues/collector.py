"""Leader-elected collector: one tick samples every queue-mode instance over the three
paths, stores the rows, judges the duration-gated conditions and pushes the live card."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Optional

from backend.config import get_instances
from backend.jobs import LeaderLoop
from backend.modules.queues import constants as C
from backend.modules.queues import paths, store

logger = logging.getLogger(__name__)

# Last sample per instance for the live endpoint; the store is the record.
_live: dict[str, dict] = {}
_last_prune = 0.0
# A path that fails is not tried again for PATH_RETRY_SEC, so one unreachable source cannot slow every tick.
_retry_at: dict[tuple[str, str], float] = {}
_last_failure: dict[tuple[str, str], dict] = {}


def live(instance_id: str) -> Optional[dict]:
    return _live.get(instance_id)


def thresholds(inst: dict) -> dict:
    t = (paths.queue_config(inst).get("thresholds") or {}) if inst else {}
    return {
        "backlog_min": int(t.get("backlog_min") or C.BACKLOG_MIN),
        "backlog_sustained_sec": int(t.get("backlog_sustained_sec") or C.BACKLOG_SUSTAINED_SEC),
        "starved_sustained_sec": int(t.get("starved_sustained_sec") or C.STARVED_SUSTAINED_SEC),
    }


# Redis is the live truth for the lists (the main's gauges refresh on an interval and lag a burst);
# the counters exist only on the main (n8n removes completed and failed jobs from Redis).
_PREFER = {"waiting": ("redis", "metrics"), "active": ("redis", "metrics"), "delayed": ("redis",),
           "completed": ("metrics",), "failed": ("metrics",)}


def _pick(samples: dict[str, dict], key: str) -> tuple[Optional[int], str]:
    """The value for `key` from the path that is authoritative for it; the source tag travels with it."""
    for src in _PREFER[key]:
        s = samples.get(src)
        if s and s.get("ok") and s.get(key) is not None:
            return int(s[key]), src
    return None, ""


async def _held(failure: dict) -> dict:
    return dict(failure)


async def sample_instance(inst: dict, force: bool = False) -> dict:
    """Run the three paths for one instance, store, and return the live card.

    A path that failed is skipped until its retry time and reports its last failure; `force` tries all three.
    """
    iid = str(inst["id"])
    mono = time.monotonic()
    calls = {
        "metrics": (paths.sample_metrics, C.SAMPLE_TIMEOUT_SEC + 1),
        "redis": (paths.sample_redis, C.SAMPLE_TIMEOUT_SEC * 2),
        "worker": (paths.sample_workers, C.SAMPLE_TIMEOUT_SEC * 2),
    }
    tried = {src: force or (iid, src) not in _last_failure or mono >= _retry_at.get((iid, src), 0.0)
             for src in C.SOURCES}
    results = await asyncio.gather(
        *(asyncio.wait_for(calls[src][0](inst), calls[src][1]) if tried[src] else _held(_last_failure[(iid, src)])
          for src in C.SOURCES),
        return_exceptions=True,
    )
    ts = int(time.time())
    samples: dict[str, dict] = {}
    for src, res in zip(C.SOURCES, results):
        if isinstance(res, BaseException):
            res = {"source": src, "ts": ts, "ok": False, "error": f"{type(res).__name__}: {res}"[:300]}
        res["ts"] = ts
        samples[src] = res
        if tried[src]:
            if res.get("ok"):
                _retry_at.pop((iid, src), None)
                _last_failure.pop((iid, src), None)
            else:
                _retry_at[(iid, src)] = time.monotonic() + C.PATH_RETRY_SEC
                _last_failure[(iid, src)] = dict(res)
    for src in ("metrics", "redis"):
        await store.insert_queue_sample(iid, samples[src])
    workers = samples["worker"].get("workers") or []
    if workers:
        await store.insert_worker_samples(iid, ts, workers)
    card = build_card(inst, samples, workers, desired=samples["worker"].get("desired"))
    _live[iid] = card
    return card


def build_card(inst: dict, samples: dict[str, dict], workers: list[dict], desired: Optional[int] = None) -> dict:
    waiting, w_src = _pick(samples, "waiting")
    active, a_src = _pick(samples, "active")
    delayed, d_src = _pick(samples, "delayed")
    failed, f_src = _pick(samples, "failed")
    completed, c_src = _pick(samples, "completed")
    ready = sum(1 for w in workers if w.get("role") == "worker" and w.get("ready"))
    listed = sum(1 for w in workers if w.get("role") == "worker")
    # Kubernetes reports what the Deployment asks for; elsewhere the listed members are the desired set.
    desired = max(int(desired), ready) if desired is not None else listed
    return {
        "instance_id": inst["id"],
        "ts": max((s.get("ts") or 0) for s in samples.values()) if samples else int(time.time()),
        "counts": {
            "waiting": {"value": waiting, "source": w_src},
            "active": {"value": active, "source": a_src},
            "delayed": {"value": delayed, "source": d_src},
            "failed": {"value": failed, "source": f_src},
            "completed": {"value": completed, "source": c_src},
        },
        "paths": {src: {"ok": bool(s.get("ok")), "error": s.get("error") or ""} for src, s in samples.items()},
        "redis": (samples.get("redis") or {}).get("redis") or {},
        "workers": workers,
        "workers_ready": ready,
        "workers_desired": desired,
    }


# ── conditions ───────────────────────────────────────────────────────────────


def _holds(rows: list[dict], since: int, pred) -> bool:
    """True when the window has samples reaching back to `since` and every one satisfies pred."""
    if not rows:
        return False
    if rows[0]["ts"] > since + C.TICK_SEC:
        return False
    return all(pred(r) for r in rows)


async def judge(inst: dict, at: Optional[int] = None) -> dict[str, bool]:
    """Evaluate backlog and starved over the stored windows. Returns {condition: holds}."""
    from backend.modules.alerts import findings as alerts

    iid = str(inst["id"])
    th = thresholds(inst)
    at = at or int(time.time())
    out: dict[str, bool] = {}

    rows = await store.window(iid, at - th["backlog_sustained_sec"])
    best = _best_per_tick(rows)
    out["backlog"] = _holds(best, at - th["backlog_sustained_sec"],
                            lambda r: (r.get("waiting") or 0) >= th["backlog_min"])

    s_since = at - th["starved_sustained_sec"]
    srows = [r for r in best if r["ts"] >= s_since]
    ready = await store.workers_ready_since(iid, s_since)
    out["starved"] = bool(ready) and _holds(
        srows, s_since, lambda r: (r.get("waiting") or 0) > 0 and (r.get("active") or 0) == 0)

    name = inst.get("name") or iid
    if out["backlog"]:
        w = best[-1].get("waiting") if best else None
        await alerts.raise_system(
            C.ALERT_KIND, "medium", f"queue|{iid}|backlog", f"{name}: queue backlog",
            f"{w} jobs waiting for {th['backlog_sustained_sec']} s (bar {th['backlog_min']})", instance_id=iid)
    else:
        await alerts.resolve_system(f"queue|{iid}|backlog")
    if out["starved"]:
        w = best[-1].get("waiting") if best else None
        await alerts.raise_system(
            C.ALERT_KIND, "high", f"queue|{iid}|starved", f"{name}: workers not taking jobs",
            f"{w} jobs waiting, none active, workers ready for {th['starved_sustained_sec']} s", instance_id=iid)
    else:
        await alerts.resolve_system(f"queue|{iid}|starved")
    return out


def _best_per_tick(rows: list[dict]) -> list[dict]:
    """One row per tick: redis wins over metrics when both answered (see _PREFER)."""
    by_ts: dict[int, dict] = {}
    for r in rows:
        cur = by_ts.get(r["ts"])
        if cur is None or (cur["source"] == "metrics" and r["source"] == "redis"):
            by_ts[r["ts"]] = r
    return [by_ts[k] for k in sorted(by_ts)]


# ── the loop ─────────────────────────────────────────────────────────────────


def queue_instances() -> list[dict]:
    return [i for i in get_instances() if paths.is_queue_mode(i)]


async def _tick_instance(inst: dict) -> None:
    """Sample, judge and push one instance. Each instance pushes as soon as its own sample is in."""
    try:
        card = await sample_instance(inst)
    except Exception as exc:  # noqa: BLE001 - one instance never stops the others
        logger.info("queue sample for %s failed: %s", inst.get("id"), exc)
        return
    try:
        await judge(inst)
    except Exception:  # noqa: BLE001
        logger.exception("queue judge for %s failed", inst.get("id"))
    try:
        from backend.websocket import manager
        await manager.broadcast("queues:sample", card)
    except Exception:  # noqa: BLE001
        logger.debug("queues broadcast failed", exc_info=True)


async def tick() -> None:
    global _last_prune
    insts = queue_instances()
    if not insts:
        return
    await asyncio.gather(*(_tick_instance(i) for i in insts))
    if time.time() - _last_prune > 3600:
        _last_prune = time.time()
        try:
            await store.prune()
        except Exception:  # noqa: BLE001
            logger.exception("queue sample prune failed")


loop = LeaderLoop("queues-collect", C.LOCK_KEY, C.TICK_SEC, tick)


def start() -> None:
    loop.start()


async def stop() -> None:
    await loop.stop()


def wake() -> None:
    loop.wake()
