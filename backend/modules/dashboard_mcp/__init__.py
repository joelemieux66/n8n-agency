"""Dashboard-as-MCP — expose AgeniusDesk's own API surface to Claude Code.

Mounts a FastMCP streamable-HTTP server at /api/mcp-dashboard that wraps
read/observe operations on workflows, executions, errors, instances,
secrets metadata, and messages. Gives `claude` running in the terminal
sidecar first-class access to the same data the dashboard UI shows.

Access requires the DASHBOARD_MCP_TOKEN service credential or an installation
administrator. The terminal sidecar can use the service credential.

The server registers itself as a known MCP in AgeniusDesk's own config
on first run so the terminal sync picks it up automatically.
"""

from .server import router  # noqa: F401
