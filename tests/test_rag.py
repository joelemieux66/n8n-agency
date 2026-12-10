"""Tests for backend.modules.assistant.rag — Qdrant RAG with mocked HTTP."""

from unittest.mock import AsyncMock, patch

import httpx

from backend.modules.assistant.rag import build_rag_context, is_rag_enabled, search


class TestIsRagEnabled:
    def test_disabled_by_default(self, tmp_data_dir):
        assert is_rag_enabled() is False

    def test_enabled_with_config(self, tmp_data_dir):
        from backend.config import save_config
        save_config({
            "assistant": {
                "qdrant_url": "http://localhost:6333",
                "qdrant_collection": "my_docs",
            }
        })
        assert is_rag_enabled() is True

    def test_disabled_without_collection(self, tmp_data_dir):
        from backend.config import save_config
        save_config({"assistant": {"qdrant_url": "http://localhost:6333"}})
        assert is_rag_enabled() is False


class TestSearch:
    async def test_search_returns_results(self, tmp_data_dir):
        from backend.config import save_config
        save_config({
            "assistant": {
                "qdrant_url": "http://localhost:6333",
                "qdrant_collection": "docs",
            }
        })

        mock_resp = httpx.Response(
            200,
            json={
                "result": {
                    "points": [
                        {"payload": {"text": "n8n is a workflow tool", "source": "docs"}},
                        {"payload": {"content": "Use webhooks for triggers", "platform": "n8n"}},
                    ]
                }
            },
            request=httpx.Request("POST", "http://test"),
        )

        with patch("httpx.AsyncClient") as mock_cls:
            instance = AsyncMock()
            instance.post.return_value = mock_resp
            mock_cls.return_value.__aenter__ = AsyncMock(return_value=instance)
            mock_cls.return_value.__aexit__ = AsyncMock(return_value=False)

            results = await search("workflow automation")
            assert len(results) == 2
            assert "n8n is a workflow tool" in results[0]["text"]

    async def test_search_disabled(self, tmp_data_dir):
        results = await search("anything")
        assert results == []

    async def test_search_qdrant_error(self, tmp_data_dir):
        from backend.config import save_config
        save_config({
            "assistant": {
                "qdrant_url": "http://localhost:6333",
                "qdrant_collection": "docs",
            }
        })

        with patch("httpx.AsyncClient") as mock_cls:
            instance = AsyncMock()
            instance.post.side_effect = httpx.ConnectError("refused")
            mock_cls.return_value.__aenter__ = AsyncMock(return_value=instance)
            mock_cls.return_value.__aexit__ = AsyncMock(return_value=False)

            results = await search("test")
            assert results == []

    async def test_search_http_error_status(self, tmp_data_dir):
        from backend.config import save_config
        save_config({
            "assistant": {
                "qdrant_url": "http://localhost:6333",
                "qdrant_collection": "docs",
            }
        })

        mock_resp = httpx.Response(
            500,
            json={"error": "internal"},
            request=httpx.Request("POST", "http://test"),
        )

        with patch("httpx.AsyncClient") as mock_cls:
            instance = AsyncMock()
            instance.post.return_value = mock_resp
            mock_cls.return_value.__aenter__ = AsyncMock(return_value=instance)
            mock_cls.return_value.__aexit__ = AsyncMock(return_value=False)

            results = await search("test")
            assert results == []


class TestBuildRagContext:
    async def test_returns_empty_when_disabled(self, tmp_data_dir):
        result = await build_rag_context("anything")
        assert result == ""

    async def test_builds_context_string(self, tmp_data_dir):
        from backend.config import save_config
        save_config({
            "assistant": {
                "qdrant_url": "http://localhost:6333",
                "qdrant_collection": "docs",
            }
        })

        mock_resp = httpx.Response(
            200,
            json={
                "result": {
                    "points": [
                        {"payload": {"text": "Webhook nodes accept POST requests", "source": "n8n-docs"}},
                    ]
                }
            },
            request=httpx.Request("POST", "http://test"),
        )

        with patch("httpx.AsyncClient") as mock_cls:
            instance = AsyncMock()
            instance.post.return_value = mock_resp
            mock_cls.return_value.__aenter__ = AsyncMock(return_value=instance)
            mock_cls.return_value.__aexit__ = AsyncMock(return_value=False)

            context = await build_rag_context("webhooks")
            assert "Relevant Documentation" in context
            assert "Webhook nodes" in context
            assert "n8n-docs" in context

    async def test_returns_empty_when_no_results(self, tmp_data_dir):
        from backend.config import save_config
        save_config({
            "assistant": {
                "qdrant_url": "http://localhost:6333",
                "qdrant_collection": "docs",
            }
        })

        mock_resp = httpx.Response(
            200,
            json={"result": {"points": []}},
            request=httpx.Request("POST", "http://test"),
        )

        with patch("httpx.AsyncClient") as mock_cls:
            instance = AsyncMock()
            instance.post.return_value = mock_resp
            mock_cls.return_value.__aenter__ = AsyncMock(return_value=instance)
            mock_cls.return_value.__aexit__ = AsyncMock(return_value=False)

            context = await build_rag_context("nothing")
            assert context == ""
