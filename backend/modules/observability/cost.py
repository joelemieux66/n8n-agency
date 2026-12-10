"""Cost enrichment: pull LLM token usage from n8n run-data and price it.

For traces whose spans carry no usage (older n8n, traces rebuilt from execution
history). The usage lives in the execution run-data at
``data.ai_languageModel[0][0].json.tokenUsage`` on each AI language-model node
(one run -> one node.execute span), or ``tokenUsageEstimate`` when the provider
returned none. This fetches the execution through its own instance's credentials,
prices each run via the price book, and writes per-span cost. Idempotent and
best-effort: an already-priced trace is skipped.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

from backend import pricing
from backend.modules.n8n_proxy import client as n8n_client

from . import storage

logger = logging.getLogger(__name__)


# n8n node types whose backing model is always local (no metered API, $0 cost).
_LOCAL_NODE_TYPES = frozenset({
    "@n8n/n8n-nodes-langchain.lmChatOllama",
    "@n8n/n8n-nodes-langchain.lmOllama",
})


def _is_local_node(node_spans: list[dict]) -> bool:
    """True if the node's spans identify an always-local AI node (e.g. Ollama)."""
    for s in node_spans:
        nt = (s.get("attributes") or {}).get("n8n.node.type")
        if nt in _LOCAL_NODE_TYPES:
            return True
    return False


def _model_for(run: dict) -> str:
    """Model name for one run: the request options, else the name the provider answered with."""
    for path in ("inputOverride", "data"):
        try:
            model = run[path]["ai_languageModel"][0][0]["json"]["options"]["model"]
        except Exception:
            continue
        if model:
            return str(model)
    try:
        gen = run["data"]["ai_languageModel"][0][0]["json"]["response"]["generations"][0][0]
        return str((gen.get("generationInfo") or {}).get("model_name") or "")
    except Exception:
        return ""


SOURCE_REPORTED = "n8n-rundata"
# n8n's own count when the provider returned no usage. It reads 0 output tokens on a turn that
# returned a tool call and no text, so it undercounts agents.
SOURCE_ESTIMATED = "n8n-rundata-estimate"


def _token_usage(run: dict):
    """(usage, source) for one run: the provider's figures, else n8n's estimate, else (None, "")."""
    try:
        j = run["data"]["ai_languageModel"][0][0]["json"]
    except Exception:
        return None, ""
    for key, source in (("tokenUsage", SOURCE_REPORTED), ("tokenUsageEstimate", SOURCE_ESTIMATED)):
        tu = j.get(key)
        if isinstance(tu, dict) and (tu.get("promptTokens") or tu.get("completionTokens")):
            return tu, source
    return None, ""


async def enrich_trace(trace_id: str, raw: dict | None = None) -> int:
    """Enrich one trace with per-AI-span cost. Returns spans priced (0 if skipped).

    ``raw`` is the already-fetched execution payload (backfill passes it to skip
    a duplicate includeData fetch); None preserves the lazy self-fetch.
    """
    if await storage.has_cost(trace_id):
        return 0
    spans = await storage.get_trace(trace_id)
    if not spans:
        return 0
    exec_id = next((s["execution_id"] for s in spans if s.get("execution_id")), "")
    inst = next((s["instance_id"] for s in spans if s.get("instance_id")), "")
    if not exec_id:
        return 0
    if raw is None:
        # An unattributed-and-unresolved trace (unknown-<hash>) is not yet mapped
        # to a fetchable instance; skip until the learn step re-attributes it. Any
        # known instance (active or not) is fetched through its own creds.
        if inst.startswith("unknown-"):
            return 0
        try:
            # Bound the fetch: run-data for a big execution can be multi-MB; never
            # let a slow fetch stall the trace-open request. Best-effort, retries
            # next open.
            raw = await asyncio.wait_for(
                n8n_client.get_execution_raw_by_instance(exec_id, inst), timeout=8.0
            )
        except Exception as e:
            logger.debug("cost enrich: fetch failed/slow for exec %s: %s", exec_id, e)
            return 0
    run_data = ((raw or {}).get("data") or {}).get("resultData", {}).get("runData", {})
    if not run_data:
        return 0

    # node name -> its node.execute spans in execution order (one span per run).
    by_node: dict[str, list[dict]] = {}
    for s in sorted(spans, key=lambda x: x["start_ns"]):
        nn = (s.get("attributes") or {}).get("n8n.node.name")
        if nn:
            by_node.setdefault(nn, []).append(s)

    now = datetime.now(timezone.utc).isoformat()
    updates: list[dict] = []
    for node, runs in run_data.items():
        node_spans = by_node.get(node, [])
        if not node_spans:
            continue
        is_local = _is_local_node(node_spans)
        for i, run in enumerate(runs):
            tu, source = _token_usage(run)
            if not tu:
                continue
            tin = int(tu.get("promptTokens") or 0)
            tout = int(tu.get("completionTokens") or 0)
            if not (tin or tout):
                continue
            model = _model_for(run)
            pr = pricing.price_for(model, is_local=is_local)
            if pr:
                cost = round(tin / 1e6 * pr["in"] + tout / 1e6 * pr["out"], 6)
                p_in, p_out, p_src, est = pr["in"], pr["out"], pr["source"], 1 if pr["estimate"] else 0
            else:
                cost, p_in, p_out, p_src, est = None, None, None, "unknown", 1
            span = node_spans[i] if i < len(node_spans) else node_spans[-1]
            updates.append({
                "span_id": span["span_id"],
                "model": model,
                "tokens_in": tin,
                "tokens_out": tout,
                "cost_usd": cost,
                "cost_source": source,
                "price_in_per_mtok": p_in,
                "price_out_per_mtok": p_out,
                "price_source": p_src,
                "cost_is_estimate": est,
                "priced_at": now,
            })
    n = await storage.set_costs(updates)
    if n:
        logger.info("cost enrich: priced %d AI spans for exec %s", n, exec_id)
    return n
