"""The model ids the app picks for itself live in one module, and the UI reads them from the API."""

from __future__ import annotations

import pathlib
import re

import pytest

from backend import model_defaults, pricing
from backend.modules.assistant import providers
from backend.modules.assistant.providers import model_capabilities

ROOT = pathlib.Path(__file__).resolve().parent.parent

CURRENT_CLAUDE = {"claude-fable-5-2", "claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"}


def test_defaults_are_current_ids():
    assert {model_defaults.CLAUDE_FAST, model_defaults.CLAUDE_DEFAULT} <= CURRENT_CLAUDE
    assert model_defaults.OPENAI_DEFAULT == "gpt-6-luna"
    assert model_defaults.PROVIDER_DEFAULTS == {
        "openrouter": "anthropic/claude-sonnet-5.5", "openai": "gpt-6-luna",
        "anthropic": "claude-sonnet-5-5", "ollama": "llama3",
    }
    assert providers.PROVIDER_DEFAULTS is model_defaults.PROVIDER_DEFAULTS
    assert model_defaults.as_dict() == {
        "providers": model_defaults.PROVIDER_DEFAULTS, "agent": "claude-haiku-5-5",
        "agent_write": "claude-sonnet-5-5", "agent_pydantic_ai": "anthropic:claude-haiku-5-5",
        "reviewer": "gpt-6-luna",
    }


def test_suggestion_lists_hold_only_current_first_party_ids():
    assert {m["id"] for m in providers.ANTHROPIC_MODELS} == CURRENT_CLAUDE
    assert providers.ANTHROPIC_MODELS[0]["id"] == model_defaults.PROVIDER_DEFAULTS["anthropic"]
    assert providers.OPENAI_MODELS[0]["id"] == model_defaults.PROVIDER_DEFAULTS["openai"]
    assert providers.OPENROUTER_MODELS[0]["id"] == model_defaults.PROVIDER_DEFAULTS["openrouter"]
    for m in providers.OPENAI_MODELS:
        caps = model_capabilities(m["id"])
        assert caps.responses_api and caps.responses_tools, m["id"]
    claude_on_openrouter = {m["id"] for m in providers.OPENROUTER_MODELS if m["id"].startswith("anthropic/")}
    assert claude_on_openrouter == {
        "anthropic/claude-sonnet-5.5", "anthropic/claude-haiku-5.5", "anthropic/claude-opus-5.5",
        "anthropic/claude-fable-5.2"}


def test_every_agent_runs_on_a_default_from_the_module():
    from backend.modules.langgraph_agent import registry

    allowed = {model_defaults.CLAUDE_FAST, model_defaults.CLAUDE_DEFAULT}
    for agent in registry.all_agents():
        if agent.source != "builtin":
            continue
        assert agent.default_model in allowed, agent.id
        if agent.reviewer_provider:
            assert agent.reviewer_model == model_defaults.OPENAI_DEFAULT, agent.id
    writers = {a.id: a.default_model for a in registry.all_agents()
               if a.id in ("remediator", "incident-pipeline", "autonomous-incident-pipeline")}
    assert set(writers.values()) == {model_defaults.CLAUDE_DEFAULT} and len(writers) == 3


async def test_model_defaults_route(install_admin_client):
    r = await install_admin_client.get("/api/assistant/model-defaults")
    assert r.status_code == 200
    assert r.json() == model_defaults.as_dict()


@pytest.mark.parametrize("provider", ["anthropic", "openai", "openrouter", "ollama"])
async def test_models_route_names_the_provider_default(install_admin_client, monkeypatch, provider):
    async def listed(p):
        return {"models": [], "source": "fallback"}

    async def ollama(url):
        return []

    monkeypatch.setattr(providers, "list_provider_models", listed)
    monkeypatch.setattr(providers, "list_ollama_models", ollama)
    r = await install_admin_client.get("/api/assistant/models", params={"provider": provider})
    assert r.status_code == 200
    assert r.json()["default"] == model_defaults.PROVIDER_DEFAULTS[provider]


async def test_models_route_unknown_provider_has_no_default(install_admin_client):
    r = await install_admin_client.get("/api/assistant/models", params={"provider": "nope"})
    assert r.json() == {"models": [], "provider": "nope", "source": "fallback", "default": ""}


# ── Price book ───────────────────────────────────────────────────────────────


@pytest.fixture()
def _bundled_prices_only(tmp_path, monkeypatch):
    monkeypatch.setattr(pricing, "PRICE_BOOK_FILE", tmp_path / "price_book.json")
    monkeypatch.setattr(pricing, "_cache", None)


def test_haiku_5_5_has_its_own_price(_bundled_prices_only):
    for model in ("claude-haiku-5-5", "anthropic/claude-haiku-5.5", "anthropic:claude-haiku-5-5"):
        p = pricing.price_for(model)
        assert (p["in"], p["out"], p["source"]) == (0.1, 0.5, "bundled"), model
        # No verified cache rate: the row carries none.
        assert "cache_read" not in p
    assert pricing.price_for("claude-haiku-4-5")["in"] == 1.0


@pytest.mark.parametrize("model,price_in", [
    ("claude-sonnet-4-6", 3.0), ("claude-haiku-4-5-20251001", 1.0), ("claude-opus-4-1", 15.0),
    ("claude-3-5-haiku-20241022", 0.8), ("gpt-4o", 2.5), ("gpt-4.1-mini", 0.4), ("gpt-5", 1.25),
])
def test_history_stays_priced(_bundled_prices_only, model, price_in):
    assert pricing.price_for(model)["in"] == price_in


def test_a_model_with_no_known_price_has_none(_bundled_prices_only):
    # gpt-6-luna has no bundled row; it is priced from the fetched table or not at all.
    assert pricing.price_for(model_defaults.OPENAI_DEFAULT) is None
    assert pricing.estimate_cost(model_defaults.OPENAI_DEFAULT, {"input": 1000, "output": 1000}) is None


# ── Older ids do not come back as a default or a suggestion ──────────────────

OLDER_ID = re.compile(
    r"claude-(?:3|opus-4|sonnet-4|haiku-4|instant|2)[\w.]*(?:-[\w.]+)*|gpt-(?:3\.5|4|5)[\w.]*(?:-[\w.]+)*")
SCANNED = (("backend", "*.py"), ("frontend", "*.js"), ("frontend", "*.html"), ("modules", "*.py"),
           ("modules", "*.js"), ("modules", "*.json"), ("install", "*"), ("deploy", "*"))
SKIPPED_PARTS = {"_vendor", "tests", "node_modules", "__pycache__", "vs"}

# file -> older ids it may name, and why.
OLDER_ID_HOMES = {
    # History must stay priced.
    "backend/pricing.py": None,
    # Family prefixes and labels of the request-rule table, and prose naming the API surface.
    "backend/modules/assistant/providers.py": {
        "claude-opus-4-7", "claude-opus-4-8", "claude-opus-4", "claude-sonnet-4", "claude-haiku-4", "claude-opus-4.7",
        "gpt-5", "gpt-5.x"},
    # The module's hand copy of the same prefixes.
    "modules/youtube-research/llm.py": {
        "claude-opus-4-7", "claude-opus-4-8", "claude-opus-4", "claude-sonnet-4", "claude-haiku-4", "gpt-5"},
    # Comments describing a saved config from an old version.
    "frontend/js/views/settings.js": {"gpt-4o"},
}


def _scanned_files():
    seen = set()
    for top, pattern in SCANNED:
        for path in (ROOT / top).rglob(pattern):
            if path.is_file() and not SKIPPED_PARTS & set(path.parts) and path.suffix not in (".png", ".woff2"):
                seen.add(path)
    return sorted(seen)


def test_older_model_ids_appear_only_where_listed():
    stray = []
    for path in _scanned_files():
        rel = path.relative_to(ROOT).as_posix()
        allowed = OLDER_ID_HOMES.get(rel, set())
        if allowed is None:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for n, line in enumerate(text.splitlines(), 1):
            for hit in OLDER_ID.findall(line):
                if hit.rstrip(".-") not in allowed:
                    stray.append(f"{rel}:{n}: {hit}")
    assert not stray, (
        "An older model id is back in app code. Use backend.model_defaults, or list the file in "
        "OLDER_ID_HOMES with the reason:\n" + "\n".join(stray))
