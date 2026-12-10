"""agd_runtime.mcps — MCP server handle stub.

Spec: docs/specs/d1-agent-resource-bindings.md §9.3 / §4.3.3

MCPHandle wraps a resolved MCP binding and delegates tool calls to the
existing mcp_client.execute_tool(). Tool discovery is pre-filtered at
resolution time (Phase 1) to the binding's allow-list; the agent sees only
the allowed subset.
"""

from __future__ import annotations

from typing import Any


class MCPHandle:
    """Handle for an MCP server connection, pre-scoped to an allow-listed tool set.

    Usage:
        result = await agd.mcps["legacy_kb"].call("search_notes", query="n8n webhook")
    """

    def __init__(self, binding: dict[str, Any]) -> None:
        self._binding = binding
        self._server_url: str = binding.get("server_url", "")
        self._allowed_tools: list[str] | None = binding.get("tools")  # None = all

    async def call(self, tool_name: str, **kwargs: Any) -> Any:
        """Invoke a tool on the bound MCP server.

        Raises RuntimeError if tool_name is not in the allow-list (when a
        specific list was declared).
        """
        if self._allowed_tools is not None and tool_name not in self._allowed_tools:
            raise RuntimeError(
                f"MCPHandle: tool '{tool_name}' is not in the allow-list for "
                f"MCP server '{self._binding.get('alias', '?')}' "
                f"(allowed: {self._allowed_tools})"
            )

        # Delegate to the dashboard's MCP client via the local API.
        # The dashboard holds the authenticated MCP session; the agent subprocess
        # routes through it via localhost.
        import httpx

        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.post(
                    "http://localhost:3000/api/assistant/mcp/call",
                    json={
                        "server_url": self._server_url,
                        "tool": tool_name,
                        "args": kwargs,
                    },
                )
                resp.raise_for_status()
                return resp.json().get("result")
        except httpx.RequestError as exc:
            raise RuntimeError(
                f"MCPHandle: dashboard MCP relay unreachable for tool '{tool_name}': {exc}"
            ) from exc
