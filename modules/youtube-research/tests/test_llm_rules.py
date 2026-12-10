"""Request shapes per model family for the module's own completion helper.

No provider call: the payload builders are pure, and dispatch runs against a
stubbed `_post`. The host suite compares `_FAMILIES` to the host table.
"""

from __future__ import annotations

import importlib

import pytest

llm = importlib.import_module("youtube-research.llm")


def test_claude_5_sends_effort_and_no_temperature():
    for model in ("claude-sonnet-5-5", "claude-haiku-5-5", "claude-opus-5-5", "claude-fable-5-2"):
        payload = llm._anthropic_payload("s", "u", model, 16000)
        assert "temperature" not in payload, model
        assert payload["output_config"] == {"effort": "medium"}
        assert not {"tools", "tool_choice", "thinking"} & payload.keys()


def test_older_claude_keeps_temperature():
    payload = llm._anthropic_payload("s", "u", "claude-sonnet-4-6", 8000)
    assert payload["temperature"] == llm.TEMPERATURE and "output_config" not in payload
    assert "temperature" not in llm._anthropic_payload("s", "u", "claude-opus-4-8", 8000)


def test_openrouter_ids_resolve_to_the_same_family():
    payload = llm._openai_compat_payload("s", "u", "anthropic/claude-sonnet-5.5", 16000, "openrouter")
    assert "temperature" not in payload and payload["reasoning"] == {"effort": "medium"}
    plain = llm._openai_compat_payload("s", "u", "meta-llama/llama-4-scout", 8000, "openrouter")
    assert plain["temperature"] == llm.TEMPERATURE and "reasoning" not in plain
    # Effort is an OpenRouter field; chat completions on OpenAI direct has none.
    assert "reasoning" not in llm._openai_compat_payload("s", "u", "gpt-4o", 8000, "openai")


def test_reasoning_models_get_room_to_answer():
    assert llm._first_cap("claude-haiku-5-5", 2000) == 16000
    assert llm._first_cap("gpt-6-luna", 2000) == 25000
    assert llm._first_cap("gpt-6-luna", 40000) == 40000
    assert llm._first_cap("gpt-4o", 2000) == 2000
    assert llm._first_cap("some-unknown-model", 2000) == 2000


@pytest.mark.parametrize("provider,model,url_tail,cap_key", [
    ("openai", "gpt-6-luna", "/v1/responses", "max_output_tokens"),
    ("openai", "o3-mini", "/v1/responses", "max_output_tokens"),
    ("openai", "gpt-4o", "/v1/chat/completions", "max_tokens"),
    ("anthropic", "claude-sonnet-5-5", "/v1/messages", "max_tokens"),
    ("openrouter", "openai/gpt-6-luna", "/api/v1/chat/completions", "max_tokens"),
])
async def test_dispatch_picks_the_api_for_the_model(monkeypatch, provider, model, url_tail, cap_key):
    sent = []

    async def _post(url, headers, payload):
        sent.append((url, headers, payload))
        if url.endswith("/responses"):
            return {"output": [{"type": "reasoning", "summary": []},
                               {"type": "message", "content": [{"type": "output_text", "text": "done"}]}]}
        if url.endswith("/messages"):
            return {"stop_reason": "end_turn",
                    "content": [{"type": "thinking", "thinking": ""}, {"type": "text", "text": "done"}]}
        return {"choices": [{"message": {"content": "done"}}]}

    monkeypatch.setattr(llm, "_post", _post)
    monkeypatch.setattr(llm._host, "ISOLATED", False)
    monkeypatch.setattr(llm, "_config", lambda: {"provider": provider, "model": model, "api_key": "k"})
    assert await llm.complete("s", "u", max_tokens=2000) == "done"
    url, headers, payload = sent[0]
    assert url.endswith(url_tail)
    assert payload[cap_key] == llm._first_cap(model, 2000)
    assert "temperature" not in payload or llm._rules(model)["temperature"]
    assert "tools" not in payload
    if provider == "openrouter":
        assert headers["X-Title"] == "n8n Agency YouTube Research"


async def test_refusal_is_an_error_not_an_empty_answer(monkeypatch):
    async def _post(url, headers, payload):
        return {"stop_reason": "refusal", "content": []}

    monkeypatch.setattr(llm, "_post", _post)
    monkeypatch.setattr(llm._host, "ISOLATED", False)
    monkeypatch.setattr(llm, "_config", lambda: {"provider": "anthropic", "model": "claude-sonnet-5-5", "api_key": "k"})
    with pytest.raises(llm.LLMError, match="declined"):
        await llm.complete("s", "u")
