"""Request shapes per model family: the capability table and the payload builders.

No network. The chat loops run against a stub HTTP client that records each
request body.
"""

from __future__ import annotations

import pytest

from backend.modules.assistant import providers
from backend.modules.assistant.providers import (
    DEFAULT_CAPS,
    _anthropic_answer,
    _anthropic_payload,
    _openai_compat_answer,
    _openai_compat_payload,
    _openai_responses_answer,
    _openai_responses_payload,
    model_capabilities,
)

TOOLS = [{"type": "function", "function": {
    "name": "list_workflows", "description": "List workflows.",
    "parameters": {"type": "object", "properties": {}},
}}]
ANTHROPIC_TOOLS = [{"name": "list_workflows", "description": "List workflows.",
                    "input_schema": {"type": "object", "properties": {}}}]
MSGS = [{"role": "user", "content": "hi"}]


# ── Capability table ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("model, family", [
    ("claude-sonnet-5-5", "claude-5-auto-tools"),
    ("anthropic/claude-sonnet-5.5", "claude-5-auto-tools"),
    ("anthropic/claude-sonnet-5.5:batch", "claude-5-auto-tools"),
    ("claude-opus-5-5", "claude-5-auto-tools"),
    ("claude-fable-5-2", "claude-5-auto-tools"),
    ("claude-haiku-5-5", "claude-5"),
    ("anthropic/claude-haiku-5.5", "claude-5"),
    ("claude-sonnet-5", "claude-5"),
    ("claude-opus-5", "claude-5"),
    ("claude-fable-5", "claude-5"),
    ("claude-opus-4-8", "claude-opus-4.7"),
    ("anthropic/claude-opus-4.7", "claude-opus-4.7"),
    ("claude-sonnet-4-6", "claude-4"),
    ("anthropic/claude-sonnet-4.6", "claude-4"),
    ("claude-haiku-4-5", "claude-4"),
    ("claude-haiku-4-5-20251001", "claude-4"),
    ("claude-opus-4-6", "claude-4"),
    ("claude-3-5-haiku-20241022", "default"),
    ("ft:gpt-4o-2024-08-06:acme::abc123", "default"),
    ("gpt-6-luna", "openai-reasoning"),
    ("openai/gpt-6.1-sol", "openai-reasoning"),
    ("gpt-5.1", "openai-reasoning"),
    ("gpt-5.3-codex", "openai-reasoning"),
    ("o3-mini", "openai-o-series"),
    ("codex-mini-latest", "openai-o-series"),
    ("gpt-4o", "default"),
    ("openai/gpt-4.1", "default"),
    ("google/gemini-3.8-flash", "default"),
    ("llama3", "default"),
    ("", "default"),
])
def test_family_lookup(model, family):
    assert model_capabilities(model).family == family


def test_default_row_is_the_old_request():
    assert (DEFAULT_CAPS.max_tokens, DEFAULT_CAPS.temperature, DEFAULT_CAPS.effort) == (2048, True, "")
    assert not DEFAULT_CAPS.reasoning and DEFAULT_CAPS.forced_tool_choice
    assert DEFAULT_CAPS.structured_output == ""


def test_structured_output_column():
    # A model that rejects a forced tool must name a structured-output method that needs none.
    from backend.modules.assistant.providers import MODEL_FAMILIES

    for _, caps in MODEL_FAMILIES:
        assert caps.forced_tool_choice or caps.structured_output == "json_schema", caps.family
    for model in ("claude-sonnet-5-5", "claude-haiku-5-5", "claude-opus-5-5", "claude-fable-5-2"):
        assert model_capabilities(model).structured_output == "json_schema", model
    for model in ("claude-sonnet-4-6", "claude-opus-4-8", "gpt-6-luna", "gpt-4o", "o3-mini"):
        assert model_capabilities(model).structured_output == "", model


@pytest.mark.parametrize("model, accepts", [
    # From supported_parameters on https://openrouter.ai/api/v1/models, 2026-11-24.
    ("anthropic/claude-haiku-4.5", True),
    ("anthropic/claude-sonnet-4.6", True),
    ("anthropic/claude-opus-4.6", True),
    ("anthropic/claude-opus-4.7", False),
    ("anthropic/claude-opus-4.8", False),
    ("anthropic/claude-sonnet-5", False),
    ("anthropic/claude-sonnet-5.5", False),
    ("anthropic/claude-haiku-5.5", False),
    ("anthropic/claude-opus-5.5", False),
    ("anthropic/claude-fable-5.2", False),
    ("openai/gpt-4o", True),
    ("openai/gpt-4.1", True),
    ("openai/gpt-5.1", False),
    ("openai/gpt-6-luna", False),
    ("openai/gpt-6.1-sol", False),
    ("openai/o3", False),
])
def test_temperature_column_matches_the_providers(model, accepts):
    assert model_capabilities(model).temperature is accepts


def test_assistant_defaults_have_a_claude_5_row():
    for provider in ("anthropic", "openrouter"):
        caps = model_capabilities(providers.PROVIDER_DEFAULTS[provider])
        assert caps.reasoning and caps.effort and not caps.temperature, provider


# ── Anthropic Messages payload ───────────────────────────────────────────────


def test_anthropic_payload_unknown_model_is_unchanged():
    assert _anthropic_payload("claude-3-5-haiku-20241022", "sys", MSGS, ANTHROPIC_TOOLS) == {
        "model": "claude-3-5-haiku-20241022", "max_tokens": 2048, "system": "sys",
        "messages": MSGS, "tools": ANTHROPIC_TOOLS,
    }


def test_anthropic_payload_claude_4_only_raises_the_cap():
    assert _anthropic_payload("claude-sonnet-4-6", "sys", MSGS, ANTHROPIC_TOOLS) == {
        "model": "claude-sonnet-4-6", "max_tokens": 16000, "system": "sys",
        "messages": MSGS, "tools": ANTHROPIC_TOOLS,
    }
    final = _anthropic_payload("claude-sonnet-4-6", "sys", MSGS, ANTHROPIC_TOOLS, final=True)
    assert "tools" not in final and "tool_choice" not in final


@pytest.mark.parametrize("model", ["claude-sonnet-5-5", "claude-haiku-5-5", "claude-opus-5-5"])
def test_anthropic_payload_claude_5(model):
    payload = _anthropic_payload(model, "sys", MSGS, ANTHROPIC_TOOLS)
    assert payload == {
        "model": model, "max_tokens": 16000, "system": "sys", "messages": MSGS,
        "output_config": {"effort": "medium"}, "tools": ANTHROPIC_TOOLS,
    }
    # Nothing the model rejects: no sampling parameter, no thinking budget.
    assert not {"temperature", "top_p", "top_k", "thinking"} & payload.keys()


def test_anthropic_summary_round_keeps_tools_for_claude_5():
    final = _anthropic_payload("claude-sonnet-5-5", "sys", MSGS, ANTHROPIC_TOOLS, final=True)
    assert final["tools"] == ANTHROPIC_TOOLS and final["tool_choice"] == {"type": "none"}


# ── Anthropic Messages response ──────────────────────────────────────────────


def test_thinking_blocks_are_not_answer_text():
    out = _anthropic_answer({"stop_reason": "end_turn", "content": [
        {"type": "thinking", "thinking": "private reasoning", "signature": "sig"},
        {"type": "text", "text": "The answer."},
    ]})
    assert out == {"response": "The answer."}


def test_refusal_gets_a_clear_message_and_drops_partial_text():
    out = _anthropic_answer({
        "stop_reason": "refusal", "stop_details": {"type": "refusal", "category": "cyber"},
        "content": [{"type": "text", "text": "partial"}],
    })
    assert out["stop_reason"] == "refusal"
    assert "declined" in out["response"] and "cyber" in out["response"] and "partial" not in out["response"]


def test_refusal_without_details():
    out = _anthropic_answer({"stop_reason": "refusal", "stop_details": None, "content": []})
    assert out["stop_reason"] == "refusal" and "declined" in out["response"]


def test_output_limit_reached_inside_thinking():
    out = _anthropic_answer({"stop_reason": "max_tokens", "content": [
        {"type": "thinking", "thinking": "", "signature": "sig"},
    ]})
    assert out["stop_reason"] == "max_tokens" and "output limit" in out["response"]


def test_output_limit_keeps_the_partial_answer():
    out = _anthropic_answer({"stop_reason": "max_tokens", "content": [{"type": "text", "text": "Half an ans"}]})
    assert out["response"].startswith("Half an ans") and "output limit" in out["response"]


def test_empty_answer_is_named():
    assert "no text" in _anthropic_answer({"stop_reason": "end_turn", "content": []})["response"]


# ── Chat-completions payload (OpenRouter, OpenAI direct) ─────────────────────


@pytest.mark.parametrize("provider, model", [
    ("openrouter", "test/model"),
    ("openrouter", "openai/gpt-4o"),
    ("openrouter", "google/gemini-3.8-flash"),
    ("openai", "gpt-4o"),
    ("openai", "gpt-4.1"),
])
def test_chat_completions_payload_unchanged_for_older_models(provider, model):
    assert _openai_compat_payload(model, MSGS, TOOLS, provider) == {
        "model": model, "messages": MSGS, "max_tokens": 2048, "temperature": 0.7, "tools": TOOLS,
    }
    assert _openai_compat_payload(model, MSGS, TOOLS, provider, final=True) == {
        "model": model, "messages": MSGS, "max_tokens": 2048, "temperature": 0.7,
    }


def test_openrouter_claude_4_keeps_temperature_and_sends_no_reasoning():
    assert _openai_compat_payload("anthropic/claude-sonnet-4.6", MSGS, TOOLS, "openrouter") == {
        "model": "anthropic/claude-sonnet-4.6", "messages": MSGS, "max_tokens": 16000,
        "temperature": 0.7, "tools": TOOLS,
    }


@pytest.mark.parametrize("model", ["anthropic/claude-sonnet-5.5", "anthropic/claude-haiku-5.5"])
def test_openrouter_claude_5_sends_reasoning_effort_and_no_temperature(model):
    assert _openai_compat_payload(model, MSGS, TOOLS, "openrouter") == {
        "model": model, "messages": MSGS, "max_tokens": 16000,
        "reasoning": {"effort": "medium"}, "tools": TOOLS,
    }
    final = _openai_compat_payload(model, MSGS, TOOLS, "openrouter", final=True)
    assert final["tools"] == TOOLS and final["tool_choice"] == "none"


def test_chat_completions_answer():
    ok = {"finish_reason": "stop", "message": {"content": "Done.", "reasoning": "private"}}
    assert _openai_compat_answer(ok) == {"response": "Done."}
    cut = {"finish_reason": "length", "message": {"content": None}}
    assert _openai_compat_answer(cut)["stop_reason"] == "max_tokens"
    for refused in ({"finish_reason": "content_filter", "message": {"content": "x"}},
                    {"finish_reason": "stop", "native_finish_reason": "refusal", "message": {"content": ""}}):
        assert _openai_compat_answer(refused)["stop_reason"] == "refusal"


def test_openrouter_openai_reasoning_model_drops_temperature():
    assert _openai_compat_payload("openai/gpt-6-luna", MSGS, TOOLS, "openrouter") == {
        "model": "openai/gpt-6-luna", "messages": MSGS, "max_tokens": 25000, "tools": TOOLS,
    }


# ── OpenAI Responses payload ─────────────────────────────────────────────────

RESPONSES_TOOLS = [{
    "type": "function", "name": "list_workflows", "description": "List workflows.",
    "parameters": {"type": "object", "properties": {}}, "strict": False,
}]


@pytest.mark.parametrize("model, surface", [
    ("gpt-6-luna", "responses"),
    ("gpt-6.1-sol", "responses"),
    ("gpt-5.1", "responses"),
    ("gpt-5.3-codex", "responses"),
    ("o3-mini", "responses"),
    ("codex-mini-latest", "responses"),
    ("gpt-4o", "chat_completions"),
    ("gpt-4.1-mini", "chat_completions"),
    ("text-embedding-3-small", "embeddings"),
    ("", "chat_completions"),
])
def test_api_surface(model, surface):
    assert providers._api_surface_for(model) == surface


@pytest.mark.parametrize("model", ["gpt-6-luna", "gpt-6.1-sol", "gpt-5.1"])
def test_responses_payload_current_models_carry_flat_tools(model):
    payload = _openai_responses_payload(model, MSGS, TOOLS)
    assert payload == {"model": model, "input": MSGS, "max_output_tokens": 25000, "tools": RESPONSES_TOOLS}
    # No chat-completions field and no sampling parameter.
    assert not {"messages", "max_tokens", "max_completion_tokens", "temperature", "top_p"} & payload.keys()
    final = _openai_responses_payload(model, MSGS, TOOLS, final=True)
    assert final["tools"] == RESPONSES_TOOLS and final["tool_choice"] == "none"


@pytest.mark.parametrize("model", ["o3-mini", "codex-mini-latest"])
def test_responses_payload_older_models_unchanged(model):
    assert _openai_responses_payload(model, MSGS, TOOLS) == {
        "model": model, "input": MSGS, "max_output_tokens": 2048,
    }


def test_responses_answer():
    done = {"status": "completed", "output": [
        {"type": "reasoning", "id": "rs_1", "summary": []},
        {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Done."}]},
    ]}
    assert _openai_responses_answer(done) == {"response": "Done."}
    refused = {"status": "completed", "output": [
        {"type": "message", "role": "assistant", "content": [{"type": "refusal", "refusal": "No."}]},
    ]}
    assert _openai_responses_answer(refused)["stop_reason"] == "refusal"
    cut = {"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"},
           "output": [{"type": "reasoning", "id": "rs_1", "summary": []}]}
    out = _openai_responses_answer(cut)
    assert out["stop_reason"] == "max_tokens" and "output limit" in out["response"]


def test_openai_default_and_reviewers_are_off_the_models_shutting_down():
    from backend.modules.langgraph_agent import registry

    # https://developers.openai.com/api/docs/deprecations: shutdown 2027-01-14.
    shutting_down = {"gpt-4o", "gpt-4o-mini", "gpt-4.1", "gpt-4.1-mini"}
    default = providers.PROVIDER_DEFAULTS["openai"]
    assert default not in shutting_down
    caps = model_capabilities(default)
    assert caps.responses_api and caps.responses_tools
    reviewers = {a.reviewer_model for a in registry.all_agents() if a.reviewer_model}
    assert reviewers and not reviewers & shutting_down


# ── The tool loops ───────────────────────────────────────────────────────────


def _stub_http(monkeypatch, replies):
    """Serve `replies` in order and record every request body."""
    sent = []

    class _Resp:
        status_code = 200

        def __init__(self, payload):
            self._payload = payload

        def raise_for_status(self):
            return None

        def json(self):
            return self._payload

    class _Client:
        def __init__(self, *a, **kw):
            sent.append({"timeout": kw.get("timeout")})

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, headers=None, json=None):
            sent[-1].update(url=url, body=json, headers=headers)
            return _Resp(replies[min(len(sent), len(replies)) - 1])

    monkeypatch.setattr(providers.httpx, "AsyncClient", _Client)
    return sent


@pytest.fixture
def _tool_stub(monkeypatch):
    async def _run(tool_name, args, mcp_tool_map, pending, installation=False):
        return "tool output"

    monkeypatch.setattr(providers, "_dispatch_tool", _run)


THINKING = {"type": "thinking", "thinking": "", "signature": "sig-1"}
TOOL_USE = {"type": "tool_use", "id": "toolu_1", "name": "list_workflows", "input": {}}


async def test_anthropic_loop_replays_thinking_and_answers_with_text_only(monkeypatch, _tool_stub):
    sent = _stub_http(monkeypatch, [
        {"stop_reason": "tool_use", "content": [THINKING, TOOL_USE],
         "usage": {"input_tokens": 10, "output_tokens": 5}},
        {"stop_reason": "end_turn", "content": [THINKING, {"type": "text", "text": "Two workflows."}],
         "usage": {"input_tokens": 20, "output_tokens": 7}},
    ])
    cfg = {"provider": "anthropic", "model": "claude-sonnet-5-5", "api_key": "k"}
    result = await providers._chat_anthropic([{"role": "user", "content": "how many?"}], "sys", cfg)

    assert result["response"] == "Two workflows."
    assert result["usage"] == {"input_tokens": 30, "output_tokens": 12}
    first, second = sent[0]["body"], sent[1]["body"]
    assert first["max_tokens"] == 16000 and first["output_config"] == {"effort": "medium"}
    assert "temperature" not in first and sent[0]["timeout"] == providers.LONG_TIMEOUT
    # Round two carries the assistant turn exactly as returned, then the tool result.
    assert second["messages"][-2] == {"role": "assistant", "content": [THINKING, TOOL_USE]}
    assert second["messages"][-1]["content"][0]["type"] == "tool_result"
    assert second["tools"] == first["tools"] and second["system"] == first["system"]


async def test_anthropic_loop_returns_the_refusal_message(monkeypatch, _tool_stub):
    _stub_http(monkeypatch, [{
        "stop_reason": "refusal", "stop_details": {"type": "refusal", "category": "bio"},
        "content": [], "usage": {"input_tokens": 3, "output_tokens": 0},
    }])
    cfg = {"provider": "anthropic", "model": "claude-haiku-5-5", "api_key": "k"}
    result = await providers._chat_anthropic([{"role": "user", "content": "x"}], "sys", cfg)
    assert "error" not in result and result["stop_reason"] == "refusal" and "bio" in result["response"]


async def test_openrouter_loop_sends_the_family_shape(monkeypatch, _tool_stub):
    sent = _stub_http(monkeypatch, [{
        "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "Hello."}}],
        "usage": {"prompt_tokens": 4, "completion_tokens": 2},
    }])
    cfg = {"provider": "openrouter", "model": "anthropic/claude-sonnet-5.5", "api_key": "k"}
    result = await providers._dispatch_chat([{"role": "user", "content": "hi"}], "sys", cfg)
    body = sent[0]["body"]
    assert result["response"] == "Hello."
    assert body["reasoning"] == {"effort": "medium"} and body["max_tokens"] == 16000
    assert "temperature" not in body
    # The referer names this product's repository, as the fleet runner's does.
    from backend.modules.langgraph_agent import runner

    assert sent[0]["headers"]["HTTP-Referer"] == runner.OPENROUTER_HEADERS["HTTP-Referer"]
    assert sent[0]["headers"]["HTTP-Referer"] == "https://github.com/joelemieux66/n8n-agency"


REASONING_ITEM = {"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "enc"}
FUNCTION_CALL = {"type": "function_call", "id": "fc_1", "call_id": "call_1",
                 "name": "list_workflows", "arguments": "{}"}


async def test_responses_loop_round_trips_a_function_call(monkeypatch, _tool_stub):
    sent = _stub_http(monkeypatch, [
        {"status": "completed", "output": [REASONING_ITEM, FUNCTION_CALL],
         "usage": {"input_tokens": 10, "output_tokens": 5}},
        {"status": "completed", "output": [
            {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Two workflows."}]},
        ], "usage": {"input_tokens": 20, "output_tokens": 7}},
    ])
    cfg = {"provider": "openai", "model": "gpt-6-luna", "api_key": "k"}
    result = await providers._dispatch_chat([{"role": "user", "content": "how many?"}], "sys", cfg)

    assert result["response"] == "Two workflows." and result["api_surface"] == "responses"
    assert result["usage"] == {"input_tokens": 30, "output_tokens": 12}
    assert result["pending_actions"] == []
    first, second = sent[0], sent[1]
    assert first["url"] == "https://api.openai.com/v1/responses"
    assert first["body"]["tools"][0]["name"] and first["body"]["max_output_tokens"] == 25000
    # Round two: the output items as returned, then the result under the same call_id.
    assert second["body"]["input"][-3:] == [
        REASONING_ITEM, FUNCTION_CALL,
        {"type": "function_call_output", "call_id": "call_1", "output": "tool output"},
    ]
    assert second["body"]["tools"] == first["body"]["tools"]


async def test_responses_loop_ends_with_a_tool_less_round(monkeypatch, _tool_stub):
    monkeypatch.setattr(providers, "MAX_TOOL_ROUNDS", 2)
    sent = _stub_http(monkeypatch, [
        {"status": "completed", "output": [FUNCTION_CALL]},
        {"status": "completed", "output": [FUNCTION_CALL]},
        {"status": "completed", "output": [
            {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Summary."}]},
        ]},
    ])
    cfg = {"provider": "openai", "model": "gpt-6-luna", "api_key": "k"}
    result = await providers._chat_openai_responses([{"role": "user", "content": "go"}], "sys", cfg)
    assert result["response"] == "Summary." and result["truncated"] is True
    assert len(sent) == 3 and sent[2]["body"]["tool_choice"] == "none"
    assert "tool_choice" not in sent[1]["body"]


async def test_responses_http_error_is_classified(monkeypatch, _tool_stub):
    class _Resp:
        status_code = 429
        text = "rate limited"

    class _Client:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, *a, **kw):
            return _Resp()

    monkeypatch.setattr(providers.httpx, "AsyncClient", _Client)
    cfg = {"provider": "openai", "model": "gpt-6-luna", "api_key": "k"}
    result = await providers._chat_openai_responses([{"role": "user", "content": "go"}], "sys", cfg)
    assert result["error"].startswith("HTTP 429") and result["_transient"] is True
