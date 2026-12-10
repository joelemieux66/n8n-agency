"""Error analyzer agent — analyzes recent workflow errors and suggests fixes."""
from __future__ import annotations

import httpx
from pydantic_ai import Agent

from backend.model_defaults import PYDANTIC_AI_FAST


def create_agent(dashboard_base: str = "http://localhost:3000") -> Agent:
    agent = Agent(
        PYDANTIC_AI_FAST,
        system_prompt=(
            "You are a workflow debugging expert for n8n automations. "
            "Analyze error messages and execution data to identify root causes. "
            "For each error provide: (1) what failed, (2) the likely root cause, (3) a concrete fix. "
            "Be specific — name the node type, the error pattern, and the exact change needed."
        ),
    )

    @agent.tool_plain
    async def get_recent_errors(limit: int = 10) -> str:
        """Fetch the most recent workflow errors from n8n Agency."""
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.get(f"{dashboard_base}/api/errors?limit={min(limit, 25)}")
            r.raise_for_status()
            return r.text

    @agent.tool_plain
    async def get_workflows() -> str:
        """Get the list of n8n workflows to cross-reference against errors."""
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.get(f"{dashboard_base}/api/workflows?status=active")
            r.raise_for_status()
            return r.text

    return agent
