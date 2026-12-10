"""The model ids n8n Agency picks for itself. Every backend default reads these.

No imports, so any module can read it at boot. The request rules per model family
are in `backend/modules/assistant/providers.py` (MODEL_FAMILIES).
"""

from __future__ import annotations

CLAUDE_FAST = "claude-haiku-5-5"       # read-only agents, agent templates, builder assist
CLAUDE_DEFAULT = "claude-sonnet-5-5"   # assistant default, agents that write to n8n
OPENAI_DEFAULT = "gpt-6-luna"          # OpenAI default, cross-vendor reviewer
OLLAMA_DEFAULT = "llama3"

# Undated aliases on purpose: the LangGraph runner's OpenRouter translation and
# the lifecycle matcher expect them.
PROVIDER_DEFAULTS = {
    "openrouter": "anthropic/claude-sonnet-5.5",
    "openai": OPENAI_DEFAULT,
    "anthropic": CLAUDE_DEFAULT,
    "ollama": OLLAMA_DEFAULT,
}

# Pydantic AI model string for the agent templates and the built-in workflows.
PYDANTIC_AI_FAST = f"anthropic:{CLAUDE_FAST}"


def as_dict() -> dict:
    """The defaults as plain data, for the API and the UI."""
    return {
        "providers": dict(PROVIDER_DEFAULTS),
        "agent": CLAUDE_FAST,
        "agent_write": CLAUDE_DEFAULT,
        "agent_pydantic_ai": PYDANTIC_AI_FAST,
        "reviewer": OPENAI_DEFAULT,
    }
