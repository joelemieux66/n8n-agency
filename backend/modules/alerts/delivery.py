"""Announce a transition: route it, render it, enqueue it. Then deliver what is due.

The attempt is counted before the send. Backoff 1 min, 5 min, 30 min, 2 h, 12 h;
the sixth failure is dead. Nothing pulls a retry forward when a receiver comes back.
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import time
from typing import Any, Optional

import httpx

from backend.config import get_instance_by_id, get_workspaces, instance_ids_in
from backend.jobs import LeaderLoop
from backend.modules.alerts import constants as C
from backend.modules.alerts import render, routing, signing, store
from backend.modules.notifications.sinks import discord, slack
from backend.net import guarded_client

logger = logging.getLogger(__name__)

LOCK_KEY = 0x414C5254


def base_url() -> str:
    return (os.environ.get("AGD_PUBLIC_URL") or os.environ.get("AGD_BASE_URL") or "").rstrip("/")


def _instance_name(instance_id: str) -> str:
    inst = get_instance_by_id(instance_id) if instance_id else None
    return (inst or {}).get("name") or instance_id


def _n8n_url(instance_id: str) -> str:
    inst = get_instance_by_id(instance_id) if instance_id else None
    if not inst:
        return ""
    try:
        from backend.config import decrypt_value

        return decrypt_value(inst.get("url", "")) or ""
    except Exception:
        return ""


async def announce(alert: dict, transition: str, at: Optional[int] = None) -> list[int]:
    """Route one transition and write its outbox rows. Returns the row ids written."""
    at = at or int(time.time())
    owners = await store.list_owners(alert["instance_id"], alert["workflow_id"]) if alert.get("workflow_id") else []
    subs = await store.list_subscriptions()
    dests = {d["id"]: d for d in await store.list_destinations()}
    ws_ids = {w["id"]: instance_ids_in(w["id"]) for w in get_workspaces()}
    recipients = routing.recipients_for(alert, transition, owners, subs, dests, ws_ids)
    view = {**alert, "instance_name": _instance_name(alert.get("instance_id") or "")}
    ev = dict(view.get("evidence") or {})
    if view.get("workflow_id"):
        ev.setdefault("n8n_url", _n8n_url(view["instance_id"]))
    view["evidence"] = ev
    written: list[int] = []
    for r in recipients:
        v = {**view, "route": r.route}
        if r.route == "catch_all":
            v["route_note"] = "Routed to the catch-all: nobody owns this workflow."
        payload: dict[str, Any] = {"title": render.title(v, transition), "text": render.text(v, transition, base_url()),
                                   "target": r.target}
        if r.channel == "slack":
            payload["blocks"] = render.slack_blocks(v, transition, base_url())
        if r.channel == "webhook":
            payload["body"] = render.webhook_body(v, transition, "pending", at, base_url())
        rid = await store.enqueue(alert.get("id"), transition, r.route, r.subscription_id, r.kind, r.key, r.channel,
                                  payload, at)
        if rid is not None:
            written.append(rid)
    if written:
        loop.wake()
    return written


# ── sending ──────────────────────────────────────────────────────────────────


class Refused(Exception):
    """Dead without an attempt: retrying cannot change it."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class Failed(Exception):
    pass


class Gone(Exception):
    """The receiver answered 410."""


async def _send_slack(dest: Optional[dict], payload: dict) -> None:
    target = payload.get("target") or ""
    webhook_url = ""
    if dest is not None:
        cfg = dest.get("config") or {}
        target = cfg.get("channel") or target
        webhook_url = cfg.get("webhook_url") or ""
    if webhook_url:
        body = {"text": payload.get("text") or payload.get("title") or ""}
        if payload.get("blocks"):
            body["blocks"] = payload["blocks"]
        _check_egress(webhook_url)
        async with guarded_client(timeout=15, follow_redirects=False) as client:
            r = await client.post(webhook_url, json=body)
        if r.status_code == 410:
            raise Gone()
        if r.status_code >= 300:
            raise Failed(f"Slack webhook answered {r.status_code}")
        return
    if not target:
        raise Refused("destination_unreadable")
    if not (os.environ.get("AGENIUS_SLACK_BOT_TOKEN") or os.environ.get("SLACK_BOT_TOKEN")):
        # The env sink can still post through a per-channel webhook variable.
        pass
    res = await slack.post(target, payload.get("text") or payload.get("title") or "", blocks=payload.get("blocks"))
    if not res.get("ok"):
        detail = res.get("detail")
        if detail == "no-credentials-stub":
            raise Refused("no_channel_credentials")
        raise Failed(f"Slack answered {json.dumps(detail)[:200] if not isinstance(detail, str) else detail[:200]}")


async def _send_discord(dest: dict, payload: dict) -> None:
    cfg = dest.get("config") or {}
    webhook_url = cfg.get("webhook_url") or ""
    text = payload.get("text") or payload.get("title") or ""
    if webhook_url:
        _check_egress(webhook_url)
        async with guarded_client(timeout=15, follow_redirects=False) as client:
            r = await client.post(webhook_url, json={"content": text[:1900]})
        if r.status_code == 410:
            raise Gone()
        if r.status_code >= 300:
            raise Failed(f"Discord webhook answered {r.status_code}")
        return
    res = await discord.post(cfg.get("channel") or "", text)
    if not res.get("ok"):
        if res.get("detail") == "no-webhook-stub" or "stub" in str(res.get("detail", "")):
            raise Refused("no_channel_credentials")
        raise Failed(f"Discord answered {str(res.get('detail'))[:200]}")


def _check_egress(url: str) -> None:
    from backend.net import assert_safe_probe_url

    try:
        assert_safe_probe_url(url)
    except Exception as exc:
        raise Failed(f"egress refused for host {store.host_of(url)}: {type(exc).__name__}") from exc


async def _send_webhook(dest: dict, payload: dict, notification_id: str) -> None:
    cfg = dest.get("config") or {}
    url = cfg.get("url") or ""
    if not url or not cfg.get("secret"):
        raise Refused("destination_unreadable")
    _check_egress(url)
    body_obj = dict(payload.get("body") or {})
    body_obj["id"] = notification_id
    body = json.dumps(body_obj, separators=(",", ":"), default=str).encode()
    hdrs = signing.headers(cfg, notification_id, body)
    try:
        async with guarded_client(timeout=C.WEBHOOK_TIMEOUT_SEC, follow_redirects=False) as client:
            r = await client.post(url, content=body, headers=hdrs)
    except httpx.HTTPError as exc:
        raise Failed(f"The request could not be made ({type(exc).__name__}).") from exc
    if r.status_code == 410:
        raise Gone()
    if not (200 <= r.status_code < 300):
        raise Failed(f"The receiver answered {r.status_code}.")


async def send_row(row: dict, notification_id: str) -> None:
    payload = row.get("payload")
    if not isinstance(payload, dict):
        raise Refused("unreadable_payload")
    if row["recipient_kind"] == "owner":
        await _send_slack(None, payload)
        return
    dest = await store.get_destination(row["recipient_key"], with_config=True)
    if dest is None:
        raise Refused("recipient_gone")
    if not dest.get("enabled", True):
        raise Refused("destination_disabled")
    if not dest.get("readable", True) or dest.get("config") is None:
        raise Refused("destination_unreadable")
    if row["channel"] == "slack":
        await _send_slack(dest, payload)
    elif row["channel"] == "discord":
        await _send_discord(dest, payload)
    elif row["channel"] == "webhook":
        await _send_webhook(dest, payload, notification_id)
    else:
        raise Refused("unreadable_payload")


async def _settle_destination(dest_id: str, state: str) -> None:
    """last_delivery_state is a cache of the rows: ok on a send, dead on a 410, failing after three dead in a row."""
    dest = await store.get_destination(dest_id)
    if dest is None:
        return
    if state == "sent":
        new = "ok"
    elif state == "gone":
        new = "dead"
    else:
        recent = await store.destination_recent_states(dest_id, int(dest["updated_at"]),
                                                       C.DESTINATION_FAILING_AFTER_DEAD)
        new = "failing" if len(recent) >= C.DESTINATION_FAILING_AFTER_DEAD and all(s == "dead" for s in recent) else ""
    if new and new != dest.get("last_delivery_state"):
        await store.update_destination(dest_id, last_delivery_state=new, touch=False)


async def deliver_due(at: Optional[int] = None) -> dict[str, int]:
    at = at or int(time.time())
    out = {"sent": 0, "failed": 0, "dead": 0, "skipped": 0}
    for row in await store.due_rows(at):
        attempt = int(row["attempts"]) + 1
        if attempt > C.DELIVERY_MAX_ATTEMPTS:
            await store.settle(row["id"], row["updated_at"], "dead", "interrupted", at)
            out["dead"] += 1
            continue
        backoff = C.DELIVERY_BACKOFF_SEC[min(attempt - 1, len(C.DELIVERY_BACKOFF_SEC) - 1)]
        if not await store.claim(row["id"], row["updated_at"], at + backoff, at):
            out["skipped"] += 1
            continue
        claimed_at = at
        # A webhook keeps one id across retries so a receiver can dedupe on it.
        notification_id = f"agd_{row['id']}"
        if row["channel"] != "webhook":
            notification_id += f"_{secrets.token_hex(4)}"
        try:
            await send_row(row, notification_id)
        except Refused as exc:
            await store.settle(row["id"], claimed_at, "dead", exc.code, at)
            out["dead"] += 1
            if row["recipient_kind"] == "destination":
                await _settle_destination(row["recipient_key"], "dead")
            continue
        except Gone:
            await store.settle(row["id"], claimed_at, "dead", "receiver_gone", at)
            out["dead"] += 1
            if row["recipient_kind"] == "destination":
                await store.update_destination(row["recipient_key"], enabled=False, touch=False)
                await _settle_destination(row["recipient_key"], "gone")
            continue
        except Failed as exc:
            state = "dead" if attempt >= C.DELIVERY_MAX_ATTEMPTS else "failed"
            await store.settle(row["id"], claimed_at, state, str(exc), at)
            out[state] += 1
            if state == "dead" and row["recipient_kind"] == "destination":
                await _settle_destination(row["recipient_key"], "dead")
            continue
        except Exception as exc:  # a sink bug is a failed attempt, never a crashed loop
            logger.exception("alert delivery raised")
            state = "dead" if attempt >= C.DELIVERY_MAX_ATTEMPTS else "failed"
            await store.settle(row["id"], claimed_at, state, f"{type(exc).__name__}: {exc}", at)
            out[state] += 1
            continue
        await store.settle(row["id"], claimed_at, "sent", "", at)
        out["sent"] += 1
        if row["recipient_kind"] == "destination":
            await _settle_destination(row["recipient_key"], "sent")
    return out


async def send_test(dest: dict) -> dict:
    """Through the delivery path, writing nothing. A receiver's 4xx is sent: false, not an HTTP error."""
    at = int(time.time())
    nid = f"agd_test_{secrets.token_hex(4)}"
    payload = {
        "title": f"Test from n8n Agency: alerts sent to {dest['name']} arrive here",
        "text": f":test_tube: Test from n8n Agency: alerts sent to {dest['name']} arrive here.",
        "body": render.test_body(nid, at, dest["name"]),
    }
    row = {"recipient_kind": "destination", "recipient_key": dest["id"], "channel": dest["type"], "payload": payload}
    try:
        await send_row(row, nid)
    except (Refused, Failed, Gone) as exc:
        code = getattr(exc, "code", None) or str(exc) or type(exc).__name__
        return {"sent": False, "error": code}
    return {"sent": True, "error": None}


async def _tick() -> None:
    from backend import features
    if not features.enabled("alerts"):
        return
    try:
        from backend.modules.alerts import incidents

        await incidents.tick()
    except Exception:
        logger.exception("failure-incident tick failed")
    await deliver_due()
    at = int(time.time())
    if at % 3600 < C.DELIVERY_TICK_SEC * 2:
        await store.sweep_outbox(at)


loop = LeaderLoop("alert-delivery", LOCK_KEY, C.DELIVERY_TICK_SEC, _tick)


def start() -> None:
    loop.start()


async def stop() -> None:
    await loop.stop()
