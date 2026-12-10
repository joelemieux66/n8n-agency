"""Runtime refs: models n8n spans, LangGraph runs, and agent sessions actually called."""

from __future__ import annotations

import datetime as dt
import json
import logging
import time

from backend.database import get_db
from backend.modules.llm_cost.attributed import _exists
from backend.modules.llm_cost.lifecycle.keys import lifecycle_key, runtime_platform

logger = logging.getLogger(__name__)

AGD_INSTANCE = "agd"
MAX_SESSION_ROWS = 5000
_NODE_TYPE_RE = r'"n8n\.node\.type"\s*:\s*"([^"]+)"'
_PROVIDER_RE = r'"gen_ai\.(?:provider\.name|system)"\s*:\s*"([^"]+)"'
_SERVICE_RE = r'"resource\.service\.name"\s*:\s*"([^"]+)"'


def _epoch(text: str) -> int | None:
    try:
        d = dt.datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    return int(d.timestamp())


def _row(instance_id: str, workflow_id: str, workflow_name: str, model: str, last: int | None, calls: int,
         tin: float, tout: float, cost: float | None, node_type: str = "", provider: str = "") -> dict:
    return {"instance_id": instance_id, "workflow_id": workflow_id, "workflow_name": workflow_name,
            "model_raw": model, "model_key": lifecycle_key(model),
            "platform": runtime_platform(model, node_type, provider),
            "node_type": node_type, "last_called_at": last, "calls": calls,
            "tokens_in": tin, "tokens_out": tout, "cost": cost}


def _service_id(service: str | None) -> str:
    """Workflow id for a service span no workflow claimed."""
    return f"service:{service}" if service else ""


async def otel(days: int) -> list[dict]:
    db = await get_db()
    if not await _exists(db, "otel_spans"):
        return []
    since_ns = int((time.time() - int(days) * 86400) * 1_000_000_000)
    sql = (
        "WITH roots AS ("
        "  SELECT DISTINCT ON (trace_id) trace_id, instance_id, workflow_id, workflow_name"
        "  FROM otel_spans WHERE name = 'workflow.execute' AND start_ns >= ?"
        "  ORDER BY trace_id, start_ns"
        ") "
        "SELECT COALESCE(NULLIF(r.instance_id, ''), s.instance_id, '') AS instance_id,"
        "  COALESCE(NULLIF(r.workflow_id, ''), s.workflow_id, '') AS workflow_id,"
        "  MAX(COALESCE(NULLIF(r.workflow_name, ''), s.workflow_name, '')) AS workflow_name,"
        f"  s.model AS model, substring(s.attributes_json from '{_NODE_TYPE_RE}') AS node_type,"
        f"  substring(s.attributes_json from '{_PROVIDER_RE}') AS provider,"
        f"  MAX(substring(s.attributes_json from '{_SERVICE_RE}')) AS service,"
        "  MAX(s.start_ns) AS last_ns, COUNT(*) AS calls,"
        "  SUM(COALESCE(s.tokens_in, 0)) AS tokens_in, SUM(COALESCE(s.tokens_out, 0)) AS tokens_out,"
        "  SUM(s.cost_usd) AS cost "
        "FROM otel_spans s LEFT JOIN roots r ON r.trace_id = s.trace_id "
        "WHERE s.start_ns >= ? AND s.model IS NOT NULL AND s.model <> '' "
        "GROUP BY 1, 2, 4, 5, 6"
    )
    try:
        rows = await db.fetch(sql, (since_ns, since_ns))
    except Exception as exc:
        logger.warning("lifecycle otel refs query failed: %s", exc)
        return []
    return [_row(r["instance_id"], r["workflow_id"] or _service_id(r["service"]),
                 r["workflow_name"] if r["workflow_id"] else (r["workflow_name"] or r["service"] or ""), r["model"],
                 int(r["last_ns"] // 1_000_000_000) if r["last_ns"] else None, int(r["calls"] or 0),
                 float(r["tokens_in"] or 0), float(r["tokens_out"] or 0),
                 float(r["cost"]) if r["cost"] is not None else None, r["node_type"] or "", r["provider"] or "")
            for r in rows]


async def langgraph(days: int) -> list[dict]:
    db = await get_db()
    if not await _exists(db, "langgraph_runs"):
        return []
    cutoff = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=int(days))).strftime("%Y-%m-%d %H:%M:%S")
    try:
        rows = await db.fetch(
            "SELECT agent_id, model, MAX(created_at) AS last_at, COUNT(*) AS runs, SUM(total_cost) AS cost"
            " FROM langgraph_runs WHERE created_at >= ? AND COALESCE(model, '') <> '' GROUP BY 1, 2", (cutoff,))
    except Exception as exc:
        logger.warning("lifecycle langgraph refs query failed: %s", exc)
        return []
    return [_row(AGD_INSTANCE, f"agent:{r['agent_id']}", str(r["agent_id"]), r["model"], _epoch(r["last_at"]),
                 int(r["runs"] or 0), 0.0, 0.0, float(r["cost"]) if r["cost"] else None) for r in rows]


async def agent_sessions(days: int) -> list[dict]:
    db = await get_db()
    if not await _exists(db, "agent_runs"):
        return []
    cutoff = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=int(days))).strftime("%Y-%m-%d %H:%M:%S")
    try:
        rows = await db.fetch(
            "SELECT subagent_type, token_usage, started_at FROM agent_runs WHERE started_at >= ? AND token_usage <> ''"
            " ORDER BY started_at DESC LIMIT ?", (cutoff, MAX_SESSION_ROWS))
    except Exception as exc:
        logger.warning("lifecycle agent_runs refs query failed: %s", exc)
        return []
    grouped: dict[tuple, dict] = {}
    for r in rows:
        try:
            usage = json.loads(r["token_usage"] or "{}")
        except (TypeError, ValueError):
            continue
        if not isinstance(usage, dict):
            continue
        inner = usage.get("usage") if isinstance(usage.get("usage"), dict) else usage
        model = str(usage.get("model") or inner.get("model") or "")
        if not model:
            continue
        agent = r["subagent_type"] or "agent"
        g = grouped.setdefault((agent, model), {"last": None, "calls": 0, "tin": 0.0, "tout": 0.0})
        g["calls"] += 1
        g["tin"] += float(inner.get("input_tokens") or 0)
        g["tout"] += float(inner.get("output_tokens") or 0)
        at = _epoch(r["started_at"])
        if at and (g["last"] is None or at > g["last"]):
            g["last"] = at
    return [_row(AGD_INSTANCE, f"session:{agent}", f"Agent session: {agent}", model, g["last"], g["calls"],
                 g["tin"], g["tout"], None) for (agent, model), g in grouped.items()]


async def collect(days: int) -> list[dict]:
    """All runtime refs, one row per (instance, workflow, platform, model_key)."""
    merged: dict[tuple, dict] = {}
    for row in (await otel(days)) + (await langgraph(days)) + (await agent_sessions(days)):
        if not row["model_key"] or row["platform"] == "local":
            continue
        k = (row["instance_id"], row["workflow_id"], row["platform"], row["model_key"])
        cur = merged.get(k)
        if cur is None:
            merged[k] = row
            continue
        cur["calls"] += row["calls"]
        cur["tokens_in"] += row["tokens_in"]
        cur["tokens_out"] += row["tokens_out"]
        if row["cost"] is not None:
            cur["cost"] = (cur["cost"] or 0.0) + row["cost"]
        if row["last_called_at"] and (not cur["last_called_at"] or row["last_called_at"] > cur["last_called_at"]):
            cur["last_called_at"] = row["last_called_at"]
        cur["workflow_name"] = cur["workflow_name"] or row["workflow_name"]
    return list(merged.values())
