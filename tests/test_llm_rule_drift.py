"""One table for provider quirks: every LLM stack agrees with MODEL_FAMILIES.

Three checks, none of which calls a provider:

1. Behaviour: the fleet runner, the Pydantic AI adapter and the tool-free
   completion send what the table says for every family.
2. Source: in the files that build requests, a model-rule parameter appears only
   inside the functions that read the table, and no model id is written out.
3. Copies: the two places that cannot import the table (the Studio entry point
   and the bundled YouTube module) carry rules equal to it.
"""

from __future__ import annotations

import ast
import dataclasses
import pathlib
import types

import pytest

from backend import model_defaults
from backend.modules.agents import pydantic_runner
from backend.modules.assistant import completion, providers
from backend.modules.assistant.providers import MODEL_FAMILIES, model_capabilities, output_cap
from backend.modules.langgraph_agent import runner
from backend.modules.langgraph_agent.agent.structured import RULES_KEY

ROOT = pathlib.Path(__file__).resolve().parent.parent

# One id per family prefix, the defaults, the suggestion lists, and ids with no row.
SAMPLES = sorted({
    *(prefix for prefixes, _ in MODEL_FAMILIES for prefix in prefixes),
    *model_defaults.PROVIDER_DEFAULTS.values(),
    model_defaults.CLAUDE_FAST, model_defaults.CLAUDE_DEFAULT, model_defaults.OPENAI_DEFAULT,
    *(m["id"] for lst in (providers.ANTHROPIC_MODELS, providers.OPENAI_MODELS, providers.OPENROUTER_MODELS)
      for m in lst),
    "claude-haiku-4-5-20251001", "claude-3-5-haiku-20241022", "gpt-4o", "gpt-4.1", "o3-mini",
    "google/gemini-3.8-flash", "llama3", "mistral-large",
})


# ── 1. Behaviour ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("model", SAMPLES)
def test_fleet_runner_follows_the_table(model):
    caps = model_capabilities(model)
    for provider in ("anthropic", "openai", "openrouter"):
        kw = runner.chat_model_kwargs(provider, model, 1024, "k")
        assert ("temperature" in kw) is caps.temperature, provider
        assert kw["max_tokens"] == output_cap(caps, 1024), provider
        assert kw["metadata"] == {RULES_KEY: dataclasses.asdict(caps)}, provider
    anthropic = runner.chat_model_kwargs("anthropic", model, 1024, "k")
    assert anthropic.get("effort", "") == caps.effort
    assert ("thinking" in anthropic) is (not caps.forced_tool_choice)
    openrouter = runner.chat_model_kwargs("openrouter", model, 1024, "k")
    assert openrouter.get("extra_body", {}).get("reasoning", {}).get("effort", "") == caps.effort
    openai = runner.chat_model_kwargs("openai", model, 1024, "k")
    assert openai.get("use_responses_api", False) is caps.responses_tools


def _pa_agent(system: str, name: str, settings=None):
    """A stand-in for a pydantic_ai.Agent: only what the adapter reads."""
    return types.SimpleNamespace(model=types.SimpleNamespace(system=system, model_name=name), model_settings=settings)


@pytest.mark.parametrize("model", SAMPLES)
def test_pydantic_ai_adapter_follows_the_table(model):
    caps = model_capabilities(model)
    anthropic = pydantic_runner.model_settings_for(_pa_agent("anthropic", model))
    assert "temperature" not in anthropic
    assert anthropic.get("max_tokens") == (output_cap(caps, 4096) if caps.reasoning else None)
    assert anthropic.get("anthropic_effort", "") == caps.effort
    assert ("anthropic_thinking" in anthropic) is (not caps.forced_tool_choice)
    openrouter = pydantic_runner.model_settings_for(_pa_agent("openrouter", model))
    assert openrouter.get("openrouter_reasoning", {}).get("effort", "") == caps.effort
    assert not {"anthropic_effort", "anthropic_thinking"} & openrouter.keys()
    openai = pydantic_runner.model_settings_for(_pa_agent("openai", model))
    assert set(openai) <= {"max_tokens"}


def test_pydantic_ai_adapter_keeps_the_authors_settings():
    own = {"max_tokens": 32000, "anthropic_effort": "high", "anthropic_thinking": {"type": "adaptive"}}
    assert pydantic_runner.model_settings_for(_pa_agent("anthropic", "claude-sonnet-5-5", own)) == {"max_tokens": 32000}
    small = pydantic_runner.model_settings_for(_pa_agent("anthropic", "claude-haiku-5-5", {"max_tokens": 512}))
    assert small == {"max_tokens": 16000, "anthropic_effort": "medium"}
    # Model strings and unreadable agents.
    assert pydantic_runner.model_settings_for(types.SimpleNamespace(model=model_defaults.PYDANTIC_AI_FAST)) == small
    assert pydantic_runner.model_settings_for(types.SimpleNamespace(model=None)) == {}
    assert pydantic_runner.model_settings_for(object()) == {}
    assert pydantic_runner.model_settings_for(_pa_agent("anthropic", "claude-3-5-haiku-20241022")) == {}


def test_pydantic_ai_adapter_passes_settings_to_the_run():
    import asyncio

    seen = {}

    class _Agent:
        model = types.SimpleNamespace(system="anthropic", model_name="claude-haiku-5-5")
        model_settings = None

        async def run(self, prompt, **kwargs):
            seen.update(kwargs)
            return "ok"

    assert asyncio.run(pydantic_runner._execute_agent(_Agent(), "hi", deps=None, contract=None)) == "ok"
    assert seen == {"model_settings": {"max_tokens": 16000, "anthropic_effort": "medium"}}


@pytest.mark.parametrize("model", SAMPLES)
def test_tool_free_completion_follows_the_table(model):
    caps = model_capabilities(model)
    anthropic = completion._anthropic_payload("s", "u", model, 4000)
    assert ("temperature" in anthropic) is caps.temperature
    assert anthropic.get("output_config", {}).get("effort", "") == caps.effort
    for provider in ("openai", "openrouter"):
        chat = completion._openai_compat_payload("s", "u", model, 4000, provider)
        assert ("temperature" in chat) is caps.temperature, provider
        assert chat.get("reasoning", {}).get("effort", "") == (caps.effort if provider == "openrouter" else "")
        assert "tools" not in chat
    responses = completion._openai_responses_payload("s", "u", model, 4000)
    assert set(responses) == {"model", "input", "max_output_tokens"}
    # A small request is raised for a reasoning model and never passes the bridge ceiling.
    first = completion._cap(model, 200)
    assert first == (min(caps.max_tokens, completion.HARD_MAX_TOKENS) if caps.reasoning else 200)


async def test_tool_free_completion_picks_the_api_from_the_table(monkeypatch):
    sent = []

    async def _post(url, headers, payload):
        sent.append((url, payload))
        if url.endswith("/responses"):
            return {"status": "completed", "output": [
                {"type": "reasoning", "id": "rs_1", "summary": []},
                {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "done"}]}]}
        if "anthropic" in url:
            return {"stop_reason": "end_turn", "content": [
                {"type": "thinking", "thinking": "", "signature": "sig"}, {"type": "text", "text": "done"}]}
        return {"choices": [{"message": {"content": "done"}}]}

    monkeypatch.setattr(completion, "_post", _post)
    for provider, model in (("openai", "gpt-6-luna"), ("openai", "gpt-4o"), ("openai", "o3-mini"),
                            ("anthropic", "claude-sonnet-5-5"), ("openrouter", "anthropic/claude-haiku-5.5")):
        monkeypatch.setattr(completion, "_resolved_config",
                            lambda p=provider, m=model: {"provider": p, "model": m, "api_key": "k"})
        assert await completion.complete("s", "u", max_tokens=200) == "done"
        url, payload = sent[-1]
        caps = model_capabilities(model)
        assert url.endswith("/responses") is (provider == "openai" and caps.responses_api), model
        assert "temperature" not in payload or caps.temperature
        sent_cap = payload.get("max_tokens", payload.get("max_output_tokens"))
        assert sent_cap == completion._cap(model, 200), model


async def test_tool_free_completion_names_a_refusal(monkeypatch):
    async def _post(url, headers, payload):
        return {"stop_reason": "refusal", "stop_details": {"type": "refusal", "category": "cyber"}, "content": []}

    monkeypatch.setattr(completion, "_post", _post)
    monkeypatch.setattr(completion, "_resolved_config",
                        lambda: {"provider": "anthropic", "model": "claude-sonnet-5-5", "api_key": "k"})
    with pytest.raises(completion.CompletionError, match="declined"):
        await completion.complete("s", "u")


# ── 2. Source: rule parameters live in the table readers only ────────────────

# Request parameters whose value depends on the model family.
RULE_PARAMS = {
    "temperature", "top_p", "top_k", "thinking", "effort", "reasoning", "reasoning_effort", "output_config",
    "tool_choice", "use_responses_api", "max_completion_tokens", "max_output_tokens", "extra_body",
    "anthropic_effort", "anthropic_thinking", "openrouter_reasoning",
}

# file -> functions allowed to set a rule parameter. Each must read the table.
TABLE_READERS = {
    "backend/modules/langgraph_agent/runner.py": {"chat_model_kwargs"},
    "backend/modules/agents/pydantic_runner.py": {"model_settings_for"},
    "backend/modules/assistant/completion.py": {
        "_anthropic_payload", "_openai_compat_payload", "_openai_responses_payload"},
    "backend/modules/agents/builder.py": set(),
    "backend/modules/agents/router.py": set(),
    "backend/modules/agents/workflows/health_check/__init__.py": set(),
    "backend/modules/agents/workflows/error_analyzer/__init__.py": set(),
    "backend/modules/langgraph_agent/registry.py": set(),
    "backend/modules/langgraph_agent/vault_agents.py": set(),
    "backend/modules/langgraph_agent/router.py": set(),
    "backend/modules/langgraph_agent/tools_local.py": set(),
    # The Studio entry point holds a declared copy ("" is its module-level dict), compared in section 3.
    "backend/modules/langgraph_agent/agent/studio.py": {"llm_kwargs", ""},
}
# Builders whose rule parameter is the API's own field name, not a per-family choice.
SHAPE_ONLY = {"_openai_responses_payload"}
AGENT_DIR = ROOT / "backend/modules/langgraph_agent/agent"
for _path in sorted(AGENT_DIR.rglob("*.py")):
    TABLE_READERS.setdefault(_path.relative_to(ROOT).as_posix(), set())

# What counts as reading the table, per reader.
TABLE_NAMES = {"model_capabilities", "caps", "DEFAULT_MODEL_RULES"}

# String literals that are a model id or a model-family prefix.
MODEL_ID_PREFIXES = ("claude-", "anthropic/", "anthropic:", "openai/", "openai:", "gpt-", "o1", "o3", "o4", "chatgpt-")
# file -> functions (or "" for module level) where such literals are expected.
MODEL_ID_HOMES = {
    # OpenRouter id translation and the run cost estimate match on vendor prefixes.
    "backend/modules/langgraph_agent/runner.py": {"openrouter_model_id", ""},
    "backend/modules/langgraph_agent/agent/studio.py": {""},
}


def _enclosing(tree: ast.AST) -> dict[ast.AST, str]:
    """node -> name of the outermost function that contains it ("" at module level)."""
    owner: dict[ast.AST, str] = {}

    def visit(node: ast.AST, fn: str) -> None:
        for child in ast.iter_child_nodes(node):
            name = fn
            if not fn and isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                name = child.name
            owner[child] = name
            visit(child, name)

    visit(tree, "")
    return owner


def _rule_param_sites(tree: ast.AST) -> list[tuple[str, str, int]]:
    """(function, parameter, line) for every place a rule parameter is set."""
    owner = _enclosing(tree)
    sites = []
    for node in ast.walk(tree):
        names: list[str] = []
        if isinstance(node, ast.keyword) and node.arg in RULE_PARAMS:
            names = [node.arg]
        elif isinstance(node, ast.Dict):
            names = [k.value for k in node.keys
                     if isinstance(k, ast.Constant) and isinstance(k.value, str) and k.value in RULE_PARAMS]
        elif isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store):
            key = node.slice
            if isinstance(key, ast.Constant) and key.value in RULE_PARAMS:
                names = [key.value]
        for name in names:
            line = getattr(node, "lineno", None) or getattr(getattr(node, "value", None), "lineno", 0)
            sites.append((owner.get(node, ""), name, line))
    return sites


@pytest.mark.parametrize("rel", sorted(TABLE_READERS))
def test_rule_parameters_are_set_only_where_the_table_is_read(rel):
    source = (ROOT / rel).read_text(encoding="utf-8")
    tree = ast.parse(source)
    allowed = TABLE_READERS[rel]
    stray = [(fn, name, line) for fn, name, line in _rule_param_sites(tree) if fn not in allowed]
    assert not stray, (
        f"{rel} sets a model-family request parameter outside {sorted(allowed) or 'any function'}: {stray}. "
        "Derive it from providers.model_capabilities instead."
    )
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in allowed - SHAPE_ONLY:
            used = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
            assert used & TABLE_NAMES, f"{rel}:{node.name} sets rule parameters without reading the table"


def _is_docstring(node: ast.Constant, parents: dict[ast.AST, ast.AST]) -> bool:
    expr = parents.get(node)
    if not isinstance(expr, ast.Expr):
        return False
    body = getattr(parents.get(expr), "body", None)
    return bool(body) and body[0] is expr


@pytest.mark.parametrize("rel", sorted(TABLE_READERS))
def test_no_model_id_is_written_out_in_a_request_builder(rel):
    tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
    owner = _enclosing(tree)
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
    homes = MODEL_ID_HOMES.get(rel, set())
    stray = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
            continue
        text = node.value.strip().lower()
        if not text.startswith(MODEL_ID_PREFIXES) or " " in text or _is_docstring(node, parents):
            continue
        if owner.get(node, "") not in homes:
            stray.append((owner.get(node, ""), node.value, node.lineno))
    assert not stray, f"{rel} writes a model id out: {stray}. Read it from backend.model_defaults."


# ── 3. The two copies that cannot import the table ───────────────────────────


def _literal(tree: ast.Module, name: str):
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            return ast.literal_eval(node.value)
    raise AssertionError(f"{name} not found")


def test_studio_copy_matches_the_table():
    tree = ast.parse((AGENT_DIR / "studio.py").read_text(encoding="utf-8"))
    model = _literal(tree, "DEFAULT_MODEL")
    rules = _literal(tree, "DEFAULT_MODEL_RULES")
    assert model == model_defaults.CLAUDE_FAST
    row = dataclasses.asdict(model_capabilities(model))
    assert rules == {k: row[k] for k in rules}
    assert {"max_tokens", "temperature", "effort", "structured_output"} <= rules.keys()
    assert row["forced_tool_choice"], "Studio sets no thinking; its default model must take a forced tool"


def _youtube_rules():
    """The bundled module's own `_rules`, loaded without importing its package."""
    source = (ROOT / "modules/youtube-research/llm.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    namespace = {"_FAMILIES": _literal(tree, "_FAMILIES"), "_DEFAULT_RULES": _literal(tree, "_DEFAULT_RULES")}
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_rules")
    exec(compile(ast.Module(body=[fn], type_ignores=[]), "youtube-research/llm.py", "exec"), namespace)  # noqa: S102
    return namespace["_rules"]


@pytest.mark.parametrize("model", SAMPLES + ["", "anthropic/claude-sonnet-5.5:batch", "ft:gpt-4o-2024-08-06:acme::x"])
def test_youtube_module_copy_matches_the_table(model):
    row = dataclasses.asdict(model_capabilities(model))
    rules = _youtube_rules()(model)
    assert rules == {k: row[k] for k in rules}, model
    assert set(rules) == {"temperature", "reasoning", "effort", "max_tokens", "responses_api"}
