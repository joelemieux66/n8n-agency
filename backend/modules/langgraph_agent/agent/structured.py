"""Structured output by the method the caller's model rules name.

The caller builds the chat model and attaches its rules as plain data under
`metadata[RULES_KEY]`. LangChain keeps `metadata` for tracing and never sends it
to the provider. No rules attached means the library default.
"""

from __future__ import annotations

RULES_KEY = "agd_model_rules"


def model_rules(llm) -> dict:
    """The rules attached to a chat model, or {}."""
    rules = (getattr(llm, "metadata", None) or {}).get(RULES_KEY)
    return rules if isinstance(rules, dict) else {}


def structured(llm, schema):
    """`llm.with_structured_output(schema)` with the model's own method."""
    method = model_rules(llm).get("structured_output") or ""
    return llm.with_structured_output(schema, method=method) if method else llm.with_structured_output(schema)
