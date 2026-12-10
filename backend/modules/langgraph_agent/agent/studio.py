"""Entrypoint for `langgraph dev` / LangGraph Studio (and quick CLI runs).

The repo-root langgraph.json points here. Binds an env-configured ChatAnthropic to
the portable HTTP toolset at module scope; the dev server supplies persistence, so
no checkpointer. The dashboard NEVER imports this module: its runner builds the
graph itself with the in-process async tools, a lazily resolved API key, and no
module-scope side effects (see ../runner.py).

Needs in env (langgraph.json loads .env): ANTHROPIC_API_KEY (or ANTHROPIC_KEY),
AGD_BASE_URL, AGD_API_KEY, and optionally LANGSMITH_* for tracing.

The request rules below are for DEFAULT_MODEL only. They are a second copy by
contract: this package cannot import the dashboard's capability table
(backend/modules/assistant/providers.py). tests/test_llm_rule_drift.py compares
them. A model set through ERROR_TRIAGE_MODEL gets no rules: model and cap only.
"""
from __future__ import annotations

import os

from langchain_anthropic import ChatAnthropic

from .graph import build_graph
from .graph_health import build_health_graph
from .structured import RULES_KEY
from .tools_http import TOOLS

DEFAULT_MODEL = "claude-haiku-5-5"
DEFAULT_MODEL_RULES = {
    "max_tokens": 16000, "temperature": False, "reasoning": True, "effort": "medium",
    "structured_output": "json_schema",
}


def llm_kwargs(model: str, max_tokens: int) -> dict:
    """ChatAnthropic kwargs for Studio."""
    kwargs: dict = {"model": model, "max_tokens": max_tokens}
    if model == DEFAULT_MODEL:
        kwargs["max_tokens"] = max(max_tokens, DEFAULT_MODEL_RULES["max_tokens"])
        kwargs["effort"] = DEFAULT_MODEL_RULES["effort"]
        kwargs["metadata"] = {RULES_KEY: dict(DEFAULT_MODEL_RULES)}
    return kwargs


# LangSmith self-disables without a key so a bare `langgraph dev` does not spam warnings.
if os.environ.get("LANGSMITH_TRACING", "").lower() in ("1", "true", "yes") and not os.environ.get(
    "LANGSMITH_API_KEY"
):
    os.environ["LANGSMITH_TRACING"] = "false"
    os.environ["LANGCHAIN_TRACING_V2"] = "false"

if not os.environ.get("ANTHROPIC_API_KEY") and os.environ.get("ANTHROPIC_KEY"):
    os.environ["ANTHROPIC_API_KEY"] = os.environ["ANTHROPIC_KEY"]

_llm = ChatAnthropic(**llm_kwargs(
    os.environ.get("ERROR_TRIAGE_MODEL", DEFAULT_MODEL),
    int(os.environ.get("LANGGRAPH_MAX_TOKENS", "2048")),
))

error_triage = build_graph(_llm, TOOLS)
health_reporter = build_health_graph(_llm, TOOLS)
