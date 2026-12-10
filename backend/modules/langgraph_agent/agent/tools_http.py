"""The HTTP toolset — each tool a read into AgeniusDesk's public v1 API.

These are plain LangChain tools; their docstrings are the spec the model sees, so
they read like instructions to a junior on-call engineer. The set is intentionally
small and composable: find errors, inspect the workflow, inspect what actually ran,
check whether it's recurring, check fleet health.

This sync httpx variant is the portable one: it needs only AGD_BASE_URL +
AGD_API_KEY, so Studio / the CLI / a future sidecar can run the graph against any
AgeniusDesk. The dashboard runner uses tools_local.py (same names and docstrings,
direct in-process calls) instead.
"""

from __future__ import annotations

from typing import Any

from langchain_core.tools import tool

from . import agd_client


@tool
def list_recent_errors(limit: int = 10) -> list[dict]:
    """List the most recent n8n workflow errors n8n Agency has collected.

    Returns rows with id, workflow_id, workflow_name, execution_id, node_name,
    error_message, error_type, occurred_at. Start here to pick what to triage.
    """
    data = agd_client._get("/errors", limit=limit)
    return data.get("errors", [])


@tool
def errors_for_workflow(workflow_id: str, limit: int = 20) -> list[dict]:
    """List recent errors for ONE workflow id. Use to judge whether a failure is a
    one-off or a recurring pattern."""
    data = agd_client._get("/errors", workflow_id=workflow_id, limit=limit)
    return data.get("errors", [])


@tool
def get_workflow(workflow_id: str) -> dict:
    """Fetch a workflow's definition (its nodes, connections, settings) from the
    active n8n instance. Use to understand the node that failed and what feeds it."""
    return agd_client._get(f"/n8n/workflows/{workflow_id}")


@tool
def list_executions(workflow_id: str = "", status: str = "", limit: int = 10) -> Any:
    """List recent executions, optionally filtered by workflow_id and status
    (e.g. 'error'). Use to see how often a workflow runs and how often it fails."""
    return agd_client._get("/n8n/executions", workflow_id=workflow_id, status=status, limit=limit)


@tool
def get_execution(execution_id: str) -> dict:
    """Fetch a single execution by id, including its run data / error detail. This
    is where the actual failure payload and stack live — inspect it before
    proposing a fix."""
    return agd_client._get(f"/n8n/executions/{execution_id}")


@tool
def fleet_health() -> dict:
    """Get the HA summary for the active instance: health_status, workflow_count,
    error_count_24h, last_execution_at, and agent-run counts. Use for context on
    whether this error is part of a broader outage."""
    return agd_client._get("/ha/summary")


TOOLS = [
    list_recent_errors,
    errors_for_workflow,
    get_workflow,
    list_executions,
    get_execution,
    fleet_health,
]
