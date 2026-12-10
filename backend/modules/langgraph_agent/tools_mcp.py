"""MCP servers as fleet tools (adapted from AgeniusDesk CE `agent_fleet/tools_mcp.py`).

A workspace agent's manifest opts into an MCP server's tools by name
(`mcp__{server_id}__{tool_name}`; legacy `mcp:{server_id}:{tool_name}` normalized).
The runner pre-warms the cache before build; `resolve_cached` hands the sync graph
factory ready @tool wrappers. Execution goes through the assistant MCP client.
Only tools classified read-only are bound: agent runs have no per-call approval,
so write and unclassifiable MCP tools stay behind the assistant's confirmation gate.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Optional

logger = logging.getLogger(__name__)

# Double-underscore, not colons: tool names reach the model provider, and
# Anthropic enforces ^[a-zA-Z0-9_-]{1,128}$. Legacy mcp:server:tool manifest
# names are normalized on resolve.
MCP_PREFIX = "mcp__"
LEGACY_PREFIX = "mcp:"

# name -> StructuredTool, refreshed whole-cache on prefetch
_CACHE: dict[str, Any] = {}
_CACHE_AT: float = 0.0
CACHE_TTL_S = 300

_JSON_TYPES = {
    "string": str,
    "integer": int,
    "number": float,
    "boolean": bool,
    "array": list,
    "object": dict,
}


def is_mcp_name(name: str) -> bool:
    return name.startswith(MCP_PREFIX) or name.startswith(LEGACY_PREFIX)


def canonical(name: str) -> str:
    """Normalize a manifest tool name to the wire form (mcp__server__tool)."""
    if name.startswith(LEGACY_PREFIX):
        return MCP_PREFIX + name[len(LEGACY_PREFIX):].replace(":", "__")
    return name


def _args_model(model_name: str, schema: dict):
    """Dynamic pydantic model from a tool's JSON inputSchema."""
    from pydantic import create_model

    props = (schema or {}).get("properties", {}) or {}
    required = set((schema or {}).get("required", []) or [])
    fields = {}
    for key, spec in props.items():
        typ = _JSON_TYPES.get((spec or {}).get("type", ""), Any)
        if key in required:
            fields[key] = (typ, ...)
        else:
            fields[key] = (Optional[typ], None)
    return create_model(model_name, **fields)


def _wrap(defn: dict):
    """Build a StructuredTool that executes through the assistant MCP client."""
    from langchain_core.tools import StructuredTool

    server_id = defn["_mcp_server_id"]
    tool_name = defn["_mcp_tool_name"]
    fn = defn.get("function", {})
    name = f"{MCP_PREFIX}{server_id}__{tool_name}"

    async def _run(**kwargs):
        from backend.modules.assistant.mcp_client import execute_tool

        # None-valued optionals are absent, not null, for the remote tool.
        args = {k: v for k, v in kwargs.items() if v is not None}
        return await execute_tool(server_id, tool_name, args)

    return StructuredTool.from_function(
        coroutine=_run,
        name=name,
        description=fn.get("description", tool_name),
        args_schema=_args_model(f"McpArgs_{server_id}_{tool_name}", fn.get("parameters", {})),
    )


async def prefetch_all(force: bool = False) -> int:
    """Discover tools from every configured MCP server into the cache.

    Failures are per-server and non-fatal: a down PSA must not stop a run
    that never uses it. Returns the cache size.
    """
    global _CACHE_AT
    if not force and _CACHE and time.monotonic() - _CACHE_AT < CACHE_TTL_S:
        return len(_CACHE)

    try:
        from backend.modules.assistant.mcp_client import discover_tools, get_mcp_servers
    except ImportError:
        return 0

    from backend.modules.assistant.mcp_client import classify_read_only, detect_profile

    fresh: dict[str, Any] = {}
    skipped: list[str] = []
    for server in get_mcp_servers():
        if not server.get("enabled", True):
            continue
        try:
            defns = await discover_tools(server)
            profile = detect_profile({str(d.get("_mcp_tool_name", "")) for d in defns})
            for defn in defns:
                if classify_read_only(defn, profile) is not True:
                    skipped.append(f"{server.get('id')}/{defn.get('_mcp_tool_name')}")
                    continue
                tool = _wrap(defn)
                fresh[tool.name] = tool
        except Exception as e:  # noqa: BLE001 - one bad server must not break the rest
            logger.warning("MCP fleet-tool discovery failed for %s: %s", server.get("id"), e)
    if skipped:
        logger.info("MCP fleet tools: %d write/unclassified tools not bound: %s", len(skipped), ", ".join(skipped[:20]))
    _CACHE.clear()
    _CACHE.update(fresh)
    _CACHE_AT = time.monotonic()
    return len(_CACHE)


def resolve_cached(names: list[str]) -> list:
    """Resolve MCP tool names (either form) against the cache (unknown skipped)."""
    out = []
    for n in names:
        tool = _CACHE.get(canonical(n))
        if tool is not None:
            out.append(tool)
        elif is_mcp_name(n):
            logger.warning("MCP fleet tool '%s' not bound (server down, renamed, or not read-only)", n)
    return out


def catalog() -> list[dict]:
    """[{name, description}] of cached MCP tools for the builder UI."""
    return [
        {"name": t.name, "description": (t.description or "").strip()}
        for t in _CACHE.values()
    ]
