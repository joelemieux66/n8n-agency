"""GenAI semantic-convention spans: model, tokens, and cost read from the span itself.

For services that call a model on a workflow's behalf and export their own spans.
n8n's own AI nodes are priced from run-data by cost.py instead.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Optional

from backend import pricing

SOURCE = "otel_genai"
MODEL_KEYS = ("gen_ai.request.model", "gen_ai.response.model")
PROVIDER_KEYS = ("gen_ai.provider.name", "gen_ai.system")
IN_KEYS = ("gen_ai.usage.input_tokens", "gen_ai.usage.prompt_tokens")
OUT_KEYS = ("gen_ai.usage.output_tokens", "gen_ai.usage.completion_tokens")
CACHE_READ_KEYS = ("gen_ai.usage.cache_read_input_tokens", "gen_ai.usage.cache_read.input_tokens")
COST_KEYS = ("gen_ai.usage.cost", "gen_ai.usage.cost_usd")
LOCAL_PROVIDERS = {"ollama", "lmstudio", "local"}
# An n8n agent span repeats the sum of its model calls' usage; the calls are their own `chat` spans.
OPERATION_KEY = "gen_ai.operation.name"
ROLLUP_OPERATIONS = {"invoke_agent"}


def _first(attrs: dict, keys: tuple[str, ...]) -> Any:
    for k in keys:
        v = attrs.get(k)
        if v not in (None, ""):
            return v
    return None


def _num(v: Any) -> Optional[float]:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f >= 0 else None


def cost_row(span_id: str, attrs: dict, now: str) -> Optional[dict]:
    """Cost fields for one GenAI span, or None when it is not one. A reported cost wins over an estimate."""
    model = _first(attrs, MODEL_KEYS)
    if not model:
        return None
    if attrs.get("n8n.node.type") and str(attrs.get(OPERATION_KEY) or "") in ROLLUP_OPERATIONS:
        return None
    model = str(model)[:200]
    tin = int(_num(_first(attrs, IN_KEYS)) or 0)
    tout = int(_num(_first(attrs, OUT_KEYS)) or 0)
    cread = int(_num(_first(attrs, CACHE_READ_KEYS)) or 0)
    provider = str(_first(attrs, PROVIDER_KEYS) or "").lower()
    local = provider in LOCAL_PROVIDERS
    reported = _num(_first(attrs, COST_KEYS))
    price = pricing.price_for(model, is_local=local)
    if reported is not None:
        cost, estimate = round(reported, 6), 0
    else:
        tokens = {"input": max(0, tin - cread), "output": tout, "cache_read": cread}
        cost = pricing.estimate_cost(model, tokens, is_local=local)
        estimate = 0 if local else 1
    return {"span_id": span_id, "model": model, "tokens_in": tin, "tokens_out": tout, "cost_usd": cost,
            "cost_source": SOURCE, "price_in_per_mtok": (price or {}).get("in"),
            "price_out_per_mtok": (price or {}).get("out"), "price_source": (price or {}).get("source"),
            "cost_is_estimate": estimate, "priced_at": now}


def cost_updates(rows: list[dict]) -> list[dict]:
    """GenAI cost rows for a decoded OTLP batch."""
    now = datetime.now(timezone.utc).isoformat()
    out = []
    for r in rows:
        try:
            attrs = json.loads(r.get("attributes_json") or "{}")
        except (TypeError, ValueError):
            continue
        row = cost_row(r["span_id"], attrs, now)
        if row:
            out.append(row)
    return out
