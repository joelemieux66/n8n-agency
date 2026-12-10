"""LangGraph fleet provider seam: provider choice, key lookup, OpenRouter model ids.

Pure-Python; no provider package or database needed.
"""

from __future__ import annotations

import sys
import types

import pytest

from backend.modules.langgraph_agent import runner


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in (
        "LANGGRAPH_PROVIDER", "ANTHROPIC_API_KEY", "ANTHROPIC_KEY", "OPENAI_API_KEY", "OPENAI_KEY",
        "OPENROUTER_API_KEY", "OPEN_ROUTER_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    # No secrets store hits unless a test says otherwise.
    monkeypatch.setattr("backend.config._resolve_secret_ref", lambda name: name)
    monkeypatch.setattr(runner, "_assistant_settings", lambda: {})


# ── Model ids ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("given, expected", [
    ("claude-haiku-4-5", "anthropic/claude-haiku-4.5"),
    ("claude-haiku-5-5", "anthropic/claude-haiku-5.5"),
    ("claude-sonnet-5-5", "anthropic/claude-sonnet-5.5"),
    ("claude-sonnet-4-6", "anthropic/claude-sonnet-4.6"),
    ("claude-opus-4-1", "anthropic/claude-opus-4.1"),
    ("claude-sonnet-4", "anthropic/claude-sonnet-4"),
    ("gpt-4.1", "openai/gpt-4.1"),
    ("o3-mini", "openai/o3-mini"),
    ("anthropic/claude-sonnet-4.6", "anthropic/claude-sonnet-4.6"),
    ("meta-llama/llama-3.3-70b-instruct", "meta-llama/llama-3.3-70b-instruct"),
    ("mistral-large", "mistral-large"),
    ("", ""),
])
def test_openrouter_model_id(given, expected):
    assert runner.openrouter_model_id(given) == expected


def test_effective_model_translates_only_for_openrouter():
    assert runner.effective_model("openrouter", "claude-haiku-4-5") == "anthropic/claude-haiku-4.5"
    assert runner.effective_model("anthropic", "claude-haiku-4-5") == "claude-haiku-4-5"
    assert runner.effective_model("openai", "gpt-4.1") == "gpt-4.1"


def test_price_lookup_survives_translation():
    assert runner._price_for("anthropic/claude-haiku-4.5") == runner._price_for("claude-haiku-4-5")
    assert runner._price_for("openai/gpt-4.1") == runner._price_for("gpt-4.1")
    assert runner._price_for("anthropic/claude-haiku-5.5") == runner._price_for("claude-haiku-5-5") == (0.1, 0.5)
    assert runner._price_for("claude-sonnet-5-5") == (2.0, 10.0)
    assert runner._price_for("claude-haiku-4-5") == (1.0, 5.0)


# ── Provider choice ───────────────────────────────────────────────────────────


def test_provider_defaults_to_anthropic_without_settings():
    assert runner.resolve_fleet_provider() == "anthropic"


def test_provider_follows_assistant_settings(monkeypatch):
    monkeypatch.setattr(runner, "_assistant_settings", lambda: {"provider": "openrouter"})
    assert runner.resolve_fleet_provider() == "openrouter"


def test_provider_ignores_unsupported_assistant_provider(monkeypatch):
    monkeypatch.setattr(runner, "_assistant_settings", lambda: {"provider": "ollama"})
    assert runner.resolve_fleet_provider() == "anthropic"


def test_provider_env_overrides_settings(monkeypatch):
    monkeypatch.setattr(runner, "_assistant_settings", lambda: {"provider": "openrouter"})
    monkeypatch.setenv("LANGGRAPH_PROVIDER", "openai")
    assert runner.resolve_fleet_provider() == "openai"
    monkeypatch.setenv("LANGGRAPH_PROVIDER", "bogus")
    assert runner.resolve_fleet_provider() == "openrouter"


# ── Key lookup ────────────────────────────────────────────────────────────────


def test_openrouter_key_from_env(monkeypatch):
    monkeypatch.setenv("OPEN_ROUTER_KEY", "sk-or-env")
    assert runner.resolve_provider_key("openrouter") == "sk-or-env"


def test_openrouter_key_from_secrets_store(monkeypatch):
    store = {"OPEN_ROUTER_KEY": "sk-or-store"}
    monkeypatch.setattr("backend.config._resolve_secret_ref", lambda name: store.get(name, name))
    assert runner.resolve_provider_key("openrouter") == "sk-or-store"


def test_openrouter_key_falls_back_to_assistant_settings(monkeypatch):
    monkeypatch.setattr(
        runner, "_assistant_settings",
        lambda: {"provider": "openrouter", "api_key": "sk-or-settings"},
    )
    assert runner.resolve_provider_key("openrouter") == "sk-or-settings"
    # The saved key belongs to the assistant's provider only.
    assert runner.resolve_provider_key("anthropic") == ""


def test_env_wins_over_store_and_settings(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-env")
    monkeypatch.setattr("backend.config._resolve_secret_ref", lambda name: "sk-or-store")
    monkeypatch.setattr(runner, "_assistant_settings", lambda: {"provider": "openrouter", "api_key": "sk-or-settings"})
    assert runner.resolve_provider_key("openrouter") == "sk-or-env"


def test_legacy_key_helpers_still_resolve(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_KEY", "sk-ant")
    monkeypatch.setenv("OPENAI_KEY", "sk-oai")
    assert runner.resolve_anthropic_key() == "sk-ant"
    assert runner.resolve_openai_key() == "sk-oai"


def test_missing_key_message_names_the_provider():
    msg = runner.missing_key_message("openrouter")
    assert "openrouter" in msg and "OPENROUTER_API_KEY" in msg and "OPEN_ROUTER_KEY" in msg


# ── Chat model factory ────────────────────────────────────────────────────────


def _rules(model: str) -> dict:
    """The capability row the runner attaches to a chat model, as it attaches it."""
    import dataclasses

    from backend.modules.assistant.providers import model_capabilities
    from backend.modules.langgraph_agent.agent.structured import RULES_KEY

    return {RULES_KEY: dataclasses.asdict(model_capabilities(model))}


def _fake_langchain_openai(monkeypatch):
    calls = []

    class ChatOpenAI:  # noqa: D401 - stand-in records its kwargs
        def __init__(self, **kw):
            calls.append(kw)

    monkeypatch.setitem(sys.modules, "langchain_openai", types.SimpleNamespace(ChatOpenAI=ChatOpenAI))
    return calls


def test_make_chat_model_openrouter_uses_openai_client_against_openrouter(monkeypatch):
    calls = _fake_langchain_openai(monkeypatch)
    runner.make_chat_model("openrouter", "claude-sonnet-4-6", 1024, "sk-or")
    assert calls == [{
        "model": "anthropic/claude-sonnet-4.6", "temperature": 0, "max_tokens": 1024, "api_key": "sk-or",
        "metadata": _rules("claude-sonnet-4-6"),
        "base_url": runner.OPENROUTER_BASE_URL, "default_headers": runner.OPENROUTER_HEADERS,
    }]


def test_make_chat_model_openai_keeps_default_endpoint(monkeypatch):
    calls = _fake_langchain_openai(monkeypatch)
    runner.make_chat_model("openai", "gpt-4.1", 512, "sk-oai")
    assert calls == [{"model": "gpt-4.1", "temperature": 0, "max_tokens": 512, "api_key": "sk-oai",
                      "metadata": _rules("gpt-4.1")}]


def _fake_langchain_anthropic(monkeypatch):
    calls = []

    class ChatAnthropic:  # noqa: D401 - stand-in records its kwargs
        def __init__(self, **kw):
            calls.append(kw)

    monkeypatch.setitem(sys.modules, "langchain_anthropic", types.SimpleNamespace(ChatAnthropic=ChatAnthropic))
    return calls


def test_make_chat_model_anthropic_older_model_is_unchanged(monkeypatch):
    calls = _fake_langchain_anthropic(monkeypatch)
    runner.make_chat_model("anthropic", "claude-sonnet-4-6", 4096, "sk-ant")
    assert calls == [{"model": "claude-sonnet-4-6", "temperature": 0, "max_tokens": 4096, "api_key": "sk-ant",
                      "metadata": _rules("claude-sonnet-4-6")}]


def test_make_chat_model_haiku_5_5_drops_temperature_and_raises_the_cap(monkeypatch):
    calls = _fake_langchain_anthropic(monkeypatch)
    runner.make_chat_model("anthropic", "claude-haiku-5-5", 2048, "sk-ant")
    assert calls == [{"model": "claude-haiku-5-5", "max_tokens": 16000, "api_key": "sk-ant", "effort": "medium",
                      "metadata": _rules("claude-haiku-5-5")}]


def test_chat_model_kwargs_sonnet_5_5_sets_adaptive_thinking():
    # Sonnet 5.5 rejects forced tool_choice; with thinking set LangChain binds unforced.
    assert runner.chat_model_kwargs("anthropic", "claude-sonnet-5-5", 4096, "k") == {
        "model": "claude-sonnet-5-5", "max_tokens": 16000, "api_key": "k",
        "metadata": _rules("claude-sonnet-5-5"),
        "effort": "medium", "thinking": {"type": "adaptive"},
    }


def test_chat_model_kwargs_opus_4_8_only_drops_temperature():
    assert runner.chat_model_kwargs("anthropic", "claude-opus-4-8", 4096, "k") == {
        "model": "claude-opus-4-8", "max_tokens": 4096, "api_key": "k", "metadata": _rules("claude-opus-4-8"),
    }


def test_chat_model_kwargs_keeps_a_larger_agent_cap():
    assert runner.chat_model_kwargs("anthropic", "claude-haiku-5-5", 32000, "k")["max_tokens"] == 32000


def test_chat_model_kwargs_openrouter_claude_5_sends_reasoning_in_the_body():
    assert runner.chat_model_kwargs("openrouter", "claude-haiku-5-5", 2048, "sk-or") == {
        "model": "anthropic/claude-haiku-5.5", "max_tokens": 16000, "api_key": "sk-or",
        "metadata": _rules("claude-haiku-5-5"),
        "base_url": runner.OPENROUTER_BASE_URL, "default_headers": runner.OPENROUTER_HEADERS,
        "extra_body": {"reasoning": {"effort": "medium"}},
    }


def test_make_chat_model_openai_current_model_uses_the_responses_api(monkeypatch):
    calls = _fake_langchain_openai(monkeypatch)
    runner.make_chat_model("openai", "gpt-6-luna", 4096, "sk-oai")
    assert calls == [{"model": "gpt-6-luna", "max_tokens": 25000, "api_key": "sk-oai",
                      "metadata": _rules("gpt-6-luna"), "use_responses_api": True}]


def test_chat_model_kwargs_openrouter_openai_reviewer():
    assert runner.chat_model_kwargs("openrouter", "gpt-6-luna", 4096, "sk-or") == {
        "model": "openai/gpt-6-luna", "max_tokens": 25000, "api_key": "sk-or",
        "metadata": _rules("gpt-6-luna"),
        "base_url": runner.OPENROUTER_BASE_URL, "default_headers": runner.OPENROUTER_HEADERS,
    }


def test_fleet_and_assistant_read_one_table():
    from backend.modules.assistant.providers import _anthropic_payload

    for model in ("claude-haiku-5-5", "claude-sonnet-5-5", "claude-sonnet-4-6", "claude-opus-4-8"):
        fleet = runner.chat_model_kwargs("anthropic", model, 1024, "k")
        assistant = _anthropic_payload(model, "s", [], [])
        assert fleet.get("effort") == assistant.get("output_config", {}).get("effort"), model
        assert "temperature" not in assistant  # the assistant never set one on this path


def test_builtin_agents_get_structured_output_without_a_forced_tool():
    # A model that rejects forced tool_choice must have a structured-output method that needs none.
    from backend.modules.assistant.providers import model_capabilities
    from backend.modules.langgraph_agent import registry

    for agent in registry.all_agents():
        if agent.source == "builtin":
            caps = model_capabilities(agent.default_model)
            assert caps.forced_tool_choice or caps.structured_output == "json_schema", agent.id


def test_refusal_note():
    declined = types.SimpleNamespace(response_metadata={
        "stop_reason": "refusal", "stop_details": {"type": "refusal", "category": "cyber"}})
    assert "declined" in runner._refusal_note(declined) and "cyber" in runner._refusal_note(declined)
    assert "declined" in runner._refusal_note(types.SimpleNamespace(
        response_metadata={"stop_reason": "refusal", "stop_details": None}))
    assert runner._refusal_note(types.SimpleNamespace(response_metadata={"stop_reason": "end_turn"})) == ""
    assert runner._refusal_note(object()) == ""


# ── AI Settings › Agents (fleet settings) ─────────────────────────────────────


@pytest.fixture()
def _fleet_cfg(tmp_data_dir):
    from backend.modules.langgraph_agent import settings as fleet_settings

    yield fleet_settings


def test_fleet_settings_store(_fleet_cfg):
    assert _fleet_cfg.load() == {"provider": "", "api_key_ref": "", "models": {}}
    _fleet_cfg.save(provider="openrouter", api_key_ref="$OPEN_ROUTER_FDE_API_KEY",
                    models={"error-triage": "claude-sonnet-4-6"})
    _fleet_cfg.save(models={"remediator": "gpt-4.1", "error-triage": ""})
    s = _fleet_cfg.load()
    assert s["provider"] == "openrouter" and s["models"] == {"remediator": "gpt-4.1"}
    with pytest.raises(ValueError):
        _fleet_cfg.save(provider="groq")
    with pytest.raises(ValueError):
        _fleet_cfg.save(api_key_ref="sk-raw")


def test_saved_provider_and_key_ref_win(_fleet_cfg, monkeypatch):
    monkeypatch.setenv("LANGGRAPH_PROVIDER", "openai")
    assert runner.fleet_provider() == ("openai", "env")
    _fleet_cfg.save(provider="openrouter")
    assert runner.fleet_provider() == ("openrouter", "settings")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-env")
    assert runner.resolve_provider_key("openrouter") == "sk-or-env"
    monkeypatch.setattr("backend.config._resolve_secret_ref",
                        lambda name: "sk-or-chosen" if name == "MY_ROUTER" else name)
    _fleet_cfg.save(api_key_ref="$MY_ROUTER")
    assert runner.resolve_provider_key("openrouter") == "sk-or-chosen"


def test_model_for_saved_env_default(_fleet_cfg, monkeypatch):
    from backend.modules.langgraph_agent import registry

    agent = registry.get_agent("error-triage")
    assert runner.model_for(agent) == agent.default_model
    monkeypatch.setenv(agent.model_env, "claude-sonnet-4-6")
    assert runner.model_for(agent) == "claude-sonnet-4-6"
    _fleet_cfg.save(models={"error-triage": "claude-opus-4-1"})
    assert runner.model_for(agent) == "claude-opus-4-1"
    assert runner.effective_model("openrouter", runner.model_for(agent)) == "anthropic/claude-opus-4.1"


@pytest.fixture()
def admin(monkeypatch):
    import backend.roles

    monkeypatch.setattr(backend.roles, "_admin_token_ok", lambda request: True)


async def test_fleet_settings_api(client, admin, _fleet_cfg):
    r = await client.get("/api/langgraph/settings")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["provider_effective"] in ("anthropic", "openai", "openrouter")
    assert {a["id"] for a in body["agents"]} >= {"error-triage", "remediator"}
    r = await client.put("/api/langgraph/settings", json={
        "provider": "openrouter", "api_key_ref": "$OPEN_ROUTER_KEY", "models": {"error-triage": "claude-sonnet-4-6"}})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["provider"] == "openrouter" and body["provider_source"] == "settings"
    triage = next(a for a in body["agents"] if a["id"] == "error-triage")
    assert triage["model"] == "claude-sonnet-4-6" and triage["model_effective"] == "anthropic/claude-sonnet-4.6"
    assert (await client.put("/api/langgraph/settings", json={"provider": "groq"})).status_code == 400
    assert (await client.put("/api/langgraph/settings", json={"api_key_ref": "sk-raw"})).status_code == 400
