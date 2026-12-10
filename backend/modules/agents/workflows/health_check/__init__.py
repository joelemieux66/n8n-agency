"""Health check agent — queries AgeniusDesk and reports n8n instance status."""
from __future__ import annotations

import httpx
from pydantic_ai import Agent

from backend.model_defaults import PYDANTIC_AI_FAST


def create_agent(dashboard_base: str = "http://localhost:3000") -> Agent:
    agent = Agent(
        PYDANTIC_AI_FAST,
        system_prompt=(
            "You are an n8n operations analyst for n8n Agency. "
            "Use your tools to check the health of configured n8n instances. "
            "Report concisely: which instances are reachable, any recent errors, and what needs attention."
        ),
    )

    @agent.tool_plain
    async def get_dashboard_status() -> str:
        """Get n8n Agency status including configured n8n instances."""
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.get(f"{dashboard_base}/api/status")
            r.raise_for_status()
            return r.text

    @agent.tool_plain
    async def get_recent_errors() -> str:
        """Get the 10 most recent workflow errors."""
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.get(f"{dashboard_base}/api/errors?limit=10")
            r.raise_for_status()
            return r.text

    @agent.tool_plain
    async def get_live_agent_runs() -> str:
        """Get currently running agent jobs."""
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.get(f"{dashboard_base}/api/agents/live")
            r.raise_for_status()
            return r.text

    return agent
