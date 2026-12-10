"""Minimal telemetry — event counters backed by the database.

Purpose: confirm whether the "n8n × memory" pitch lands. Tracks feature
engagement on just the things the spec claims matter (MCP tool calls,
note writes/reads/searches, terminal session starts). Everything else
stays invisible.

On by default. Data never leaves the install. Records go into the Postgres
`telemetry_events` table. `GET /api/telemetry/admin` exposes counts.
Turn it off in config.json:
  {"telemetry_enabled": false}
"""

from .recorder import record  # noqa: F401
from .router import router  # noqa: F401
