"""Scheduled pull of model usage for instances that export no traces.

n8n Cloud cannot export OTLP, so its model calls never reach the receiver. This loop
runs the execution-history backfill for the instances named in AGD_LLM_PULL_INSTANCES
on an interval, reading only executions it has not read before. Read-only on n8n:
GET on the execution list and on single executions. Spec:
docs/specs/2026-11-22-llm-spend-per-instance.md.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

from backend.config import get_instances, settings
from backend.jobs import LeaderLoop

from . import backfill

logger = logging.getLogger(__name__)

LOCK_KEY = 0x4C50554C  # "LPUL"
MIN_INTERVAL_SEC = 60.0

LIST_PAGES = 20            # list pages walked per pass (100 executions each); list calls carry no run-data
WORKFLOW_CACHE_SEC = 900.0  # how long the set of model workflows is trusted

# Last pass per instance id, for the status route. In memory: a restart starts clean.
_last: dict[str, dict] = {}
# instance id -> (monotonic time read, ids of workflows that hold a model node)
_model_workflows: dict[str, tuple[float, set[str]]] = {}


async def model_workflows(inst: dict) -> Optional[set[str]]:
    """Workflows of this instance that hold a model node, cached. None when the list cannot be read."""
    iid = str(inst.get("id") or "")
    hit = _model_workflows.get(iid)
    if hit and time.monotonic() - hit[0] < WORKFLOW_CACHE_SEC:
        return hit[1]
    ids = await backfill.model_workflow_ids(inst)
    if ids is None:
        return hit[1] if hit else None
    _model_workflows[iid] = (time.monotonic(), ids)
    return ids


def selected() -> list[dict]:
    """The configured instances named in AGD_LLM_PULL_INSTANCES, by id or by name (case-insensitive)."""
    wanted = {w.strip().lower() for w in (settings.agd_llm_pull_instances or "").split(",") if w.strip()}
    if not wanted:
        return []
    return [i for i in get_instances()
            if str(i.get("id", "")).lower() in wanted or str(i.get("name", "")).lower() in wanted]


def interval_sec() -> float:
    return max(MIN_INTERVAL_SEC, float(settings.agd_llm_pull_interval_sec or 300))


async def pull_instance(inst: dict, now: Optional[datetime] = None) -> dict:
    """One pass for one instance. Returns the backfill summary plus timing.

    Only executions of workflows that hold a model node are fetched. When the workflow list
    cannot be read the pass fetches nothing and says so, so a failure never turns into a
    fetch of every execution.
    """
    instance_id = str(inst.get("id") or "")
    now = now or datetime.now(timezone.utc)
    since = now - timedelta(days=max(1, int(settings.agd_llm_pull_lookback_days or 7)))
    started = time.monotonic()
    wanted = await model_workflows(inst)
    if wanted is None:
        out = {"errors": 1, "reason": "workflow list not readable", "at": now.isoformat(),
               "seconds": round(time.monotonic() - started, 2)}
        _last[instance_id] = out
        return out
    summary: dict = {"scanned": 0, "backfilled": 0, "spans": 0, "errors": 0}
    if wanted:
        async with backfill.run_lock:
            summary = await backfill.backfill_instance(
                instance_id,
                since=since.isoformat(),
                limit=max(1, int(settings.agd_llm_pull_max_executions or 200)),
                detect_health=False,  # history read for cost must not open "silent failure" findings
                skip_backfilled=True,
                workflow_ids=wanted,
                max_pages=LIST_PAGES,
            )
    out = {**summary, "model_workflows": len(wanted), "at": now.isoformat(),
           "seconds": round(time.monotonic() - started, 2)}
    _last[instance_id] = out
    return out


async def tick() -> None:
    for inst in selected():
        iid = str(inst.get("id") or "")
        try:
            out = await pull_instance(inst)
        except Exception:  # noqa: BLE001 - one instance never stops the others
            logger.exception("llm pull for %s failed", iid)
            continue
        if out.get("backfilled") or out.get("errors"):
            logger.info("llm pull %s: %s", inst.get("name") or iid, out)


def status() -> dict:
    names = {str(i.get("id")): i.get("name") or str(i.get("id")) for i in selected()}
    return {
        "enabled": bool(names),
        "interval_sec": interval_sec(),
        "lookback_days": max(1, int(settings.agd_llm_pull_lookback_days or 7)),
        "max_executions": max(1, int(settings.agd_llm_pull_max_executions or 200)),
        "instances": [{"id": iid, "name": name, "last": _last.get(iid)} for iid, name in names.items()],
    }


loop = LeaderLoop("llm-pull", LOCK_KEY, interval_sec(), tick)


def start() -> None:
    if selected():
        loop.start()


async def stop() -> None:
    await loop.stop()
