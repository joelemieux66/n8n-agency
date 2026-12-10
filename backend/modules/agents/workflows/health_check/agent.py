"""Subprocess entry point for health_check.

Env vars consumed:
    AGD_ARTIFACT_DIR        — required, path to the run artifact directory
    AGD_AGENT_ID            — required, run_id
    AGD_HEALTH_PROMPT       — prompt override (optional)
    AGD_AGENT_SESSION_ID    — session id override (optional)
    AGD_DASHBOARD_BASE      — AGD base URL (defaults to http://localhost:3000)
    HTTP_PROXY / HTTPS_PROXY — injected by subprocess_runner
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path


async def _main() -> None:
    artifact_dir = Path(os.environ["AGD_ARTIFACT_DIR"])
    dashboard_base = os.environ.get("AGD_DASHBOARD_BASE", "http://localhost:3000")
    prompt = os.environ.get(
        "AGD_HEALTH_PROMPT",
        "Check the health of all configured n8n instances. Report which are healthy and flag any issues.",
    )

    from backend.modules.agents.pydantic_runner import AgentRunner
    from backend.modules.agents.workflows.health_check import create_agent

    agent = create_agent(dashboard_base=dashboard_base)
    runner = AgentRunner()
    session_id = os.environ.get("AGD_AGENT_SESSION_ID") or "subprocess:health-check"
    result = await runner.run(agent, prompt, session_id=session_id)

    output = getattr(result, "output", None) or getattr(result, "data", None)
    output_text = str(output) if output is not None else ""

    output_path = artifact_dir / "output.json"
    output_path.write_text(
        json.dumps({"result": output_text}), encoding="utf-8"
    )


if __name__ == "__main__":
    asyncio.run(_main())
