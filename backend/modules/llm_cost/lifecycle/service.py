"""Lifecycle cycle: refresh the catalog, scan workflows, add the app's own models, join runtime usage,
build the view, sync alerts."""

from __future__ import annotations

import datetime as dt
import logging
import time
from collections import Counter
from typing import Any, Optional

from backend.modules.llm_cost.lifecycle import app_models, runtime, scan
from backend.modules.llm_cost.lifecycle import catalog as cat
from backend.modules.llm_cost.lifecycle import store as lstore
from backend.modules.llm_cost.lifecycle.keys import is_floating

logger = logging.getLogger(__name__)

CATALOG_EVERY_SEC = 86400
CATALOG_RETRY_SEC = 3600
LIGHT_EVERY_SEC = 600
FEED_STALE_SEC = 72 * 3600
ALERT_PREFIX = "lifecycle|"
ALERT_SEVERITY = {"warn": "low", "error": "medium", "critical": "high"}
LEVEL_ORDER = {"critical": 0, "error": 1, "warn": 2, "info": 3, None: 4}
MAX_ALERT_WORKFLOWS = 10


def _today() -> str:
    return dt.datetime.now(dt.timezone.utc).date().isoformat()


def enabled_sources(settings: dict) -> list[str]:
    picked = settings.get("lifecycle_sources") or list(cat.SOURCES)
    return [s for s in cat.SOURCES if s in picked]


# ── scheduling ─────────────────────────────────────────────────────────────


def due(status: dict, settings: dict, now: float) -> tuple[bool, bool, bool]:
    """(catalog, scan, light) work due. Light = runtime join + alert sync."""
    c = status.get("catalog") or {}
    c_every = CATALOG_EVERY_SEC if c.get("ok") else CATALOG_RETRY_SEC
    catalog_due = now - float(c.get("at") or 0) >= c_every
    s = status.get("scan") or {}
    scan_due = now - float(s.get("at") or 0) >= max(300, int(settings.get("lifecycle_scan_interval_sec") or 21600))
    light_due = now - float(status.get("last_run_at") or 0) >= LIGHT_EVERY_SEC
    return catalog_due, scan_due, light_due


# ── catalog ────────────────────────────────────────────────────────────────


async def refresh_catalog(settings: dict, fetch: bool = True) -> dict:
    """Fetch each enabled feed (last good on failure), merge, write. Returns per-source status."""
    now = int(time.time())
    layers: dict[str, dict] = {}
    sources: dict[str, dict] = {}
    for name in enabled_sources(settings):
        if name == "genai_prices":
            layers[name] = cat.parse_source(name, None)
            sources[name] = {"ok": bool(layers[name]), "at": now, "okAt": now, "count": len(layers[name])}
            continue
        entry: dict[str, Any] = {"ok": False, "at": now}
        payload = None
        if fetch and not cat.fetch_disabled():
            try:
                payload = await cat.fetch_source(name)
                parsed = cat.parse_source(name, payload)
                if not parsed:
                    raise ValueError("feed parsed to zero models")
                await lstore.set_feed(name, payload, now)
                layers[name] = parsed
                entry.update(ok=True, okAt=now, count=len(parsed))
            except Exception as exc:  # keep last good
                entry["error"] = (str(exc) or exc.__class__.__name__)[:300]
                logger.warning("lifecycle feed %s failed (keeping last good): %s", name, entry["error"])
        elif cat.fetch_disabled():
            entry["error"] = "fetch disabled (AGD_LIFECYCLE_DISABLE_FETCH or AGD_OFFLINE)"
        if name not in layers:
            last = await lstore.get_feed(name)
            if last and last.get("payload") is not None:
                layers[name] = cat.parse_source(name, last["payload"])
                entry.update(okAt=last.get("at"), count=len(layers[name]), stale=True)
        sources[name] = entry
    merged = cat.merge(layers, _today())
    if merged:
        await lstore.write_catalog(merged)
    feeds = [s for n, s in sources.items() if n != "genai_prices"]
    ok_ats = [int(s["okAt"]) for s in feeds if s.get("okAt")]
    return {"at": now, "ok": all(s.get("ok") for s in feeds) if feeds else True,
            "okAt": max(ok_ats) if ok_ats else None, "models": len(merged), "sources": sources}


# ── refs ───────────────────────────────────────────────────────────────────


_STATIC_FIELDS = ("workflow_name", "model_raw", "node_names", "node_types", "http_body", "dynamic", "unresolved",
                  "workflow_active")


def rebuild_refs(previous: list[dict], scan_results: Optional[dict[str, list[dict]]], runtime_rows: list[dict],
                 now: int) -> list[dict]:
    """Static part fresh for scanned instances and carried over for the rest; runtime part always fresh."""
    out: dict[tuple, dict] = {}

    def slot(iid: str, wid: str, platform: str, key: str) -> dict:
        return out.setdefault((iid, wid, platform, key), {
            "instance_id": iid, "workflow_id": wid, "platform": platform, "model_key": key, "workflow_name": "",
            "model_raw": "",
            "node_names": [], "node_types": [], "static_seen": False, "runtime_seen": False, "http_body": False,
            "dynamic": False, "unresolved": False, "workflow_active": None, "last_seen_at": now,
            "last_called_at": None, "calls": 0, "tokens_in": 0.0, "tokens_out": 0.0, "cost": None})

    scanned = set(scan_results or {})
    for p in previous:
        if p.get("static_seen") and p["instance_id"] not in scanned:
            s = slot(p["instance_id"], p["workflow_id"], p.get("platform") or "", p["model_key"])
            s.update({f: p.get(f) for f in _STATIC_FIELDS}, static_seen=True, last_seen_at=p.get("last_seen_at") or now)
    for iid, refs in (scan_results or {}).items():
        for r in refs:
            s = slot(iid, r["workflow_id"], r.get("platform") or "", r["model_key"])
            s.update({f: r.get(f) for f in _STATIC_FIELDS}, static_seen=True, last_seen_at=now)
    for r in runtime_rows:
        s = slot(r["instance_id"], r["workflow_id"], r.get("platform") or "", r["model_key"])
        if r.get("node_type") and r["node_type"] not in s["node_types"]:
            s["node_types"] = [*s["node_types"], r["node_type"]]
        s.update(runtime_seen=True, last_called_at=r.get("last_called_at"), calls=int(r.get("calls") or 0),
                 tokens_in=float(r.get("tokens_in") or 0), tokens_out=float(r.get("tokens_out") or 0),
                 cost=r.get("cost"))
        s["workflow_name"] = s["workflow_name"] or r.get("workflow_name") or ""
        s["model_raw"] = s["model_raw"] or r.get("model_raw") or ""
    return list(out.values())


# ── the cycle ──────────────────────────────────────────────────────────────


async def run(settings: dict, catalog: bool = False, do_scan: bool = False) -> dict:
    """One cycle. Every step keeps prior data on failure."""
    from backend.config import get_instances

    now = int(time.time())
    status = await lstore.get_status()
    if catalog:
        try:
            status["catalog"] = await refresh_catalog(settings)
        except Exception as exc:
            logger.exception("lifecycle catalog refresh crashed")
            status["catalog"] = {**(status.get("catalog") or {}), "at": now, "ok": False, "error": str(exc)[:300]}
    scan_results = None
    if do_scan:
        instances = [i for i in get_instances() if i.get("id")]
        scan_results, errors = await scan.scan_all(instances)
        status["scan"] = {"at": now, "instances": len(instances), "scanned": len(scan_results), "errors": errors,
                          "refs": sum(len(v) for v in scan_results.values())}
    # The app's own configured models, read fresh every cycle as static refs under the AGD instance.
    app_refs = app_models.collect()
    status["app_models"] = {"at": now, "refs": len(app_refs)}
    days = max(1, min(90, int(settings.get("lifecycle_runtime_days") or 30)))
    runtime_rows = await runtime.collect(days)
    refs = rebuild_refs(await lstore.load_refs(), {**(scan_results or {}), runtime.AGD_INSTANCE: app_refs},
                        runtime_rows, now)
    await lstore.write_refs(refs)
    status["runtime"] = {"at": now, "rows": len(runtime_rows), "days": days}
    status["last_run_at"] = now
    try:
        v = await build_view(None, settings)
        status["alerts"] = await sync_alerts(v, status, settings)
    except Exception as exc:
        logger.exception("lifecycle alert sync failed")
        status["alerts"] = {"at": now, "error": str(exc)[:300]}
    await lstore.set_status(status)
    try:
        from backend.websocket import manager

        await manager.broadcast("llm_cost:lifecycle", {"at": now})
    except Exception:
        logger.debug("lifecycle broadcast failed", exc_info=True)
    return status


# ── view ───────────────────────────────────────────────────────────────────


def cost_delta(model: str, replacement: Optional[str], tokens_in: float, tokens_out: float) -> Optional[dict]:
    """Replacement minus current, per 1M tokens and over the window. Cache tokens are not repriced."""
    if not model or not replacement:
        return None
    from backend import pricing

    cur, rep = pricing.price_for(model), pricing.price_for(replacement)
    if cur is None or rep is None:
        return None
    d_in, d_out = rep["in"] - cur["in"], rep["out"] - cur["out"]
    out: dict[str, Any] = {"perMillionIn": round(d_in, 4), "perMillionOut": round(d_out, 4), "usd": None,
                           "pct": None, "estimated": True}
    if tokens_in + tokens_out > 0:
        usd = (d_in * tokens_in + d_out * tokens_out) / 1e6
        base = (cur["in"] * tokens_in + cur["out"] * tokens_out) / 1e6
        out["usd"] = round(usd, 4)
        out["pct"] = round(usd / base * 100.0, 1) if base > 0 else None
    return out


def _instance_index() -> dict[str, dict]:
    from backend.config import decrypt_value, get_instances

    out = {}
    for inst in get_instances():
        try:
            url = (decrypt_value(inst.get("url", "")) or "").rstrip("/")
        except Exception:
            url = ""
        out[inst.get("id", "")] = {"name": inst.get("name") or inst.get("id", ""), "url": url}
    return out


def _workflow_entry(r: dict, idx: dict[str, dict]) -> dict:
    inst = idx.get(r["instance_id"]) or {}
    agd = r["instance_id"] == runtime.AGD_INSTANCE
    return {"instanceId": r["instance_id"], "instanceName": "AGD" if agd else inst.get("name") or r["instance_id"],
            "workflowId": r["workflow_id"], "workflowName": r["workflow_name"] or r["workflow_id"] or "(no root span)",
            "active": r["workflow_active"], "static": r["static_seen"], "runtime": r["runtime_seen"],
            "httpBody": r["http_body"], "dynamic": r["dynamic"], "unresolved": r["unresolved"],
            "nodes": r["node_names"], "nodeTypes": r["node_types"], "modelRaw": r["model_raw"],
            "lastCalledAt": r["last_called_at"], "calls": r["calls"], "cost": r["cost"],
            "editorUrl": f"{inst['url']}/workflow/{r['workflow_id']}" if inst.get("url") and r["workflow_id"]
            and not agd else ""}


async def build_view(scope_ids: Optional[list[str]], settings: dict) -> dict:
    today = _today()
    catalog = await lstore.load_catalog()
    overrides = await lstore.load_overrides()
    refs = await lstore.load_refs()
    if scope_ids is not None:
        refs = [r for r in refs if r["instance_id"] in scope_ids]
    idx = _instance_index()
    groups: dict[tuple, list[dict]] = {}
    for r in refs:
        groups.setdefault((r["platform"], r["model_key"]), []).append(r)
    models, untracked = [], []
    for (platform, key), rs in groups.items():
        wfs = [_workflow_entry(r, idx) for r in rs]
        if not key:
            untracked.extend({**w, "reason": "dynamic" if w["dynamic"] else "no model set (node default)"}
                             for w in wfs)
            continue
        raw = Counter(r["model_raw"] for r in rs if r["model_raw"]).most_common(1)
        model_raw = raw[0][0] if raw else key
        cid, match = cat.resolve(platform, model_raw, key, catalog, overrides)
        crow = catalog.get(cid) if cid else None
        ov = overrides.get(key) or (overrides.get(crow["model_key"]) if crow else None)
        row = cat.apply_override(crow, ov, key, today, platform)
        status = row["status"] if row else cat.UNKNOWN
        replacement = cat.replacement_for(row, catalog, overrides, today) if row else None
        tin = sum(r["tokens_in"] for r in rs)
        tout = sum(r["tokens_out"] for r in rs)
        costs = [r["cost"] for r in rs if r["cost"] is not None]
        entry = {
            "id": f"{platform}:{key}", "modelKey": key, "modelRaw": model_raw, "platform": platform,
            "catalogId": cid, "match": match, "status": status,
            "deprecatedOn": (row or {}).get("deprecated_on"), "retiresOn": (row or {}).get("retires_on"),
            "daysLeft": cat.days_until((row or {}).get("retires_on"), today),
            "earliestRetirement": cat.earliest_retirement(row),
            "level": cat.level_for(row, today, settings), "replacement": replacement,
            "replacements": (row or {}).get("replacements") or [], "sourceUrl": (row or {}).get("source_url") or "",
            "sources": (row or {}).get("sources") or {}, "overridden": bool((row or {}).get("overridden")),
            "note": (row or {}).get("note") or "", "floating": is_floating(key) or match == "alias",
            "workflows": sorted(wfs, key=lambda w: (w["instanceName"], w["workflowName"])),
            "workflowCount": len({(w["instanceId"], w["workflowId"]) for w in wfs}),
            "calls": sum(r["calls"] for r in rs), "tokensIn": tin, "tokensOut": tout,
            "cost": round(sum(costs), 6) if costs else None,
            "delta": cost_delta(model_raw, replacement, tin, tout),
        }
        models.append(entry)
        mapped = match == "override"
        if status == cat.UNKNOWN or (not mapped and any(w["unresolved"] for w in wfs)):
            untracked.extend({**w, "modelKey": key, "reason": "deployment name, map it with an override"
                              if w["unresolved"] and not mapped else "not in any lifecycle source"}
                             for w in wfs if status == cat.UNKNOWN or (w["unresolved"] and not mapped))
    models.sort(key=lambda m: (LEVEL_ORDER.get(m["level"], 4), m["daysLeft"] if m["daysLeft"] is not None else 99999,
                               m["modelKey"]))
    counts = Counter(m["status"] for m in models)
    at_risk = {(w["instanceId"], w["workflowId"]) for m in models if m["level"] in ("warn", "error", "critical")
               for w in m["workflows"]}
    return {"today": today, "status": await lstore.get_status(), "catalogSize": len(catalog),
            "summary": {"models": len(models), "deprecated": counts.get(cat.DEPRECATED, 0),
                        "retired": counts.get(cat.RETIRED, 0), "unknown": counts.get(cat.UNKNOWN, 0),
                        "active": counts.get(cat.ACTIVE, 0), "ignored": counts.get(cat.IGNORED, 0),
                        "workflowsAtRisk": len(at_risk), "untracked": len(untracked)},
            "models": models, "untracked": untracked}


# ── alerts ─────────────────────────────────────────────────────────────────


def _alert_text(m: dict) -> tuple[str, str]:
    name = m["modelRaw"]
    if m["status"] == cat.RETIRED:
        title = f"{name} is retired and still referenced"
    else:
        title = f"{name} retires {m['retiresOn']}"
    if m["status"] == cat.RETIRED:
        lines = [f"Retired {m['retiresOn'] or '(date unknown)'}."]
    else:
        lines = [f"{m['daysLeft']} days left." if m["daysLeft"] is not None else "No retirement date yet."]
    for w in m["workflows"][:MAX_ALERT_WORKFLOWS]:
        state = ("active" if w["active"] else "inactive" if w["active"] is False
                 else "configured" if w["static"] else "agent")
        lines.append(f"- {w['instanceName']} / {w['workflowName']} ({state}, {w['calls']} calls in window)")
    if len(m["workflows"]) > MAX_ALERT_WORKFLOWS:
        lines.append(f"- and {len(m['workflows']) - MAX_ALERT_WORKFLOWS} more")
    if m["replacement"]:
        rep = f"Replacement: {m['replacement']}"
        d = m.get("delta") or {}
        if d.get("pct") is not None:
            rep += f" (cost {d['pct']:+.1f}% on window usage, EST)"
        elif d:
            rep += f" (in {d['perMillionIn']:+.2f} / out {d['perMillionOut']:+.2f} USD per 1M, EST)"
        lines.append(rep)
    if m["sourceUrl"]:
        lines.append(f"Source: {m['sourceUrl']}")
    return title[:200], "\n".join(lines)


def desired_alerts(v: dict, status: dict, now: float) -> dict[str, tuple[str, str, str]]:
    out: dict[str, tuple[str, str, str]] = {}
    for m in v["models"]:
        sev = ALERT_SEVERITY.get(m["level"])
        if not sev or not m["workflowCount"] or m["status"] == cat.IGNORED:
            continue
        title, detail = _alert_text(m)
        out[ALERT_PREFIX + m["id"]] = (sev, title, detail)
    ok_at = (status.get("catalog") or {}).get("okAt")
    if (status.get("catalog") or {}).get("at") and (not ok_at or now - float(ok_at) > FEED_STALE_SEC):
        out[ALERT_PREFIX + "feed_stale"] = ("low", "Model lifecycle feeds have not refreshed in 72h",
                                            "Deprecation warnings are based on the last good data.")
    return out


async def sync_alerts(v: dict, status: dict, settings: dict) -> dict:
    """Open, escalate, and resolve lifecycle alerts in the alerts module."""
    from backend import features

    if not settings.get("lifecycle_alerts", True) or not features.enabled("alerts"):
        return {"skipped": True}
    from backend.modules.alerts import findings
    from backend.modules.alerts import store as astore
    from backend.modules.alerts.constants import SEVERITY_ORDER

    now = int(time.time())
    desired = desired_alerts(v, status, now)
    current = {a["dedup_key"]: a for a in await astore.list_open("cost") if a["dedup_key"].startswith(ALERT_PREFIX)}
    raised = escalated = resolved = 0
    for key, (sev, title, detail) in desired.items():
        cur = current.get(key)
        if cur and SEVERITY_ORDER.get(sev, 0) > SEVERITY_ORDER.get(cur["severity"], 0):
            await astore.close_alert(cur["id"], "superseded", now)
            escalated += 1
        elif cur is None:
            raised += 1
        await findings.raise_system("cost", sev, key, title, detail)
    for key in current:
        if key not in desired and await findings.resolve_system(key):
            resolved += 1
    return {"at": now, "open": len(desired), "raised": raised, "escalated": escalated, "resolved": resolved}
