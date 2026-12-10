"""Built-in Pydantic AI workflow registry."""
from __future__ import annotations

from typing import Any

REGISTRY: dict[str, dict[str, Any]] = {}


def _reg(
    id: str,
    name: str,
    description: str,
    default_prompt: str,
    module_path: str,
) -> None:
    REGISTRY[id] = {
        "id": id,
        "name": name,
        "description": description,
        "default_prompt": default_prompt,
        "module_path": module_path,
        "source": "builtin",
    }


_reg(
    id="health-check",
    name="Health Check",
    description="Check all n8n instances and report their status",
    default_prompt="Check the health of all configured n8n instances. Report which are healthy and flag any issues.",
    module_path="backend.modules.agents.workflows.health_check",
)
_reg(
    id="error-analyzer",
    name="Error Analyzer",
    description="Analyze recent workflow errors and suggest root-cause fixes",
    default_prompt="Analyze the 5 most recent workflow errors. Identify root causes and suggest concrete fixes.",
    module_path="backend.modules.agents.workflows.error_analyzer",
)

# Subprocess entry point paths (absolute file paths for subprocess_runner.run())
SUBPROCESS_AGENTS: dict[str, str] = {
    "health-check": str(
        __import__("pathlib").Path(__file__).parent / "health_check" / "agent.py"
    ),
    "error-analyzer": str(
        __import__("pathlib").Path(__file__).parent / "error_analyzer" / "agent.py"
    ),
}
