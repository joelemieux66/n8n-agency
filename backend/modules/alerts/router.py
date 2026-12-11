"""Alerts API: per-workflow settings, acknowledge and snooze, owners, destinations, the catch-all, watches, the log."""

from __future__ import annotations

import time
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from backend import audit
from backend.auth_gate import require_trusted_request
from backend.config import get_active_instance_id, get_instance_by_id
from backend.modules.alerts import constants as C
from backend.modules.alerts import delivery, incidents, signing, store
from backend.roles import require_install_org, require_role
from backend.workspaces import current_workspace, in_scope, scope_filter, workspace_visible

router = APIRouter(prefix="/api/alerts", tags=["alerts"])
_READ = [Depends(require_trusted_request), Depends(require_role("viewer"))]
_WRITE = [Depends(require_trusted_request), Depends(require_role("operator"))]
_ADMIN = [Depends(require_trusted_request), Depends(require_role("admin"))]
# Destinations, subscriptions and the catch-all carry no org and routing reads them for every org's alerts,
# so only the install's own organization sees or changes them.
_INSTALL_READ = [Depends(require_trusted_request), Depends(require_install_org("viewer"))]
_INSTALL_ADMIN = [Depends(require_trusted_request), Depends(require_install_org("admin"))]


class SettingsBody(BaseModel):
    failure_alerts: bool


class SnoozeBody(BaseModel):
    duration_sec: int


class OwnerBody(BaseModel):
    role: str = "primary"
    name: str
    email: str = ""
    slack_user_id: str = ""


class DestinationBody(BaseModel):
    type: str
    name: str
    channel: str = ""          # slack channel or user id, discord channel label
    webhook_url: str = ""      # slack/discord incoming webhook
    url: str = ""              # signed webhook receiver
    enabled: Optional[bool] = None


class CatchAllBody(BaseModel):
    destination_ids: list[str]
    min_severity: str = "low"


class SubscriptionBody(BaseModel):
    destination_id: str
    scope_type: str
    scope_id: str = ""
    kinds: str = ",".join(C.KINDS)
    min_severity: str = "low"
    recoveries: bool = True
    frequency: str = "immediate"


def _wf_in_scope(instance_id: str, workspace: str) -> str:
    """Resolves 'active' to the active instance; 404 when unknown or out of scope."""
    if instance_id == "active":
        instance_id = get_active_instance_id() or ""
    if not get_instance_by_id(instance_id) or not in_scope(instance_id, workspace):
        raise HTTPException(status_code=404, detail="Instance not found in workspace")
    return instance_id


# ── per-workflow settings, open alerts, acknowledge, snooze ──────────────────


@router.get("/workflows/{instance_id}/{workflow_id}/settings", dependencies=_READ)
async def get_settings(instance_id: str, workflow_id: str, workspace: str = Depends(current_workspace)):
    instance_id = _wf_in_scope(instance_id, workspace)
    inst = get_instance_by_id(instance_id) or {}
    source = inst.get("event_source") or "poll"
    return {"failure_alerts": await store.failure_alerts_enabled(instance_id, workflow_id), "event_source": source,
            "unavailable_reason": None}


@router.put("/workflows/{instance_id}/{workflow_id}/settings", dependencies=_WRITE)
async def put_settings(instance_id: str, workflow_id: str, body: SettingsBody,
                       workspace: str = Depends(current_workspace)):
    instance_id = _wf_in_scope(instance_id, workspace)
    await store.set_failure_alerts(instance_id, workflow_id, body.failure_alerts)
    closed = 0
    if not body.failure_alerts:
        at = int(time.time())
        for a in await store.list_for_workflow(instance_id, workflow_id):
            if a["kind"] == "failure":
                await store.close_alert(a["id"], "disabled", at)
                closed += 1
    audit.record("alerts.settings", instance_id=instance_id, workflow_id=workflow_id,
                 failure_alerts=body.failure_alerts)
    return {"failure_alerts": body.failure_alerts, "closed": closed}


@router.get("/workflows/{instance_id}/{workflow_id}/open", dependencies=_READ)
async def open_alerts(instance_id: str, workflow_id: str, workspace: str = Depends(current_workspace)):
    instance_id = _wf_in_scope(instance_id, workspace)
    alerts = await store.list_for_workflow(instance_id, workflow_id)
    now = int(time.time())
    for a in alerts:
        if a.get("snoozed_until") and int(a["snoozed_until"]) <= now:
            a["snoozed_until"] = None
    return {"alerts": alerts, "owners": await store.list_owners(instance_id, workflow_id)}


@router.get("", dependencies=_READ)
async def list_alerts(kind: str = "", state: str = "open", limit: int = 100,
                      workspace: str = Depends(current_workspace)):
    return {"alerts": await store.list_alerts(scope_filter(workspace), kind=kind, state=state, limit=limit)}


@router.post("/{alert_id}/acknowledge", dependencies=_WRITE)
async def acknowledge(alert_id: int, workspace: str = Depends(current_workspace)):
    a = await store.get_alert(alert_id)
    if not a or (a["instance_id"] and not in_scope(a["instance_id"], workspace)):
        raise HTTPException(status_code=404, detail="Alert not found")
    if a["state"] == "closed":
        raise HTTPException(status_code=409, detail="Alert is closed")
    if a.get("acknowledged_by"):
        return {"acknowledged_by": a["acknowledged_by"], "acknowledged_at": a["acknowledged_at"], "first": False}
    by = audit.actor() or "operator"
    at = int(time.time())
    await store.update_alert(alert_id, state="acknowledged", acknowledged_by=by, acknowledged_at=at)
    audit.record("alerts.acknowledge", alert_id=alert_id)
    return {"acknowledged_by": by, "acknowledged_at": at, "first": True}


@router.post("/{alert_id}/snooze", dependencies=_WRITE)
async def snooze(alert_id: int, body: SnoozeBody, workspace: str = Depends(current_workspace)):
    a = await store.get_alert(alert_id)
    if not a or (a["instance_id"] and not in_scope(a["instance_id"], workspace)):
        raise HTTPException(status_code=404, detail="Alert not found")
    if a["kind"] != "failure":
        raise HTTPException(status_code=409, detail="Only failure incidents can be snoozed")
    if body.duration_sec not in C.SNOOZE_DURATIONS_SEC:
        raise HTTPException(status_code=400, detail=f"duration_sec must be one of {list(C.SNOOZE_DURATIONS_SEC)}")
    until = await incidents.snooze(a, body.duration_sec)
    audit.record("alerts.snooze", alert_id=alert_id, until=until)
    return {"snoozed_until": until}


# ── owners ───────────────────────────────────────────────────────────────────


@router.get("/workflows/{instance_id}/{workflow_id}/owners", dependencies=_READ)
async def owners(instance_id: str, workflow_id: str, workspace: str = Depends(current_workspace)):
    instance_id = _wf_in_scope(instance_id, workspace)
    return {"owners": await store.list_owners(instance_id, workflow_id)}


@router.post("/workflows/{instance_id}/{workflow_id}/owners", dependencies=_WRITE)
async def add_owner(instance_id: str, workflow_id: str, body: OwnerBody, workspace: str = Depends(current_workspace)):
    instance_id = _wf_in_scope(instance_id, workspace)
    if body.role not in ("primary", "backup"):
        raise HTTPException(status_code=400, detail="role must be primary or backup")
    if not body.name.strip():
        raise HTTPException(status_code=400, detail="name is required")
    row = await store.add_owner(instance_id, workflow_id, body.role, body.name.strip(), body.email.strip(),
                                body.slack_user_id.strip(), audit.actor() or "")
    audit.record("alerts.owner.add", instance_id=instance_id, workflow_id=workflow_id, role=body.role)
    return row


@router.delete("/owners/{owner_id}", dependencies=_WRITE)
async def delete_owner(owner_id: int, workspace: str = Depends(current_workspace)):
    owner = await store.get_owner(owner_id)
    if owner is None:
        return {"removed": False}
    _wf_in_scope(owner["instance_id"], workspace)
    return {"removed": await store.delete_owner(owner_id)}


# ── destinations ─────────────────────────────────────────────────────────────


def _public(dest: dict) -> dict:
    d = {k: v for k, v in dest.items() if k != "config"}
    cfg = dest.get("config") or {}
    d["channel"] = cfg.get("channel", "") if isinstance(cfg, dict) else ""
    d["has_webhook_url"] = bool(isinstance(cfg, dict) and cfg.get("webhook_url"))
    d["on_catch_all"] = False
    return d


async def _with_catch_all(dests: list[dict]) -> list[dict]:
    on = set(await store.catch_all_destination_ids())
    out = []
    for d in dests:
        p = _public(d)
        p["on_catch_all"] = d["id"] in on
        out.append(p)
    return out


@router.get("/destinations", dependencies=_INSTALL_READ)
async def list_destinations():
    return {"destinations": await _with_catch_all(await store.list_destinations(with_config=True)),
            "types": list(C.DESTINATION_TYPES)}


def _egress_ok(url: str) -> None:
    from backend.net import assert_safe_probe_url

    try:
        assert_safe_probe_url(url)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"Egress to {store.host_of(url)} is refused: {type(exc).__name__}")


def _webhook_url_ok(url: str) -> None:
    """A Slack or Discord incoming webhook: https, to an address the egress guard allows (never cloud metadata or
    an internal service), on create and on every update."""
    if not url.startswith("https://"):
        raise HTTPException(status_code=400, detail="webhook_url must be https")
    _egress_ok(url)


@router.post("/destinations", dependencies=_INSTALL_ADMIN)
async def create_destination(body: DestinationBody):
    if body.type not in C.DESTINATION_TYPES:
        raise HTTPException(status_code=400, detail=f"type must be one of {', '.join(C.DESTINATION_TYPES)}")
    if not body.name.strip():
        raise HTTPException(status_code=400, detail="name is required")
    config: dict = {}
    secret = None
    if body.type == "webhook":
        if not body.url.startswith(("http://", "https://")):
            raise HTTPException(status_code=400, detail="url must be http(s)")
        _egress_ok(body.url)
        secret = signing.new_secret()
        config = {"url": body.url, "secret": secret}
    else:
        if body.webhook_url:
            _webhook_url_ok(body.webhook_url)
            config["webhook_url"] = body.webhook_url
        if body.channel:
            config["channel"] = body.channel
        if not config:
            raise HTTPException(status_code=400, detail="Give a channel (bot token in env) or an incoming webhook URL")
    dest = await store.create_destination(body.type, body.name.strip(), config)
    audit.record("alerts.destination.create", destination_id=dest["id"], type=body.type)
    out = _public({**dest, "config": config})
    if secret:
        out["secret"] = secret
    return out


@router.put("/destinations/{dest_id}", dependencies=_INSTALL_ADMIN)
async def update_destination(dest_id: str, body: DestinationBody):
    dest = await store.get_destination(dest_id, with_config=True)
    if not dest:
        raise HTTPException(status_code=404, detail="Destination not found")
    config = dict(dest.get("config") or {}) if dest.get("readable") else None
    new_config = None
    if dest["type"] == "webhook" and body.url:
        if config is None:
            raise HTTPException(status_code=409, detail="Destination config is unreadable; delete and recreate it")
        _egress_ok(body.url)
        new_config = {**config, "url": body.url}
    elif dest["type"] != "webhook" and (body.webhook_url or body.channel):
        new_config = {**(config or {})}
        if body.webhook_url:
            _webhook_url_ok(body.webhook_url)
            new_config["webhook_url"] = body.webhook_url
        if body.channel:
            new_config["channel"] = body.channel
    updated = await store.update_destination(dest_id, name=body.name.strip() or None, enabled=body.enabled,
                                             config=new_config, last_delivery_state="" if new_config else None)
    if new_config is None and body.enabled and dest.get("last_delivery_state") == "dead":
        await store.update_destination(dest_id, last_delivery_state="", touch=False)
    audit.record("alerts.destination.update", destination_id=dest_id)
    return _public({**updated, "config": new_config or config or {}})


@router.post("/destinations/{dest_id}/rotate", dependencies=_INSTALL_ADMIN)
async def rotate(dest_id: str):
    dest = await store.get_destination(dest_id, with_config=True)
    if not dest:
        raise HTTPException(status_code=404, detail="Destination not found")
    if dest["type"] != "webhook":
        raise HTTPException(status_code=409, detail="Only signed webhooks have a secret")
    cfg = dest.get("config")
    if not dest.get("readable") or not cfg:
        raise HTTPException(status_code=409, detail="Destination config is unreadable")
    secret = signing.new_secret()
    new_cfg = {**cfg, "secret": secret, "secret_previous": cfg.get("secret"),
               "secret_previous_until": int(time.time()) + C.WEBHOOK_SECRET_ROTATION_WINDOW_SEC}
    await store.update_destination(dest_id, config=new_cfg)
    audit.record("alerts.destination.rotate", destination_id=dest_id)
    return {"secret": secret, "previous_valid_until": new_cfg["secret_previous_until"]}


@router.post("/destinations/{dest_id}/test", dependencies=_INSTALL_ADMIN)
async def test_destination(dest_id: str):
    dest = await store.get_destination(dest_id, with_config=True)
    if not dest:
        raise HTTPException(status_code=404, detail="Destination not found")
    return {"test": await delivery.send_test(dest)}


@router.delete("/destinations/{dest_id}", dependencies=_INSTALL_ADMIN)
async def delete_destination(dest_id: str):
    removed = await store.delete_destination(dest_id)
    audit.record("alerts.destination.delete", destination_id=dest_id)
    return {"removed": removed}


# ── catch-all and watches ────────────────────────────────────────────────────


@router.get("/catch-all", dependencies=_INSTALL_READ)
async def get_catch_all():
    ids = await store.catch_all_destination_ids()
    return {"destination_ids": ids, "on": bool(ids)}


@router.put("/catch-all", dependencies=_INSTALL_ADMIN)
async def put_catch_all(body: CatchAllBody):
    for did in body.destination_ids:
        if not await store.get_destination(did):
            raise HTTPException(status_code=400, detail=f"Unknown destination {did}")
    if body.min_severity not in C.SEVERITIES:
        raise HTTPException(status_code=400, detail="min_severity must be low, medium or high")
    ids = await store.set_catch_all(body.destination_ids, body.min_severity)
    audit.record("alerts.catch_all", destinations=len(ids))
    return {"destination_ids": ids, "on": bool(ids)}


@router.get("/subscriptions", dependencies=_INSTALL_READ)
async def list_subscriptions():
    subs = [s for s in await store.list_subscriptions() if s.get("scope_filter") != "unowned"]
    return {"subscriptions": subs}


@router.post("/subscriptions", dependencies=_INSTALL_ADMIN)
async def create_subscription(body: SubscriptionBody):
    if body.scope_type not in ("workflow", "instance", "workspace", "fleet"):
        raise HTTPException(status_code=400, detail="scope_type must be workflow, instance, workspace or fleet")
    if body.scope_type == "instance" and not get_instance_by_id(body.scope_id):
        raise HTTPException(status_code=404, detail="Unknown instance")
    if body.scope_type == "workspace" and not workspace_visible(body.scope_id):
        raise HTTPException(status_code=404, detail="Unknown workspace")
    if body.scope_type == "workflow" and ":" not in body.scope_id:
        raise HTTPException(status_code=400, detail="workflow scope_id is instance_id:workflow_id")
    if not await store.get_destination(body.destination_id):
        raise HTTPException(status_code=404, detail="Unknown destination")
    if body.frequency not in C.FREQUENCIES:
        raise HTTPException(status_code=400, detail="Only immediate delivery is available; digests are not built yet")
    kinds = ",".join(k for k in body.kinds.split(",") if k.strip() in C.KINDS) or ",".join(C.KINDS)
    return await store.create_subscription(body.destination_id, body.scope_type, body.scope_id, kinds,
                                           body.min_severity, body.recoveries, body.frequency)


@router.delete("/subscriptions/{sub_id}", dependencies=_INSTALL_ADMIN)
async def delete_subscription(sub_id: int):
    return {"removed": await store.delete_subscription(sub_id)}


# ── the log ──────────────────────────────────────────────────────────────────


@router.get("/log", dependencies=_ADMIN)
async def log(filter: str = "not_sent", page: int = 1, workspace: str = Depends(current_workspace)):
    if filter not in ("not_sent", "retrying", "sent", "all"):
        raise HTTPException(status_code=400, detail="filter must be not_sent, retrying, sent or all")
    return await store.log_page(filter, max(1, page), scope_filter(workspace))


@router.post("/deliver", dependencies=_INSTALL_ADMIN)
async def deliver_now():
    """Run one delivery pass in this process; the leader tick does this on its own."""
    return await delivery.deliver_due()
