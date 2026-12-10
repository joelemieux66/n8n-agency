"""Tests for backend.modules.assistant.providers — LLM provider routing with mocked HTTP."""

from unittest.mock import AsyncMock, patch

import httpx

from backend.modules.assistant.providers import (
    ANTHROPIC_MODELS,
    OPENAI_MODELS,
    OPENROUTER_MODELS,
    PROVIDER_DEFAULTS,
    _default_system_prompt,
    default_codelab_instructions,
    get_assistant_config,
    list_ollama_models,
)


class TestModelLists:
    def test_openrouter_models_not_empty(self):
        assert len(OPENROUTER_MODELS) > 0
        for m in OPENROUTER_MODELS:
            assert "id" in m
            assert "name" in m

    def test_openai_models_not_empty(self):
        assert len(OPENAI_MODELS) > 0

    def test_anthropic_models_not_empty(self):
        assert len(ANTHROPIC_MODELS) > 0

    def test_provider_defaults(self):
        assert "openrouter" in PROVIDER_DEFAULTS
        assert "openai" in PROVIDER_DEFAULTS
        assert "anthropic" in PROVIDER_DEFAULTS
        assert "ollama" in PROVIDER_DEFAULTS

    def test_defaults_are_in_fallback_lists(self):
        lists = {"openrouter": OPENROUTER_MODELS, "openai": OPENAI_MODELS, "anthropic": ANTHROPIC_MODELS}
        for provider, models in lists.items():
            assert PROVIDER_DEFAULTS[provider] in {m["id"] for m in models}, provider

    def test_no_retired_ids_in_defaults_or_fallbacks(self):
        # Retired per the provider deprecation pages (checked 2026-11-23), or never
        # published. A fresh install must not default to a model that 404s.
        retired = {
            "claude-sonnet-4-20250514", "claude-opus-4-20250514", "claude-haiku-4-20250414",
            "claude-3-7-sonnet-latest", "claude-3-5-haiku-latest", "claude-opus-4-1",
            "anthropic/claude-sonnet-4", "anthropic/claude-haiku-4",
            "google/gemini-2.5-flash-preview", "google/gemini-2.5-pro-preview",
            "gpt-4.1-nano", "o3-mini", "o1-mini",
        }
        ids = {m["id"] for m in OPENROUTER_MODELS + OPENAI_MODELS + ANTHROPIC_MODELS}
        ids |= set(PROVIDER_DEFAULTS.values())
        assert not ids & retired


class TestDefaultSystemPrompt:
    def test_prompt_is_string(self):
        prompt = _default_system_prompt()
        assert isinstance(prompt, str)
        assert len(prompt) > 100

    def test_prompt_mentions_tools(self):
        prompt = _default_system_prompt()
        assert "tools" in prompt.lower()
        assert "list_executions" in prompt


class TestDefaultCodeLabInstructions:
    def test_python_runs_in_a_native_task_runner(self):
        # n8n removed Pyodide in 2.0: https://docs.n8n.io/code/code-node/
        text = default_codelab_instructions()
        assert "natively in a task runner" in text
        assert "Python runs in Pyodide" not in text


class TestGetAssistantConfig:
    def test_default_config(self, tmp_data_dir):
        cfg = get_assistant_config()
        assert cfg["provider"] == "openrouter"
        assert cfg["model"] == PROVIDER_DEFAULTS["openrouter"]

    def test_saved_config(self, tmp_data_dir):
        from backend.config import save_config
        save_config({
            "assistant": {
                "provider": "anthropic",
                "api_key": "sk-test",
                "model": "claude-opus-4-20250514",
            }
        })
        cfg = get_assistant_config()
        assert cfg["provider"] == "anthropic"
        assert cfg["api_key"] == "sk-test"
        assert cfg["model"] == "claude-opus-4-20250514"


class TestListOllamaModels:
    async def test_list_models(self):
        mock_resp = httpx.Response(
            200,
            json={"models": [{"name": "llama3"}, {"name": "codellama"}]},
            request=httpx.Request("GET", "http://test"),
        )
        with patch("httpx.AsyncClient") as mock_cls:
            instance = AsyncMock()
            instance.get.return_value = mock_resp
            mock_cls.return_value.__aenter__ = AsyncMock(return_value=instance)
            mock_cls.return_value.__aexit__ = AsyncMock(return_value=False)

            models = await list_ollama_models("http://localhost:11434")
            assert len(models) == 2
            assert models[0]["id"] == "llama3"

    async def test_list_models_offline(self):
        with patch("httpx.AsyncClient") as mock_cls:
            instance = AsyncMock()
            instance.get.side_effect = httpx.ConnectError("refused")
            mock_cls.return_value.__aenter__ = AsyncMock(return_value=instance)
            mock_cls.return_value.__aexit__ = AsyncMock(return_value=False)

            models = await list_ollama_models()
            assert models == []


class TestChatOllama:
    async def test_ollama_chat(self, tmp_data_dir):
        from backend.config import save_config
        save_config({
            "assistant": {
                "provider": "ollama",
                "model": "llama3",
                "ollama_url": "http://localhost:11434",
            }
        })

        mock_resp = httpx.Response(
            200,
            json={"message": {"content": "Hello from Ollama!"}},
            request=httpx.Request("POST", "http://test"),
        )
        with patch("httpx.AsyncClient") as mock_cls, \
             patch("backend.modules.n8n_proxy.client.list_workflows", new_callable=AsyncMock) as mock_lw:
            mock_lw.return_value = {"workflows": [{"active": True}, {"active": False}]}
            instance = AsyncMock()
            instance.post.return_value = mock_resp
            mock_cls.return_value.__aenter__ = AsyncMock(return_value=instance)
            mock_cls.return_value.__aexit__ = AsyncMock(return_value=False)

            from backend.modules.assistant.providers import chat
            result = await chat([{"role": "user", "content": "Hi"}], installation=True)
            assert result["response"] == "Hello from Ollama!"
            assert result["provider"] == "ollama"
            mock_lw.assert_awaited_once()

    async def test_ollama_error(self, tmp_data_dir):
        from backend.config import save_config
        save_config({
            "assistant": {
                "provider": "ollama",
                "model": "llama3",
                "ollama_url": "http://localhost:11434",
            }
        })

        with patch("httpx.AsyncClient") as mock_cls, \
             patch("backend.modules.n8n_proxy.client.list_workflows", new_callable=AsyncMock) as mock_lw:
            mock_lw.return_value = {"workflows": []}
            instance = AsyncMock()
            instance.post.side_effect = Exception("connection refused")
            mock_cls.return_value.__aenter__ = AsyncMock(return_value=instance)
            mock_cls.return_value.__aexit__ = AsyncMock(return_value=False)

            from backend.modules.assistant.providers import chat
            result = await chat([{"role": "user", "content": "Hi"}], installation=True)
            assert "error" in result
            mock_lw.assert_awaited_once()


class TestChatNoApiKey:
    async def test_returns_error_without_key(self, tmp_data_dir):
        from backend.config import save_config
        save_config({"assistant": {"provider": "openrouter"}})

        from backend.modules.assistant.providers import chat
        result = await chat([{"role": "user", "content": "Hi"}])
        assert "error" in result
        assert "not configured" in result["error"]
