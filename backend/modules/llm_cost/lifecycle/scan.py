"""Static scan: model ids configured on LLM nodes in every workflow, per instance."""

from __future__ import annotations

import logging
import re
from typing import Any, Optional
from urllib.parse import urlsplit

from backend.modules.llm_cost.lifecycle.keys import host_platform, lifecycle_key, node_platform
from backend.net import guarded_client

logger = logging.getLogger(__name__)

LANGCHAIN = "@n8n/n8n-nodes-langchain."
HTTP_NODE = "n8n-nodes-base.httpRequest"
_LLM_PREFIXES = ("lmChat", "lm", "embeddings", "reranker")
_VENDOR_NODES = {"openAi", "anthropic", "googleGemini", "mistralAi", "perplexity", "xAiGrok", "deepSeek"}
_LOCAL_MARKERS = ("ollama", "lmstudio")
_DEPLOYMENT_NODES = {"lmChatAzureOpenAi", "embeddingsAzureOpenAi"}
NODE_MODEL_FIELDS = ("model", "modelId", "modelName")
PROVIDER_HOSTS = {"api.openai.com", "api.anthropic.com", "openrouter.ai", "generativelanguage.googleapis.com",
                  "api.mistral.ai", "api.x.ai", "api.groq.com", "api.deepseek.com"}
_BODY_MODEL = re.compile(r'"model"\s*:\s*"([^"{}$]+)"')
PAGE_LIMIT = 100
MAX_PAGES = 200


def _short_type(node_type: str) -> str:
    return node_type[len(LANGCHAIN):] if node_type.startswith(LANGCHAIN) else ""


def is_llm_node(node_type: str) -> bool:
    short = _short_type(node_type)
    if not short or any(m in short.lower() for m in _LOCAL_MARKERS):
        return False
    return short in _VENDOR_NODES or short.startswith(_LLM_PREFIXES)


def _value(raw: Any) -> tuple[Optional[str], bool]:
    """(model id, dynamic) from a plain string, resource locator, or expression."""
    if isinstance(raw, dict):
        raw = raw.get("value") if "value" in raw else raw.get("cachedResultName")
    if raw is None:
        return None, False
    s = str(raw).strip()
    if s.startswith("="):
        body = s[1:].strip()
        if "{{" in body or "$" in body:
            return s[:200], True
        s = body
    return (s[:200] or None), False


def _ref(node: dict, model: Optional[str], dynamic: bool, unresolved: bool, platform: str,
         http_body: bool = False) -> dict:
    key = "" if dynamic or not model else lifecycle_key(model)
    return {"model_raw": model or "", "model_key": key, "platform": platform,
            "node_name": str(node.get("name") or "")[:120],
            "node_type": str(node.get("type") or "")[:120], "dynamic": dynamic,
            "unresolved": unresolved or dynamic or not model, "http_body": http_body}


def _http_refs(node: dict) -> list[dict]:
    p = node.get("parameters") or {}
    url = str(p.get("url") or "").lstrip("=")
    host = (urlsplit(url).hostname or "").lower() if "://" in url else ""
    if host not in PROVIDER_HOSTS:
        return []
    found: list[str] = []
    for item in ((p.get("bodyParameters") or {}).get("parameters") or []):
        if isinstance(item, dict) and str(item.get("name") or "").strip() == "model":
            found.append(str(item.get("value") or ""))
    body = p.get("jsonBody")
    if isinstance(body, str):
        found.extend(_BODY_MODEL.findall(body))
    out = []
    for raw in found:
        model, dynamic = _value(raw)
        if model:
            out.append(_ref(node, model, dynamic, False, host_platform(host), http_body=True))
    return out


def refs_for_workflow(wf: dict) -> list[dict]:
    """Model refs in one raw workflow. Disabled nodes are skipped; local models never appear."""
    out: list[dict] = []
    for node in wf.get("nodes") or []:
        if not isinstance(node, dict) or node.get("disabled"):
            continue
        node_type = str(node.get("type") or "")
        if node_type == HTTP_NODE:
            out.extend(_http_refs(node))
            continue
        if not is_llm_node(node_type):
            continue
        params = node.get("parameters") or {}
        raw = next((params[f] for f in NODE_MODEL_FIELDS if params.get(f) not in (None, "")), None)
        model, dynamic = _value(raw)
        deployment = _short_type(node_type) in _DEPLOYMENT_NODES
        out.append(_ref(node, model, dynamic, deployment, node_platform(node_type)))
    return out


def group_refs(instance_id: str, wf: dict) -> list[dict]:
    """Refs collapsed to one row per (workflow, platform, model_key), node names and types listed."""
    rows: dict[tuple, dict] = {}
    for r in refs_for_workflow(wf):
        g = rows.setdefault((r["platform"], r["model_key"]), {
            "instance_id": instance_id, "workflow_id": str(wf.get("id") or ""),
            "workflow_name": str(wf.get("name") or "")[:200], "platform": r["platform"], "model_key": r["model_key"],
            "model_raw": r["model_raw"], "node_names": [], "node_types": [], "dynamic": False, "unresolved": False,
            "http_body": False, "workflow_active": bool(wf.get("active"))})
        if r["node_name"] not in g["node_names"]:
            g["node_names"].append(r["node_name"])
        if r["node_type"] not in g["node_types"]:
            g["node_types"].append(r["node_type"])
        g["dynamic"] = g["dynamic"] or r["dynamic"]
        g["unresolved"] = g["unresolved"] or r["unresolved"]
        g["http_body"] = g["http_body"] or r["http_body"]
        if not g["model_raw"] and r["model_raw"]:
            g["model_raw"] = r["model_raw"]
    return list(rows.values())


async def fetch_workflows(inst: dict) -> list[dict]:
    """Every workflow on one instance, nodes included. Raises on any failed page."""
    from backend.config import decrypt_value
    from backend.modules.n8n_proxy.client import dockerize_url
    from backend.net import tls_verify_for_instance

    url = dockerize_url(decrypt_value(inst.get("url", ""))).rstrip("/")
    api_key = decrypt_value(inst.get("api_key", ""))
    if not url or not api_key:
        raise ValueError("instance has no URL or API key")
    headers = {"X-N8N-API-KEY": api_key, "Accept": "application/json"}
    out: list[dict] = []
    cursor = ""
    async with guarded_client(timeout=30, verify=tls_verify_for_instance(inst)) as client:
        for _ in range(MAX_PAGES):
            params: dict[str, Any] = {"limit": PAGE_LIMIT, "excludePinnedData": "true"}
            if cursor:
                params["cursor"] = cursor
            resp = await client.get(f"{url}/api/v1/workflows", headers=headers, params=params)
            resp.raise_for_status()
            body = resp.json() or {}
            out.extend(w for w in body.get("data") or [] if isinstance(w, dict))
            cursor = body.get("nextCursor") or ""
            if not cursor:
                break
    return out


async def scan_instance(inst: dict) -> list[dict]:
    rows: list[dict] = []
    for wf in await fetch_workflows(inst):
        if wf.get("isArchived"):
            continue
        rows.extend(group_refs(str(inst.get("id") or ""), wf))
    return rows


async def scan_all(instances: list[dict]) -> tuple[dict[str, list[dict]], dict[str, str]]:
    """(instance_id -> refs, instance_id -> error). A failed instance has no refs entry."""
    results: dict[str, list[dict]] = {}
    errors: dict[str, str] = {}
    for inst in instances:
        iid = str(inst.get("id") or "")
        if not iid:
            continue
        try:
            results[iid] = await scan_instance(inst)
        except Exception as exc:  # one bad instance must not stop the sweep
            errors[iid] = (str(exc) or exc.__class__.__name__)[:300]
            logger.warning("lifecycle scan failed for instance %s: %s", iid, errors[iid])
    return results, errors
