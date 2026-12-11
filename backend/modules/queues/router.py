"""Workers and queues API: live cards, series, on-demand sampling, thresholds, diagnosis."""

from __future__ import annotations

import time
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from backend import audit
from backend.auth_gate import require_trusted_request
from backend.config import get_instance_by_id, update_instance
from backend.modules.queues import collector, paths, store
from backend.modules.queues import constants as C
from backend.roles import is_install_admin, require_role
from backend.workspaces import current_workspace, in_scope, scope_filter

router = APIRouter(prefix="/api/queues", tags=["queues"])
_READ = [Depends(require_trusted_request), Depends(require_role("viewer"))]
_WRITE = [Depends(require_trusted_request), Depends(require_role("operator"))]


class Thresholds(BaseModel):
    backlog_min: Optional[int] = None
    backlog_sustained_sec: Optional[int] = None
    starved_sustained_sec: Optional[int] = None


class QueueConfig(BaseModel):
    metrics_prefix: Optional[str] = None
    bull_prefix: Optional[str] = None
    redis_host: Optional[str] = None
    redis_port: Optional[int] = None
    thresholds: Optional[Thresholds] = None


def _inst(instance_id: str, workspace: str) -> dict:
    inst = get_instance_by_id(instance_id)
    if inst is None or not in_scope(instance_id, workspace):
        raise HTTPException(404, "instance not found")
    return inst


async def _open_alerts(instance_id: str) -> list[dict]:
    from backend.modules.alerts import store as alerts
    return [a for a in await alerts.list_open(C.ALERT_KIND) if a.get("instance_id") == instance_id]


async def _card(inst: dict) -> dict:
    iid = str(inst["id"])
    card = collector.live(iid)
    if card is None:
        samples = await store.latest(iid)
        workers = await store.latest_workers(iid)
        card = collector.build_card(inst, samples, workers) if samples or workers else {
            "instance_id": iid, "ts": None, "counts": {}, "paths": {}, "redis": {}, "workers": [],
            "workers_ready": 0, "workers_desired": 0}
    t = paths.topology_of(inst)
    return {
        **card,
        "instance_name": inst.get("name") or iid,
        "runtime": inst.get("runtime") or "external",
        "topology_summary": t.summary(),
        "desired_workers": t.workers,
        "worker_concurrency": t.worker_concurrency,
        "licensed_workers_view": bool(((inst.get("capabilities") or {}).get("licensed"))),
        "n8n_url": inst.get("url") or "",
        "thresholds": collector.thresholds(inst),
        "config": {k: v for k, v in paths.queue_config(inst).items() if k != "thresholds"},
        "alerts": await _open_alerts(iid),
    }


@router.get("/instances", dependencies=_READ)
async def list_instances(workspace: str = Depends(current_workspace)):
    scope = scope_filter(workspace)
    insts = [i for i in collector.queue_instances() if scope is None or i["id"] in scope]
    return {"instances": [await _card(i) for i in insts], "tick_sec": C.TICK_SEC}


@router.get("/instances/{instance_id}", dependencies=_READ)
async def get_instance(instance_id: str, workspace: str = Depends(current_workspace)):
    inst = _inst(instance_id, workspace)
    if not paths.is_queue_mode(inst):
        return {"instance_id": instance_id, "queue_mode": False, "topology_summary": paths.topology_of(inst).summary()}
    return {"queue_mode": True, **(await _card(inst))}


@router.get("/instances/{instance_id}/series", dependencies=_READ)
async def get_series(instance_id: str, hours: float = 24, source: str = "",
                     workspace: str = Depends(current_workspace)):
    _inst(instance_id, workspace)
    hours = max(0.05, min(hours, 24 * 7))
    since = int(time.time() - hours * 3600)
    return {"since": since, "points": await store.series(instance_id, since, source),
            "workers": await store.worker_series(instance_id, since)}


@router.post("/instances/{instance_id}/sample", dependencies=_WRITE)
async def sample_now(instance_id: str, workspace: str = Depends(current_workspace)):
    inst = _inst(instance_id, workspace)
    if not paths.is_queue_mode(inst):
        raise HTTPException(400, "instance is not in queue mode")
    card = await collector.sample_instance(inst, force=True)
    conditions = await collector.judge(inst)
    return {**(await _card(inst)), "conditions": conditions, "sampled": card["ts"]}


@router.put("/instances/{instance_id}/config", dependencies=_WRITE)
async def put_config(instance_id: str, body: QueueConfig, request: Request,
                     workspace: str = Depends(current_workspace)):
    inst = _inst(instance_id, workspace)
    current = paths.queue_config(inst)
    patch = body.model_dump(exclude_none=True)
    cleared = {k for k in body.model_fields_set if getattr(body, k) in (None, "")}
    if "thresholds" in patch:
        th = {**(current.get("thresholds") or {}), **{k: v for k, v in patch["thresholds"].items() if v is not None}}
        for k, v in th.items():
            if int(v) <= 0:
                raise HTTPException(400, f"{k} must be positive")
        patch["thresholds"] = th
    merged = {**current, **patch}
    merged = {k: v for k, v in merged.items() if v not in ("", None) and k not in cleared}
    # The stored Redis password follows the override only when an installation administrator chose the target.
    target = (merged.get("redis_host"), merged.get("redis_port"))
    if target != (current.get("redis_host"), current.get("redis_port")) or not target[0]:
        merged.pop(paths.REDIS_OVERRIDE_APPROVED, None)
    if target[0] and {"redis_host", "redis_port"} & body.model_fields_set and is_install_admin(request):
        merged[paths.REDIS_OVERRIDE_APPROVED] = True
    update_instance(instance_id, {"queue": merged})
    audit.record("queues.config", instance_id=instance_id, keys=sorted(set(patch) | cleared))
    return {"ok": True, "config": merged}


@router.get("/instances/{instance_id}/diagnose", dependencies=_READ)
async def diagnose(instance_id: str, workspace: str = Depends(current_workspace)):
    """Which path answers and the exact fix for each that does not."""
    inst = _inst(instance_id, workspace)
    t = paths.topology_of(inst)
    if t.mode != "queue":
        return {"queue_mode": False, "paths": {}}
    card = collector.live(instance_id) or collector.build_card(inst, await store.latest(instance_id),
                                                               await store.latest_workers(instance_id))
    out = {}
    for src in C.SOURCES:
        p = (card.get("paths") or {}).get(src) or {"ok": False, "error": "no sample yet"}
        out[src] = {**p, "fix": _fix(src, p.get("error") or "", inst)}
    target, reason = await paths.redis_target(inst)
    out["redis"]["target"] = {k: v for k, v in (target or {}).items() if k != "password"} if target else reason
    return {"queue_mode": True, "paths": out, "thresholds": collector.thresholds(inst)}


def _fix(src: str, error: str, inst: dict) -> str:
    if not error:
        return ""
    runtime = inst.get("runtime") or "external"
    if src == "metrics":
        if "not enabled" in error:
            return ("Set N8N_METRICS=true and N8N_METRICS_INCLUDE_QUEUE_METRICS=true on the main process. "
                    "Managed bundles and releases get both on their next redeploy.")
        return "The main's /metrics endpoint did not answer over the instance URL."
    if src == "redis":
        if paths.PASSWORD_WITHHELD in error:
            return ("The Redis host override was not saved by an installation administrator, so the stored "
                    "password is not sent to it. An installation administrator saves the override again to allow it.")
        if "redis_host" in error or "port-forward" in error:
            return "Set queue.redis_host (and redis_port) to a Redis this dashboard can reach, read-only."
        if "no running redis" in error:
            return "The bundle has no running Redis container."
        return ("Redis refused or timed out. Check the password reference, the TLS flag and that this "
                "dashboard shares the network. A dashboard whose database host is `postgres` or `redis` "
                "cannot join a bundle network; give its own database a unique hostname.")
    if src == "worker":
        if runtime == "kubernetes":
            return ("Worker pods are read through the registered cluster. Check that the instance carries its "
                    "cluster, namespace and release, and that the cluster's kubeconfig can list pods there.")
        if runtime == "external":
            return "Register the instance with its bundle or compose project so worker containers can be probed."
        return "Worker health ports (QUEUE_HEALTH_CHECK_PORT 5678) must be reachable from this dashboard's network."
    return ""
