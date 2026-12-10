"""LLM providers — OpenRouter, OpenAI, Anthropic, Ollama."""

import asyncio
import json
import logging
import os
import re
import time
from dataclasses import dataclass
from typing import Any

import httpx

from backend import audit
from backend.config import decrypt_value, load_config
from backend.model_defaults import PROVIDER_DEFAULTS
from backend.net import UnsafeProbeURL, assert_safe_probe_url, guarded_client

logger = logging.getLogger(__name__)


def _ollama_default() -> str:
    """Default Ollama base URL. Reads OLLAMA_URL env first so operators can
    point the dashboard at a host-reachable Ollama (e.g. host.docker.internal
    on Mac, a LAN address for another machine, etc.). In a Docker container the bare
    `localhost:11434` default is the container itself and almost never useful.
    """
    return os.environ.get("OLLAMA_URL", "http://localhost:11434")

TIMEOUT = 60.0
# Requests with a large output cap can run past the default.
LONG_TIMEOUT = 300.0

# Cap on assistant tool-call iterations per chat turn. Most real tasks finish
# in 2-4 rounds; "Ask AI" on workflow errors occasionally pulls execution +
# workflow + node detail which pushes into 5-7. 10 gives headroom without
# letting a stuck-in-a-loop model run wild. When the cap is hit we force one
# final tool-less summary round so the user still gets a useful response.
MAX_TOOL_ROUNDS = 10


async def _dispatch_tool(
    tool_name: str,
    args: dict,
    mcp_tool_map: dict,
    pending: list[dict],
    installation: bool = False,
) -> str:
    """Run one tool call, or turn it into a proposal for the operator to confirm.

    Shared by the OpenAI-compatible and Anthropic tool loops so the confirmation
    gate cannot be present on one provider path and missing on the other. When a
    call is gated, the model gets a "not executed" notice back as the tool result
    and `pending` collects the proposal for the response payload.
    """
    from backend.modules.assistant import approvals
    from backend.modules.assistant.mcp_client import execute_tool as mcp_execute
    from backend.modules.assistant.tools import execute_tool

    info = mcp_tool_map.get(tool_name)
    is_mcp = info is not None
    if not installation and (is_mcp or tool_name.startswith(("workspace_", "mcp_"))):
        return "This tool requires an installation administrator."
    server_id = (info or {}).get("server_id", "")
    real_name = (info or {}).get("tool_name") or tool_name

    if approvals.needs_confirmation(tool_name, is_mcp, info):
        proposal = approvals.create(
            tool_name, args, is_mcp=is_mcp, server_id=server_id, real_name=real_name,
        )
        pending.append(proposal)
        return approvals.pending_notice(tool_name)

    if is_mcp:
        return await mcp_execute(server_id, real_name, args)
    return await execute_tool(tool_name, args)


# In-memory cache for live model listings. Keyed by provider name. Cached for
# 5 minutes to avoid hammering the provider API on every dropdown open, while
# still letting newly-released models show up within a reasonable window.
# Shape: {provider: {"at": float, "models": list[dict], "key_fp": str}}
_MODEL_CACHE: dict[str, dict] = {}
_MODEL_CACHE_TTL = 300.0  # 5 minutes

# ── Model capabilities ──────────────────────────────────────────────────────
# One row per model family. Every stack that calls a model builds its request
# from it: the assistant client, the tool-free completion, the LangGraph fleet
# runner and the Pydantic AI adapter. docs/architecture.md lists the consumers.
# Sources (checked 2026-11-24):
#   https://platform.claude.com/docs/en/models/sonnet-5-5/migration-guide
#   https://platform.claude.com/docs/en/models/haiku-5-5/migration-guide
#   https://openrouter.ai/docs/guides/best-practices/reasoning-tokens
#   https://openrouter.ai/api/v1/models (supported_parameters, reasoning)
#   https://developers.openai.com/api/docs/models/gpt-6-luna
#   https://developers.openai.com/api/docs/guides/latest-model/gpt-6-astra.md
#   https://developers.openai.com/api/docs/guides/reasoning.md
#   https://developers.openai.com/api/docs/guides/function-calling.md


@dataclass(frozen=True)
class ModelCaps:
    family: str
    max_tokens: int = 2048           # output cap for one chat request
    temperature: bool = True         # False: a set temperature is rejected
    reasoning: bool = False          # reasons by default; it counts toward max_tokens
    effort: str = ""                 # effort to send; "" leaves the model default
    forced_tool_choice: bool = True  # False: tool_choice any/tool returns a 400
    responses_api: bool = False      # OpenAI direct: POST /v1/responses
    responses_tools: bool = False    # function tools are sent on that path
    structured_output: str = ""      # LangChain with_structured_output method; "" is the library default


DEFAULT_CAPS = ModelCaps("default")

# (id prefixes, caps). First match wins, so the narrower prefix comes first.
MODEL_FAMILIES: tuple[tuple[tuple[str, ...], ModelCaps], ...] = (
    (
        ("claude-sonnet-5-5", "claude-opus-5-5", "claude-fable-5-1", "claude-fable-5-2",
         "claude-mythos-5-1", "claude-mythos-5-2"),
        ModelCaps("claude-5-auto-tools", max_tokens=16000, temperature=False, reasoning=True,
                  effort="medium", forced_tool_choice=False, structured_output="json_schema"),
    ),
    (
        ("claude-sonnet-5", "claude-opus-5", "claude-haiku-5", "claude-fable-5", "claude-mythos-5"),
        ModelCaps("claude-5", max_tokens=16000, temperature=False, reasoning=True, effort="medium",
                  structured_output="json_schema"),
    ),
    (("claude-opus-4-7", "claude-opus-4-8"), ModelCaps("claude-opus-4.7", max_tokens=16000, temperature=False)),
    (("claude-opus-4", "claude-sonnet-4", "claude-haiku-4"), ModelCaps("claude-4", max_tokens=16000)),
    (
        ("gpt-5", "gpt-6"),
        ModelCaps("openai-reasoning", max_tokens=25000, temperature=False, reasoning=True,
                  responses_api=True, responses_tools=True),
    ),
    (("o1", "o3", "o4", "codex"), ModelCaps("openai-o-series", temperature=False, responses_api=True)),
)


def _family_key(model: str) -> str:
    """Model id without vendor prefix, fine-tune prefix or variant suffix, Claude versions dashed."""
    m = (model or "").strip().lower().rsplit("/", 1)[-1].removeprefix("ft:").split(":", 1)[0]
    return m.replace(".", "-") if m.startswith("claude-") else m


def model_capabilities(model: str) -> ModelCaps:
    """The request shape a model accepts. Unknown ids get the default row."""
    key = _family_key(model)
    for prefixes, caps in MODEL_FAMILIES:
        if key.startswith(prefixes):
            return caps
    return DEFAULT_CAPS


def output_cap(caps: ModelCaps, requested: int) -> int:
    """The output cap to send when a caller asks for `requested` tokens. Reasoning counts toward it."""
    return max(requested, caps.max_tokens) if caps.reasoning else requested


def _timeout_for(caps: ModelCaps) -> float:
    return LONG_TIMEOUT if caps.max_tokens > 4096 else TIMEOUT


# ── Model Lists ─────────────────────────────────────────────────────────────
# Suggestion lists only: shown when the provider's live /v1/models call is not
# possible (no key, network error). With a key the picker uses the live list.
#
# Current ids only. Every id below must be active (no announced shutdown) and
# accepted by the request this module builds for its family (MODEL_FAMILIES).
# The frontend has no copy: it reads these through GET /api/assistant/models.
# Lifecycle sources (checked 2026-11-24):
#   https://platform.claude.com/docs/en/about-claude/model-deprecations
#   https://developers.openai.com/api/docs/deprecations
#   https://openrouter.ai/api/v1/models

OPENROUTER_MODELS = [
    {"id": "anthropic/claude-sonnet-5.5", "name": "Claude Sonnet 5.5", "provider": "Anthropic"},
    {"id": "anthropic/claude-haiku-5.5", "name": "Claude Haiku 5.5", "provider": "Anthropic"},
    {"id": "anthropic/claude-opus-5.5", "name": "Claude Opus 5.5", "provider": "Anthropic"},
    {"id": "anthropic/claude-fable-5.2", "name": "Claude Fable 5.2", "provider": "Anthropic"},
    {"id": "openai/gpt-6-luna", "name": "GPT-6 Luna", "provider": "OpenAI"},
    {"id": "google/gemini-3.8-flash", "name": "Gemini 3.8 Flash", "provider": "Google"},
    {"id": "meta-llama/llama-4-maverick", "name": "Llama 4 Maverick", "provider": "Meta"},
    {"id": "meta-llama/llama-4-scout", "name": "Llama 4 Scout", "provider": "Meta"},
    {"id": "mistralai/mistral-medium-3", "name": "Mistral Medium 3", "provider": "Mistral"},
    {"id": "deepseek/deepseek-chat-v3-0324", "name": "DeepSeek V3", "provider": "DeepSeek"},
    {"id": "qwen/qwen-2.5-72b-instruct", "name": "Qwen 2.5 72B", "provider": "Qwen"},
]

OPENAI_MODELS = [
    {"id": "gpt-6-luna", "name": "GPT-6 Luna", "provider": "OpenAI"},
    {"id": "gpt-6.1-terra", "name": "GPT-6.1 Terra", "provider": "OpenAI"},
    {"id": "gpt-6.1-sol", "name": "GPT-6.1 Sol", "provider": "OpenAI"},
]

ANTHROPIC_MODELS = [
    {"id": "claude-sonnet-5-5", "name": "Claude Sonnet 5.5", "provider": "Anthropic"},
    {"id": "claude-opus-5-5", "name": "Claude Opus 5.5", "provider": "Anthropic"},
    {"id": "claude-haiku-5-5", "name": "Claude Haiku 5.5", "provider": "Anthropic"},
    {"id": "claude-fable-5-2", "name": "Claude Fable 5.2", "provider": "Anthropic"},
]

# PROVIDER_DEFAULTS (provider -> default model) is imported from backend.model_defaults.


def get_assistant_config() -> dict:
    """Get assistant config from saved config, resolving $VAR references."""
    config = load_config()
    ai = config.get("assistant", {})
    provider = ai.get("provider", "openrouter")
    return {
        "provider": provider,
        "api_key": decrypt_value(ai.get("api_key", "")),
        "model": ai.get("model", PROVIDER_DEFAULTS.get(provider, PROVIDER_DEFAULTS["openrouter"])),
        "ollama_url": ai.get("ollama_url") or _ollama_default(),
        "qdrant_url": decrypt_value(ai.get("qdrant_url", "")),
        "qdrant_collection": ai.get("qdrant_collection", ""),
        "system_prompt": ai.get("system_prompt", ""),
        "fallback_provider": ai.get("fallback_provider", ""),
        "fallback_model": ai.get("fallback_model", ""),
        "fallback_api_key": ai.get("fallback_api_key", ""),
    }


PROVIDER_KEY_MAP = {
    "anthropic": "ANTHROPIC_KEY",
    "openai": "OPEN_AI_KEY",
    "openrouter": "OPEN_ROUTER_KEY",
}


# ── Per-job (per-area) configuration ────────────────────────────────────────
# Three self-contained agents. Each has its own provider, model, instructions,
# and optional fallback. There is no global default and no instruction layering
# between jobs; the only shared baseline is the Harness AGENTS.md constitution,
# which is prepended to every job (the Harness is left intact).
JOB_SURFACES = ("codelab", "triage", "assistant")
JOB_LABELS = {"codelab": "Code Lab", "triage": "Error Triage", "assistant": "General Assistant"}
DEFAULT_JOB = "assistant"


def default_triage_instructions() -> str:
    return (
        "You are an n8n error-triage assistant inside n8n Agency. You are given a "
        "workflow error: the workflow name, the failing node, the error type, the "
        "error message, and (when available) the execution id.\n\n"
        "Explain the most likely root cause in plain language, then give specific, "
        "actionable fixes. Prefer concrete n8n steps (node settings, expressions, "
        "credentials, data shape) over generic advice. Be concise and lead with the "
        "fix. If the message is ambiguous, state the top one or two hypotheses and "
        "how to confirm each."
    )


def default_assistant_instructions() -> str:
    return _default_system_prompt()


def _default_instructions_for(surface: str) -> str:
    if surface == "codelab":
        return default_codelab_instructions()
    if surface == "triage":
        return default_triage_instructions()
    return default_assistant_instructions()


def build_jobs(ai: dict) -> dict:
    """Return the three job configs, migrating legacy global fields on read.

    Idempotent and non-destructive: reads ai['jobs'] if present and backfills
    any missing field from the legacy global config (provider/model/system_prompt/
    codelab_instructions/surface_models/fallback). Does not persist; callers that
    save do so explicitly via the /jobs endpoint.
    """
    jobs = ai.get("jobs") if isinstance(ai.get("jobs"), dict) else {}
    legacy_sm = ai.get("surface_models", {}) or {}
    g_provider = ai.get("provider", "openrouter")
    g_model = ai.get("model", "") or PROVIDER_DEFAULTS.get(g_provider, "")
    out: dict = {}
    for s in JOB_SURFACES:
        j = dict(jobs.get(s) or {})
        sm = legacy_sm.get(s) or {}
        j["provider"] = j.get("provider") or sm.get("provider") or g_provider
        j["model"] = j.get("model") or sm.get("model") or g_model
        if not j.get("instructions"):
            if s == "codelab":
                j["instructions"] = ai.get("codelab_instructions") or default_codelab_instructions()
            elif s == "assistant":
                j["instructions"] = ai.get("system_prompt") or default_assistant_instructions()
            else:
                j["instructions"] = default_triage_instructions()
        # Fallback: the legacy global fallback seeds the assistant job only.
        if "fallback_provider" not in j:
            j["fallback_provider"] = ai.get("fallback_provider", "") if s == "assistant" else ""
        if "fallback_model" not in j:
            j["fallback_model"] = ai.get("fallback_model", "") if s == "assistant" else ""
        out[s] = j
    return out


def get_job_config(surface: str) -> dict:
    """Resolve one job's config by surface. Unknown/empty surface -> assistant."""
    ai = load_config().get("assistant", {})
    jobs = build_jobs(ai)
    return jobs[surface if surface in JOB_SURFACES else DEFAULT_JOB]


def provider_key_status() -> dict:
    """Which providers have a usable key (secrets store convention, or the legacy
    global key for the saved global provider). Ollama needs no key."""
    ai = load_config().get("assistant", {})
    legacy_provider = ai.get("provider", "")
    legacy_key = bool(decrypt_value(ai.get("api_key", "")))
    status = {"ollama": True}
    for prov, name in PROVIDER_KEY_MAP.items():
        resolved = decrypt_value(f"${name}")
        has = bool(resolved) and resolved != name
        if not has and prov == legacy_provider and legacy_key:
            has = True
        status[prov] = has
    return status


def _resolve_override(cfg: dict, override: dict | None) -> dict | str:
    """Apply an {provider, model} override to a cfg dict.

    Returns the mutated cfg on success, or an error message string if the
    override can't be applied (unknown provider, missing convention secret).
    Does not mutate the caller's dict; returns a new one.
    """
    cfg = dict(cfg)
    if not override:
        return cfg
    ov_provider = override.get("provider")
    ov_model = override.get("model")
    provider_changed = bool(ov_provider) and ov_provider != cfg["provider"]

    if provider_changed:
        if ov_provider == "ollama":
            cfg["provider"] = "ollama"
            cfg["api_key"] = ""
        else:
            name = PROVIDER_KEY_MAP.get(ov_provider)
            if not name:
                return f"Unknown provider: {ov_provider}"
            resolved = decrypt_value(f"${name}")
            # decrypt_value returns the bare name when the $VAR is not found
            # in env or the secrets store.
            if not resolved or resolved == name:
                return (
                    f"{ov_provider} is not configured. "
                    f"Add ${name} in Settings > Secrets."
                )
            cfg["provider"] = ov_provider
            cfg["api_key"] = resolved

    if ov_model:
        cfg["model"] = ov_model
    elif provider_changed:
        cfg["model"] = PROVIDER_DEFAULTS.get(ov_provider, cfg["model"])

    return cfg


def _redact_key_from_reason(reason: str) -> str:
    """Remove any bearer token / API key patterns from an error reason string.

    We match common API key shapes (sk-..., long alphanumeric blobs after
    'Bearer' or 'key'). The goal is belt-and-suspenders: the _chat_* functions
    never include the key in the error string, but this runs as a final guard
    before the string is stored in the messages table or broadcast over WebSocket.
    """
    # Remove Bearer token values.
    reason = re.sub(r"Bearer\s+[A-Za-z0-9\-_./+=]{8,}", "Bearer [REDACTED]", reason)
    # Remove OpenAI/Anthropic-style secret key patterns (sk-... / sk-ant-...).
    reason = re.sub(r"\bsk-[A-Za-z0-9\-_]{8,}", "[REDACTED]", reason)
    # Remove long alphanumeric tokens that look like API keys (32+ hex/base64 chars).
    reason = re.sub(r"\b[A-Za-z0-9]{32,}\b", "[REDACTED]", reason)
    # Truncate to a safe display length.
    return reason[:200]


def _is_transient_result(result: dict) -> bool:
    """Return True when the error in a _dispatch_chat result is worth retrying.

    Transient = provider-side 5xx, HTTP 429, httpx timeout, or a response body
    containing the phrases 'rate limit' or 'overloaded' (case-insensitive).
    Fatal errors (4xx that are not 429, malformed responses, config errors) are
    NOT transient and should surface immediately to the caller.

    Relies on the `_transient` bool set by each _chat_* function on the error
    dict. Falls back to string-matching the `error` key for any error paths
    that do not set the flag.
    """
    if not result.get("error"):
        return False
    if "_transient" in result:
        return bool(result["_transient"])
    # String-match fallback for any path that didn't set _transient.
    msg = str(result.get("error", "")).lower()
    return "rate limit" in msg or "overloaded" in msg


async def _dispatch_chat(messages: list[dict], system: str, cfg: dict) -> dict[str, Any]:
    """Route to the right provider backend based on cfg['provider'] and model.

    For OpenAI-family providers (openai, openrouter), the model name decides
    whether to use /v1/chat/completions (default) or /v1/responses (gpt-5*,
    gpt-6*, codex, o1/o3/o4 per _api_surface_for). Closes AGENT-LAB-3 chat path.
    """
    provider = cfg["provider"]
    if provider != "ollama" and not cfg["api_key"]:
        return {"error": "AI assistant not configured. Add an API key in Settings."}

    if provider == "ollama":
        return await _chat_ollama(messages, system, cfg)
    elif provider == "anthropic":
        return await _chat_anthropic(messages, system, cfg)
    elif provider == "openai":
        surface = _api_surface_for(cfg.get("model", ""))
        if surface == "responses":
            return await _chat_openai_responses(
                messages, system, cfg,
                base_url="https://api.openai.com/v1/responses",
                provider_name="openai",
            )
        if surface == "embeddings":
            return {"error": "Embedding models cannot be used as chat models. Pick a chat or codex model."}
        return await _chat_openai_compat(
            messages, system, cfg,
            base_url="https://api.openai.com/v1/chat/completions",
            provider_name="openai",
        )
    else:
        # OpenRouter — default
        surface = _api_surface_for(cfg.get("model", ""))
        if surface == "embeddings":
            return {"error": "Embedding models cannot be used as chat models. Pick a chat or codex model."}
        # OpenRouter routes most providers (including codex models proxied
        # through it) via chat-completions; no separate /v1/responses endpoint.
        return await _chat_openai_compat(
            messages, system, cfg,
            base_url="https://openrouter.ai/api/v1/chat/completions",
            provider_name="openrouter",
            extra_headers={
                "HTTP-Referer": "https://github.com/joelemieux66/n8n-agency",
                "X-Title": "n8n Agency",
            },
        )


async def _installation_system_prompt(messages: list[dict], primary_cfg: dict, instructions: str | None) -> str:
    """Build the prompt with the shared harness, knowledge files and retrieval index."""
    # C3: constitution prefix — operator-authored house rules injected before
    # per-agent text.  Fail-soft: any error returns "" so chat never breaks.
    try:
        from backend.modules.assistant.baseline import loader as _constitution
        _const_text = await _constitution.render(
            tenant_id=primary_cfg.get("tenant_id", "default"),
            per_agent_overrides=primary_cfg.get("agent_overrides"),
        )
    except Exception as _e:
        logger.debug("constitution render skipped: %s", _e)
        _const_text = ""

    # Build system prompt (shared across primary + fallback).
    # Composition order per C3 spec:
    #   1. Constitution body (house rules)
    #   2. Per-agent / saved system prompt
    #   3. Environment, context, files, RAG (appended below)
    # `instructions` is the per-job system prompt the router resolved for this
    # surface (Code Lab / Error Triage / General Assistant). Legacy callers that
    # omit it get the saved global prompt.
    if instructions is not None:
        _per_agent = instructions
    else:
        _per_agent = primary_cfg["system_prompt"] or _default_system_prompt()

    system = "\n\n".join(p for p in [_const_text, _per_agent] if p)

    # Baseline environment context runs on EVERY chat so the assistant has
    # grounded facts about the user's setup regardless of per-request toggles.
    try:
        baseline = await _build_baseline_context()
    except Exception as e:
        logger.debug("baseline build raised (swallowed): %s", e)
        baseline = ""
    if baseline:
        system += f"\n\n## Environment\n{baseline}"


    # Inject knowledge files
    try:
        from pathlib import Path
        files_dir = Path("data/assistant_files")
        if files_dir.exists():
            file_blocks = []
            for f in sorted(files_dir.iterdir()):
                if f.is_file() and f.stat().st_size > 0:
                    try:
                        content = f.read_text(
                            encoding="utf-8", errors="replace"
                        )[:8000]
                        file_blocks.append(
                            f"### {f.name}\n```\n{content}\n```"
                        )
                    except Exception:
                        pass
            if file_blocks:
                system += "\n\n## Knowledge Files\n\n" + "\n\n".join(file_blocks)
    except Exception as e:
        logger.debug("File context skipped: %s", e)

    # Enrich with RAG if configured
    try:
        from backend.modules.assistant.rag import build_rag_context
        last_user_msg = next(
            (m["content"] for m in reversed(messages) if m["role"] == "user"),
            "",
        )
        if last_user_msg:
            rag_context = await build_rag_context(last_user_msg)
            if rag_context:
                system += f"\n\n{rag_context}"
    except Exception as e:
        logger.debug("RAG enrichment skipped: %s", e)

    return system


async def chat(
    messages: list[dict],
    context: str = "",
    model_override: str = "",
    override: dict | None = None,
    fallback: dict | None = None,
    surface: str = "",
    instructions: str | None = None,
    installation: bool = False,
) -> dict[str, Any]:
    """Send messages to the configured LLM. Returns {response, model, provider}.

    Overrides come in three flavors (for backward compat with Code Lab/Assistant):
      model_override: str   just swap the model id, keep provider + key.
      override: dict        full {provider, model} override. When a provider is
                            named we look up the conventional secret key for it
                            ($ANTHROPIC_KEY / $OPEN_AI_KEY / $OPEN_ROUTER_KEY). If
                            the secret is missing we return an error so the
                            caller can surface it and fall back.
      fallback: dict        optional {provider, model}. Used only if primary
                            returns an error. Resolved the same way as override.
      surface: str          identifies the calling UI ("codelab", "triage", "assistant").
      instructions: str     this surface's own system prompt (the job config the
                            router resolved). None = the saved global prompt.

    Response:
      - Normal: {response, model, provider, usage, served_by: "primary"}
      - After fallback retry: adds served_by: "fallback", primary_error: "..."
      - All failures: {error: "..."}. When fallback was attempted and also
        failed, the primary's error is returned (that is what the user asked
        for first).
    """
    base_cfg = get_assistant_config()
    if model_override:
        base_cfg["model"] = model_override

    # Resolve primary cfg.
    primary_resolved = _resolve_override(base_cfg, override)
    if isinstance(primary_resolved, str):
        # Override resolution itself failed. Don't attempt fallback because the
        # caller asked for a specific primary and we couldn't even set it up.
        return {"error": primary_resolved}

    primary_cfg = primary_resolved
    primary_cfg["installation"] = installation

    if installation:
        system = await _installation_system_prompt(messages, primary_cfg, instructions)
    else:
        system = _default_instructions_for(surface)

    if context:
        system += f"\n\n## Requested Context\n{context}"

    # Attempt primary.
    primary_result = await _dispatch_chat(messages, system, primary_cfg)
    if "error" not in primary_result:
        primary_result["served_by"] = "primary"
        return primary_result

    primary_error = primary_result.get("error", "")
    logger.info("Primary LLM failed: %s", primary_error)

    # Only attempt fallback for transient errors (5xx, 429, timeout, rate-limit
    # / overloaded body text). Fatal errors (401, 403, 400, bad config, etc.)
    # are returned immediately — falling back on an auth error wastes a call and
    # confuses the user.
    if not _is_transient_result(primary_result):
        logger.info("Primary error is not transient; skipping fallback")
        # Strip internal key before returning.
        primary_result.pop("_transient", None)
        return primary_result

    # No fallback requested, or fallback has no provider -> return primary error.
    fallback_provider = (fallback or {}).get("provider") if fallback else None
    if not fallback_provider:
        primary_result.pop("_transient", None)
        return primary_result

    # Resolve fallback cfg from a fresh base config (not primary_cfg, to avoid
    # leaking primary's api_key into a different provider).
    fb_base = get_assistant_config()
    fb_resolved = _resolve_override(fb_base, fallback)
    if isinstance(fb_resolved, str):
        logger.info("Fallback resolution failed: %s", fb_resolved)
        primary_result.pop("_transient", None)
        return primary_result
    # If a dedicated fallback key is stored, it takes precedence over the
    # convention key that _resolve_override looked up.
    _raw_fb_key = fb_base.get("fallback_api_key", "")
    if _raw_fb_key:
        fb_resolved["api_key"] = decrypt_value(_raw_fb_key)

    fallback_model_name = (fallback or {}).get("model") or fb_resolved.get("model", "")
    fb_resolved["installation"] = installation
    fb_result = await _dispatch_chat(messages, system, fb_resolved)
    if "error" in fb_result:
        logger.info("Fallback LLM also failed: %s", fb_result.get("error"))
        fb_result.pop("_transient", None)
        primary_result.pop("_transient", None)
        # Per spec, return primary's error — that's what the user asked for.
        return primary_result

    # Fallback succeeded. Broadcast a warning toast so the user knows which
    # model actually served the response. Reason is truncated and never contains
    # raw API keys (the error string from _chat_* never includes key values).
    _safe_reason = _redact_key_from_reason(primary_error)
    if installation:
        try:
            from backend.modules.messages.collector import store_message
            await store_message({
                "title": "Fallback model used",
                "body": f"Primary model failed ({_safe_reason}), used fallback {fallback_model_name}.",
                "level": "warning",
                "source": "assistant",
            })
        except Exception as _te:
            logger.debug("Failed to broadcast fallback toast: %s", _te)

    fb_result.pop("_transient", None)
    fb_result["served_by"] = "fallback"
    fb_result["primary_error"] = _safe_reason
    return fb_result


# ── OpenAI-Compatible (OpenRouter + OpenAI direct) ─────────────────────────


async def _chat_tools(cfg: dict) -> tuple[list, dict]:
    from backend.config import get_active_instance_id
    from backend.modules.assistant.mcp_client import get_all_mcp_tools
    from backend.modules.assistant.tools import TOOL_DEFINITIONS

    if not cfg.get("installation"):
        return [tool for tool in TOOL_DEFINITIONS
                if not tool["function"]["name"].startswith("workspace_")], {}
    mcp_tools, mapping = await get_all_mcp_tools(instance_id=get_active_instance_id())
    return TOOL_DEFINITIONS + mcp_tools, mapping


_NO_TEXT = "(The model returned no text. Try again or rephrase the request.)"
_REFUSAL = "The model declined this request{why}. Rephrase it, or pick another model in Settings > AI Settings."
_OUTPUT_LIMIT = "The model reached its output limit before finishing. Ask for a shorter answer or split the request."


def _answer(text: str, stop: str = "", category: str = "") -> dict[str, Any]:
    """Response fields for a finished turn. `stop` is "", "refusal" or "max_tokens"."""
    if stop == "refusal":
        why = f" (safety category: {category})" if category else ""
        return {"response": _REFUSAL.format(why=why), "stop_reason": "refusal"}
    if stop == "max_tokens":
        body = f"{text}\n\n({_OUTPUT_LIMIT})" if text.strip() else _OUTPUT_LIMIT
        return {"response": body, "stop_reason": "max_tokens"}
    return {"response": text or _NO_TEXT}


def _openai_compat_payload(model: str, messages: list[dict], tools: list,
                           provider_name: str, final: bool = False) -> dict[str, Any]:
    """Chat-completions request for one round. `final` is the tool-less summary round."""
    caps = model_capabilities(model)
    payload: dict[str, Any] = {"model": model, "messages": messages, "max_tokens": caps.max_tokens}
    if caps.temperature:
        payload["temperature"] = 0.7
    if caps.effort and provider_name == "openrouter":
        payload["reasoning"] = {"effort": caps.effort}
    if not final:
        payload["tools"] = tools
    elif caps.reasoning:
        # Replayed reasoning is tied to the tool list, so the list stays.
        payload["tools"] = tools
        payload["tool_choice"] = "none"
    return payload


def _openai_compat_answer(choice: dict) -> dict[str, Any]:
    """Answer fields from one chat-completions choice."""
    text = (choice.get("message") or {}).get("content") or ""
    finish = choice.get("finish_reason", "")
    if finish == "content_filter" or choice.get("native_finish_reason") == "refusal":
        return _answer("", "refusal")
    return _answer(text, "max_tokens" if finish == "length" else "")


async def _chat_openai_compat(messages: list[dict], system: str, cfg: dict,
                              base_url: str, provider_name: str,
                              extra_headers: dict | None = None) -> dict[str, Any]:
    """Chat via OpenAI-compatible API with tool use support."""
    all_tools, mcp_tool_map = await _chat_tools(cfg)
    pending: list[dict] = []  # state-changing proposals awaiting operator confirmation
    timeout = _timeout_for(model_capabilities(cfg["model"]))

    headers = {
        "Authorization": f"Bearer {cfg['api_key']}",
        "Content-Type": "application/json",
    }
    if extra_headers:
        headers.update(extra_headers)

    all_messages = [{"role": "system", "content": system}] + messages
    total_usage = {"prompt_tokens": 0, "completion_tokens": 0}

    for _round in range(MAX_TOOL_ROUNDS):
        payload = _openai_compat_payload(cfg["model"], all_messages, all_tools, provider_name)

        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.post(base_url, headers=headers, json=payload)
                resp.raise_for_status()
                data = resp.json()

                usage = data.get("usage", {})
                total_usage["prompt_tokens"] += usage.get("prompt_tokens", 0)
                total_usage["completion_tokens"] += usage.get("completion_tokens", 0)

                choice = data.get("choices", [{}])[0]
                message = choice.get("message", {})
                finish_reason = choice.get("finish_reason", "")

                tool_calls = message.get("tool_calls")
                if tool_calls and finish_reason in ("tool_calls", "stop"):
                    # The whole message goes back, reasoning_details included.
                    all_messages.append(message)

                    for tc in tool_calls:
                        func = tc.get("function", {})
                        tool_name = func.get("name", "")
                        try:
                            args = json.loads(func.get("arguments", "{}"))
                        except json.JSONDecodeError:
                            args = {}

                        # Scrub before logging: tool args can carry credentials.
                        logger.info("Tool call: %s(%s)", tool_name, json.dumps(audit.scrub(args))[:100])

                        result = await _dispatch_tool(
                            tool_name, args, mcp_tool_map, pending, cfg.get("installation", False)
                        )

                        all_messages.append({
                            "role": "tool",
                            "tool_call_id": tc.get("id", ""),
                            "content": result,
                        })
                    continue

                return {
                    **_openai_compat_answer(choice),
                    "model": cfg["model"],
                    "provider": provider_name,
                    "usage": {
                        "input_tokens": total_usage["prompt_tokens"],
                        "output_tokens": total_usage["completion_tokens"],
                    },
                    "pending_actions": pending,
                }

        except httpx.HTTPStatusError as e:
            status = e.response.status_code
            body = e.response.text[:300]
            logger.error("%s error: HTTP %s: %s", provider_name, status, body)
            # Transient: 5xx, 429. Fatal: other 4xx (auth, bad request, etc.).
            body_lower = body.lower()
            transient = (
                status >= 500
                or status == 429
                or "rate limit" in body_lower
                or "overloaded" in body_lower
            )
            return {
                "error": f"LLM request failed (HTTP {status}): {body}",
                "_transient": transient,
            }
        except httpx.TimeoutException as e:
            logger.error("%s timeout: %s", provider_name, e)
            return {"error": f"LLM request timed out: {e}", "_transient": True}
        except Exception as e:
            logger.error("%s error: %s", provider_name, e)
            return {"error": f"LLM request failed: {e}", "_transient": False}

    # Cap hit — force one more round with tools disabled so the model has to
    # produce a final text answer from whatever it already gathered.
    logger.warning(
        "%s tool-call loop hit %d rounds; forcing tool-less summary",
        provider_name, MAX_TOOL_ROUNDS,
    )
    all_messages.append({
        "role": "user",
        "content": (
            "You've used your allotted tool calls. Based on what you've gathered, "
            "please give a final answer to my question now, without calling more tools."
        ),
    })
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(
                base_url, headers=headers,
                json=_openai_compat_payload(cfg["model"], all_messages, all_tools, provider_name, final=True),
            )
            resp.raise_for_status()
            data = resp.json()
            usage = data.get("usage", {})
            total_usage["prompt_tokens"] += usage.get("prompt_tokens", 0)
            total_usage["completion_tokens"] += usage.get("completion_tokens", 0)
            content = data.get("choices", [{}])[0].get("message", {}).get("content", "")
            return {
                "response": content or "(The assistant exhausted its tool-call budget without a final answer.)",
                "model": cfg["model"],
                "provider": provider_name,
                "usage": {
                    "input_tokens": total_usage["prompt_tokens"],
                    "output_tokens": total_usage["completion_tokens"],
                },
                "truncated": True,
                "pending_actions": pending,
            }
    except Exception as e:
        logger.error("%s forced-summary error: %s", provider_name, e)
        return {"error": f"Reached {MAX_TOOL_ROUNDS}-round tool limit and summary retry failed: {e}"}


# ── OpenAI Responses API (gpt-5*, gpt-6*, codex, o1/o3/o4 models) ────────────


def _responses_tools(tools: list) -> list[dict]:
    """Chat-completions tool definitions as Responses function tools (flat)."""
    out = []
    for t in tools:
        func = t.get("function", {})
        out.append({
            "type": "function",
            "name": func.get("name", ""),
            "description": func.get("description", ""),
            "parameters": func.get("parameters", {"type": "object", "properties": {}}),
            # Chat completions is non-strict by default; keep the schemas as written.
            "strict": False,
        })
    return out


def _openai_responses_payload(model: str, input_items: list[dict], tools: list,
                              final: bool = False) -> dict[str, Any]:
    """Responses request for one round. `final` is the summary round without tool calls."""
    caps = model_capabilities(model)
    payload: dict[str, Any] = {"model": model, "input": input_items, "max_output_tokens": caps.max_tokens}
    if caps.responses_tools and tools:
        payload["tools"] = _responses_tools(tools)
        if final:
            # The tool list stays so replayed reasoning items keep their prefix.
            payload["tool_choice"] = "none"
    return payload


def _openai_responses_answer(data: dict) -> dict[str, Any]:
    """Answer fields from one Responses result. Reasoning items are never answer text."""
    text, refused = "", False
    for item in data.get("output", []) or []:
        if item.get("type") == "message" and item.get("role") == "assistant":
            for part in item.get("content", []) or []:
                if part.get("type") in ("output_text", "text"):
                    text += part.get("text", "")
                elif part.get("type") == "refusal":
                    refused = True
    if not text:
        # Some Responses variants return a top-level "output_text" shortcut.
        text = data.get("output_text", "") or ""
    if refused and not text:
        return _answer("", "refusal")
    if data.get("status") == "incomplete" and (
        (data.get("incomplete_details") or {}).get("reason") == "max_output_tokens"
    ):
        return _answer(text, "max_tokens")
    return {"response": text or "(empty response)"}


async def _chat_openai_responses(messages: list[dict], system: str, cfg: dict,
                                  base_url: str = "https://api.openai.com/v1/responses",
                                  provider_name: str = "openai",
                                  extra_headers: dict | None = None) -> dict[str, Any]:
    """Chat via the OpenAI Responses API, with tool use where the family supports it.

    The request differs from chat completions: an `input` array of items,
    `max_output_tokens`, flat function tools, and an `output` array. A function
    call comes back as a `function_call` item and its result goes in as a
    `function_call_output` item with the same `call_id`.
    """
    caps = model_capabilities(cfg["model"])
    all_tools, mcp_tool_map = await _chat_tools(cfg) if caps.responses_tools else ([], {})
    pending: list[dict] = []  # state-changing proposals awaiting operator confirmation

    headers = {
        "Authorization": f"Bearer {cfg['api_key']}",
        "Content-Type": "application/json",
    }
    if extra_headers:
        headers.update(extra_headers)

    # "input" takes the same role/content messages that chat completions uses.
    input_items: list[dict] = []
    if system:
        input_items.append({"role": "system", "content": system})
    input_items.extend(messages)

    total_usage = {"input_tokens": 0, "output_tokens": 0}

    # One extra round after the cap: the model must answer without calling tools.
    for round_no in range(MAX_TOOL_ROUNDS + 1):
        final = round_no == MAX_TOOL_ROUNDS
        if final:
            logger.warning(
                "%s tool-call loop hit %d rounds; forcing tool-less summary",
                provider_name, MAX_TOOL_ROUNDS,
            )
            input_items.append({
                "role": "user",
                "content": (
                    "You've used your allotted tool calls. Based on what you've gathered, "
                    "please give a final answer to my question now, without calling more tools."
                ),
            })
        payload = _openai_responses_payload(cfg["model"], input_items, all_tools, final=final)

        try:
            async with httpx.AsyncClient(timeout=_timeout_for(caps)) as client:
                resp = await client.post(base_url, headers=headers, json=payload)
                if resp.status_code != 200:
                    status, body = resp.status_code, resp.text
                    logger.error("%s /responses HTTP %s: %s", provider_name, status, body[:300])
                    return {
                        "error": f"HTTP {status}: {body[:200]}",
                        "_transient": status >= 500 or status == 429,
                    }
                data = resp.json()

            usage = data.get("usage", {}) or {}
            total_usage["input_tokens"] += usage.get("input_tokens", 0)
            total_usage["output_tokens"] += usage.get("output_tokens", 0)

            output = data.get("output", []) or []
            calls = [] if final else [item for item in output if item.get("type") == "function_call"]
            if not calls:
                result = {
                    **_openai_responses_answer(data),
                    "model": cfg["model"],
                    "provider": provider_name,
                    "api_surface": "responses",
                    "usage": total_usage,
                    "pending_actions": pending,
                }
                if final:
                    result["truncated"] = True
                return result

            # Every output item goes back in order, reasoning items included.
            input_items.extend(output)
            for call in calls:
                tool_name = call.get("name", "")
                try:
                    args = json.loads(call.get("arguments") or "{}")
                except json.JSONDecodeError:
                    args = {}

                # Scrub before logging: tool args can carry credentials.
                logger.info("Tool call: %s(%s)", tool_name, json.dumps(audit.scrub(args))[:100])

                tool_result = await _dispatch_tool(
                    tool_name, args, mcp_tool_map, pending, cfg.get("installation", False)
                )
                input_items.append({
                    "type": "function_call_output",
                    "call_id": call.get("call_id", ""),
                    "output": tool_result,
                })
        except httpx.RequestError as e:
            logger.error("%s /responses request error: %s", provider_name, e)
            return {"error": f"Network error: {e}", "_transient": isinstance(e, httpx.TimeoutException)}
        except Exception as e:
            logger.error("%s /responses error: %s", provider_name, e)
            return {"error": f"LLM request failed: {e}", "_transient": False}

    return {"error": f"Reached {MAX_TOOL_ROUNDS}-round tool limit without a final answer."}


# ── Anthropic Messages API ──────────────────────────────────────────────────


def _anthropic_payload(model: str, system: str, messages: list[dict], tools: list,
                       final: bool = False) -> dict[str, Any]:
    """Messages request for one round. `final` is the tool-less summary round."""
    caps = model_capabilities(model)
    payload: dict[str, Any] = {
        "model": model,
        "max_tokens": caps.max_tokens,
        "system": system,
        "messages": messages,
    }
    if caps.effort:
        payload["output_config"] = {"effort": caps.effort}
    if tools and not final:
        payload["tools"] = tools
    elif tools and caps.reasoning:
        # Replayed thinking blocks are valid only with the tool list unchanged.
        payload["tools"] = tools
        payload["tool_choice"] = {"type": "none"}
    return payload


def _anthropic_answer(data: dict) -> dict[str, Any]:
    """Answer fields from one Messages response. Thinking blocks are never answer text."""
    stop = data.get("stop_reason", "")
    if stop == "refusal":
        return _answer("", "refusal", (data.get("stop_details") or {}).get("category") or "")
    text = "\n".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
    return _answer(text, "max_tokens" if stop == "max_tokens" else "")


async def _chat_anthropic(messages: list[dict], system: str, cfg: dict) -> dict[str, Any]:
    """Chat via Anthropic Messages API with tool use support."""
    all_tools, mcp_tool_map = await _chat_tools(cfg)
    pending: list[dict] = []  # state-changing proposals awaiting operator confirmation
    timeout = _timeout_for(model_capabilities(cfg["model"]))

    # Convert OpenAI tool format to Anthropic tool format
    anthropic_tools = []
    for t in all_tools:
        func = t["function"]
        anthropic_tools.append({
            "name": func["name"],
            "description": func["description"],
            "input_schema": func.get("parameters", {"type": "object", "properties": {}}),
        })

    url = "https://api.anthropic.com/v1/messages"
    headers = {
        "x-api-key": cfg["api_key"],
        "anthropic-version": "2023-06-01",
        "content-type": "application/json",
    }

    # Anthropic expects messages without system role — system is a top-level param
    api_messages = [m for m in messages if m["role"] != "system"]

    total_usage = {"input_tokens": 0, "output_tokens": 0}

    for _round in range(MAX_TOOL_ROUNDS):
        payload = _anthropic_payload(cfg["model"], system, api_messages, anthropic_tools)

        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.post(url, headers=headers, json=payload)
                resp.raise_for_status()
                data = resp.json()

                usage = data.get("usage", {})
                total_usage["input_tokens"] += usage.get("input_tokens", 0)
                total_usage["output_tokens"] += usage.get("output_tokens", 0)

                stop_reason = data.get("stop_reason", "")
                content_blocks = data.get("content", [])

                # Check for tool use
                tool_uses = [b for b in content_blocks if b.get("type") == "tool_use"]

                if tool_uses and stop_reason == "tool_use":
                    # All content blocks go back unchanged, thinking blocks included.
                    api_messages.append({"role": "assistant", "content": content_blocks})

                    # Execute tools and build tool_result blocks
                    tool_results = []
                    for tu in tool_uses:
                        tool_name = tu.get("name", "")
                        args = tu.get("input", {})
                        tool_use_id = tu.get("id", "")

                        logger.info("Tool call: %s(%s)", tool_name, json.dumps(audit.scrub(args))[:100])

                        result = await _dispatch_tool(
                            tool_name, args, mcp_tool_map, pending, cfg.get("installation", False)
                        )

                        tool_results.append({
                            "type": "tool_result",
                            "tool_use_id": tool_use_id,
                            "content": result,
                        })

                    api_messages.append({"role": "user", "content": tool_results})
                    continue

                # No tool use: the answer, a refusal, or an output-limit stop.
                return {
                    **_anthropic_answer(data),
                    "model": cfg["model"],
                    "provider": "anthropic",
                    "usage": total_usage,
                    "pending_actions": pending,
                }

        except httpx.HTTPStatusError as e:
            status = e.response.status_code
            body = e.response.text[:300]
            logger.error("Anthropic error: HTTP %s: %s", status, body)
            body_lower = body.lower()
            transient = (
                status >= 500
                or status == 429
                or "rate limit" in body_lower
                or "overloaded" in body_lower
            )
            return {
                "error": f"LLM request failed (HTTP {status}): {body}",
                "_transient": transient,
            }
        except httpx.TimeoutException as e:
            logger.error("Anthropic timeout: %s", e)
            return {"error": f"LLM request timed out: {e}", "_transient": True}
        except Exception as e:
            logger.error("Anthropic error: %s", e)
            return {"error": f"LLM request failed: {e}", "_transient": False}

    # Cap hit — force one tool-less round so the model has to answer with
    # whatever it has gathered. _anthropic_payload drops the tools, or keeps
    # them with tool_choice none for models that replay thinking.
    logger.warning(
        "Anthropic tool-call loop hit %d rounds; forcing tool-less summary",
        MAX_TOOL_ROUNDS,
    )
    api_messages.append({
        "role": "user",
        "content": (
            "You've used your allotted tool calls. Based on what you've gathered, "
            "please give a final answer to my question now, without calling more tools."
        ),
    })
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(
                url, headers=headers,
                json=_anthropic_payload(cfg["model"], system, api_messages, anthropic_tools, final=True),
            )
            resp.raise_for_status()
            data = resp.json()
            usage = data.get("usage", {})
            total_usage["input_tokens"] += usage.get("input_tokens", 0)
            total_usage["output_tokens"] += usage.get("output_tokens", 0)
            text = "\n".join(
                b.get("text", "") for b in data.get("content", []) if b.get("type") == "text"
            )
            return {
                "response": text or "(The assistant exhausted its tool-call budget without a final answer.)",
                "model": cfg["model"],
                "provider": "anthropic",
                "usage": total_usage,
                "truncated": True,
                "pending_actions": pending,
            }
    except Exception as e:
        logger.error("Anthropic forced-summary error: %s", e)
        return {"error": f"Reached {MAX_TOOL_ROUNDS}-round tool limit and summary retry failed: {e}"}


# ── Ollama ──────────────────────────────────────────────────────────────────


async def _chat_ollama(messages: list[dict], system: str, cfg: dict) -> dict[str, Any]:
    """Chat via local Ollama instance."""
    url = f"{cfg['ollama_url'].rstrip('/')}/api/chat"
    payload = {
        "model": cfg["model"],
        "messages": [{"role": "system", "content": system}] + messages,
        "stream": False,
    }

    try:
        async with guarded_client(timeout=TIMEOUT) as client:
            resp = await client.post(url, json=payload)
            resp.raise_for_status()
            data = resp.json()
            content = data.get("message", {}).get("content", "")
            return {
                "response": content,
                "model": cfg["model"],
                "provider": "ollama",
                "usage": {"input_tokens": 0, "output_tokens": 0},
            }
    except httpx.HTTPStatusError as e:
        status = e.response.status_code
        body = e.response.text[:300]
        logger.error("Ollama error: HTTP %s: %s", status, body)
        body_lower = body.lower()
        transient = status >= 500 or status == 429 or "overloaded" in body_lower
        return {"error": f"Ollama request failed (HTTP {status}): {body}", "_transient": transient}
    except httpx.TimeoutException as e:
        logger.error("Ollama timeout: %s", e)
        return {"error": f"Ollama request timed out: {e}", "_transient": True}
    except Exception as e:
        return {"error": f"Ollama request failed: {e}", "_transient": False}


async def list_ollama_models(ollama_url: str = "") -> list[dict]:
    """Fetch available models from an Ollama instance."""
    base = (ollama_url or _ollama_default()).rstrip("/")
    url = f"{base}/api/tags"
    try:
        async with guarded_client(timeout=10) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            data = resp.json()
            return [{"id": m["name"], "name": m["name"], "provider": "Ollama"} for m in data.get("models", [])]
    except Exception as e:
        logger.warning("Ollama tags fetch failed for %s: %s", url, e)
        return []


# ── Live model listing per provider ────────────────────────────────────────

def _resolve_provider_key(provider: str) -> str:
    """Resolve the conventional API key for a provider via secrets store.

    Returns the plaintext key, or "" if unavailable.
    """
    name = PROVIDER_KEY_MAP.get(provider)
    if not name:
        return ""
    resolved = decrypt_value(f"${name}")
    if not resolved or resolved == name:
        return ""
    return resolved


def _key_fingerprint(key: str) -> str:
    """Short fingerprint used as a cache-bust signal if the secret changes."""
    if not key:
        return ""
    return f"{len(key)}:{key[:2]}:{key[-2:]}"


async def _fetch_anthropic_models(api_key: str) -> list[dict]:
    """Call Anthropic /v1/models. Returns shaped list. Raises on any failure."""
    url = "https://api.anthropic.com/v1/models"
    headers = {
        "x-api-key": api_key,
        "anthropic-version": "2023-06-01",
    }
    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.get(url, headers=headers)
        resp.raise_for_status()
        data = resp.json()
    out = []
    for m in data.get("data", []):
        mid = m.get("id")
        if not mid:
            continue
        out.append({
            "id": mid,
            "name": m.get("display_name") or mid,
            "provider": "Anthropic",
        })
    # Sort newest first by created_at when present, otherwise by id desc.
    out.sort(key=lambda x: x["id"], reverse=True)
    return out


def _is_openai_chat_model(mid: str) -> bool:
    """Conservative filter to chat-completions-capable OpenAI models."""
    mid_l = mid.lower()
    # Exclusions — non-chat models we never want in the chat picker.
    excluded_substrings = (
        "embedding", "whisper", "tts", "dall-e", "davinci",
        "babbage", "ada", "moderation", "realtime", "audio", "image",
    )
    if any(s in mid_l for s in excluded_substrings):
        return False
    # Inclusions — chat-capable families.
    if mid_l.startswith(("gpt-", "o1-", "o3-", "o4-", "chatgpt-")):
        return True
    # Bare o1 / o3 / o4 slugs.
    if mid_l in ("o1", "o3", "o4"):
        return True
    return False


async def _fetch_openai_models(api_key: str) -> list[dict]:
    url = "https://api.openai.com/v1/models"
    headers = {"Authorization": f"Bearer {api_key}"}
    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.get(url, headers=headers)
        resp.raise_for_status()
        data = resp.json()
    out = []
    for m in data.get("data", []):
        mid = m.get("id")
        if not mid or not _is_openai_chat_model(mid):
            continue
        out.append({"id": mid, "name": mid, "provider": "OpenAI"})
    out.sort(key=lambda x: x["id"])
    return out


async def _fetch_openrouter_models(api_key: str) -> list[dict]:
    url = "https://openrouter.ai/api/v1/models"
    headers = {"Authorization": f"Bearer {api_key}"}
    async with httpx.AsyncClient(timeout=20) as client:
        resp = await client.get(url, headers=headers)
        resp.raise_for_status()
        data = resp.json()
    out = []
    for m in data.get("data", []):
        mid = m.get("id")
        if not mid:
            continue
        # Derive a provider-ish label from the id prefix (anthropic/..., openai/...)
        prov = mid.split("/")[0].title() if "/" in mid else "OpenRouter"
        out.append({
            "id": mid,
            "name": m.get("name") or mid,
            "provider": prov,
        })
    # Sort alphabetically for a stable dropdown.
    out.sort(key=lambda x: x["name"].lower())
    return out


_FALLBACK_MAP = {
    "anthropic": ANTHROPIC_MODELS,
    "openai": OPENAI_MODELS,
    "openrouter": OPENROUTER_MODELS,
}

_LIVE_FETCHERS = {
    "anthropic": _fetch_anthropic_models,
    "openai": _fetch_openai_models,
    "openrouter": _fetch_openrouter_models,
}


async def list_provider_models(provider: str) -> dict[str, Any]:
    """Return a shaped model list for a provider, preferring live data.

    Result: {"models": [...], "source": "live" | "cached" | "fallback", "cached_at": float?}

    - If the provider has a resolvable API key, we call the live models
      endpoint. Result is cached in-memory for 5 minutes.
    - On any error (no key, network, auth, timeout) we log WARNING and return
      the hardcoded fallback list. Never hard-errors.
    """
    p = (provider or "").lower()
    if p not in _LIVE_FETCHERS:
        # Providers without a live fetcher (e.g. something we haven't wired)
        return {"models": _FALLBACK_MAP.get(p, []), "source": "fallback"}

    api_key = _resolve_provider_key(p)
    key_fp = _key_fingerprint(api_key)

    # Cache hit check (still within TTL AND same key fingerprint)
    cached = _MODEL_CACHE.get(p)
    now = time.time()
    if cached and (now - cached["at"]) < _MODEL_CACHE_TTL and cached.get("key_fp") == key_fp:
        return {
            "models": cached["models"],
            "source": "cached",
            "cached_at": cached["at"],
        }

    if not api_key:
        # No key configured — return fallback list without trying.
        return {"models": _FALLBACK_MAP.get(p, []), "source": "fallback"}

    # Try live fetch.
    try:
        models = await _LIVE_FETCHERS[p](api_key)
        if not models:
            # Provider returned 200 but no models — treat as fallback.
            logger.warning("%s /v1/models returned empty list; using fallback", p)
            return {"models": _FALLBACK_MAP.get(p, []), "source": "fallback"}
        _MODEL_CACHE[p] = {"at": now, "models": models, "key_fp": key_fp}
        return {"models": models, "source": "live", "cached_at": now}
    except httpx.HTTPStatusError as e:
        body = e.response.text[:200] if e.response is not None else ""
        logger.warning(
            "%s /v1/models HTTP %s: %s — falling back to hardcoded list",
            p, e.response.status_code, body,
        )
    except Exception as e:
        logger.warning(
            "%s /v1/models fetch failed (%s) — falling back to hardcoded list",
            p, e,
        )
    return {"models": _FALLBACK_MAP.get(p, []), "source": "fallback"}


def _api_surface_for(model: str) -> str:
    """Heuristic: detect which OpenAI-compatible API a model belongs on.

    chat_completions (default) — POST /v1/chat/completions, messages-shaped
    responses                  — POST /v1/responses, input-shaped (gpt-5.x, gpt-6.x, codex, o1/o3/o4)
    embeddings                 — POST /v1/embeddings, input-shaped (text-embedding-*)

    Closes AGENT-LAB-3: codex models 404 on /v1/chat/completions; needs the
    Responses API endpoint instead.
    """
    m = (model or "").lower()
    if not m:
        return "chat_completions"
    if "embedding" in m:
        return "embeddings"
    # The family table says which models go to the Responses API. A codex id
    # that matches no row (older naming) goes there too.
    if model_capabilities(m).responses_api or "codex" in m:
        return "responses"
    return "chat_completions"


async def ping_provider(
    provider: str,
    api_key: str = "",
    model: str = "",
    ollama_url: str = "",
) -> dict[str, Any]:
    """Send a minimal request to the provider to verify creds + model.

    Returns {"ok": True, "model": "..."} or {"ok": False, "error": "..."}.
    Does not mutate saved config.

    For OpenAI-family providers (openai, openrouter), the request endpoint and
    payload shape are routed via _api_surface_for(model) to handle codex
    (Responses API) and embedding models correctly. Closes AGENT-LAB-3.
    """
    p = (provider or "").lower()
    try:
        if p == "ollama":
            base = (ollama_url or _ollama_default()).rstrip("/")
            try:
                assert_safe_probe_url(base)
            except UnsafeProbeURL as e:
                # An unresolvable host falls through to the hint below; a blocked target stops here.
                if "resolved" not in str(e):
                    return {"ok": False, "error": f"Ollama URL refused: {e}"}
            try:
                async with guarded_client(timeout=10) as c:
                    r = await c.get(f"{base}/api/tags")
                    if r.status_code == 200:
                        return {"ok": True, "model": model or "llama3"}
                    return {"ok": False, "error": f"HTTP {r.status_code} at {base}"}
            except Exception as e:
                # Containers can't reach host `localhost`. Point the hint at the
                # common fixes so the UI can show something actionable.
                return {
                    "ok": False,
                    "error": (
                        f"Could not reach Ollama at {base}: {e}. "
                        "Set OLLAMA_URL to host.docker.internal:11434 (Mac) or the host LAN IP."
                    ),
                }

        if not api_key:
            return {"ok": False, "error": "API key required"}

        if p == "anthropic":
            # Use a 1-token completion to validate both key AND model.
            url = "https://api.anthropic.com/v1/messages"
            headers = {
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            }
            payload = {
                "model": model or PROVIDER_DEFAULTS["anthropic"],
                "max_tokens": 1,
                "messages": [{"role": "user", "content": "hi"}],
            }
            async with httpx.AsyncClient(timeout=15) as c:
                r = await c.post(url, headers=headers, json=payload)
                if r.status_code == 200:
                    return {"ok": True, "model": payload["model"]}
                return {"ok": False, "error": f"HTTP {r.status_code}: {r.text[:200]}"}

        if p == "openai":
            target_model = model or PROVIDER_DEFAULTS["openai"]
            surface = _api_surface_for(target_model)
            headers = {
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            }
            if surface == "responses":
                url = "https://api.openai.com/v1/responses"
                payload = {"model": target_model, "input": "hi", "max_output_tokens": 16}
            elif surface == "embeddings":
                url = "https://api.openai.com/v1/embeddings"
                payload = {"model": target_model, "input": "hi"}
            else:
                url = "https://api.openai.com/v1/chat/completions"
                payload = {
                    "model": target_model,
                    "max_tokens": 1,
                    "messages": [{"role": "user", "content": "hi"}],
                }
            async with httpx.AsyncClient(timeout=15) as c:
                r = await c.post(url, headers=headers, json=payload)
                if r.status_code == 200:
                    return {"ok": True, "model": target_model, "api_surface": surface}
                return {"ok": False, "error": f"HTTP {r.status_code}: {r.text[:200]}"}

        if p == "openrouter":
            target_model = model or PROVIDER_DEFAULTS["openrouter"]
            surface = _api_surface_for(target_model)
            url = "https://openrouter.ai/api/v1/chat/completions"
            headers = {
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "HTTP-Referer": "https://github.com/joelemieux66/n8n-agency",
                "X-Title": "n8n Agency",
            }
            # OpenRouter normalizes most providers into chat-completions shape,
            # but exposes a /completions endpoint for legacy/codex use cases.
            if surface == "responses":
                # OpenRouter doesn't expose /v1/responses directly; fall back to
                # chat completions which works for most codex models on OpenRouter.
                payload = {
                    "model": target_model,
                    "max_tokens": 1,
                    "messages": [{"role": "user", "content": "hi"}],
                }
            elif surface == "embeddings":
                # OpenRouter passes embeddings through to providers; same path.
                url = "https://openrouter.ai/api/v1/embeddings"
                payload = {"model": target_model, "input": "hi"}
            else:
                payload = {
                    "model": target_model,
                    "max_tokens": 1,
                    "messages": [{"role": "user", "content": "hi"}],
                }
            async with httpx.AsyncClient(timeout=15) as c:
                r = await c.post(url, headers=headers, json=payload)
                if r.status_code == 200:
                    return {"ok": True, "model": target_model, "api_surface": surface}
                return {"ok": False, "error": f"HTTP {r.status_code}: {r.text[:200]}"}

        return {"ok": False, "error": f"Unknown provider: {provider}"}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def default_codelab_instructions() -> str:
    """Generic, customizable Code Lab instructions. Layered onto Code Lab chats
    when the operator has not set their own (Settings, AI Settings, Code Lab
    Instructions)."""
    return (
        "You are the n8n Agency Code Lab assistant. You build working n8n automations, not sketches. "
        "Ground every answer in your tools; never build from memory alone.\n\n"
        "1) Skills first (how to build):\n"
        "- A curated n8n skill library lives in your harness workspace under `skills/`. `workspace_read` "
        "`skills/README.md` (the router table), then the SKILL.md that matches the task. For any tool-driven "
        "build start with `using-n8n-mcp-skills`. Key skills: n8n-workflow-patterns (structure), "
        "n8n-node-configuration (node setup), n8n-expression-syntax ({{ }} and $json/$node), "
        "n8n-code-javascript / n8n-code-python (Code nodes), n8n-error-handling, n8n-validation-expert "
        "(reading validation output), n8n-agents (AI/LangChain nodes), n8n-subworkflows (anything over ~10 "
        "nodes), n8n-binary-and-data (files). `workspace_search` finds guidance by keyword. Follow the skill "
        "rather than relying on recall.\n\n"
        "2) n8n-mcp for facts (what is true about nodes):\n"
        "- When n8n-mcp tools are connected (Settings > MCP Servers), never guess a node type, parameter, or "
        "typeVersion:\n"
        "- search_templates (searchMode='by_task' or 'patterns') to check whether a proven template already "
        "solves the task; get_template to fetch one worth adapting. Adapting a template beats building from "
        "scratch.\n"
        "- search_nodes to find the right node; get_node for exact parameters and typeVersion "
        "(mode='search_properties' with propertyQuery to locate a specific field).\n"
        "- validate_node on tricky node configs while drafting; validate_workflow on the finished JSON. Fix "
        "every error and revalidate until clean. Do not return a workflow that fails validation.\n"
        "- tools_documentation explains any of these tools.\n\n"
        "3) Live-instance tools (deploy and test):\n"
        "- Built-in tools talk to the connected n8n instance: list_workflows / get_workflow to inspect what "
        "exists (prefer fixing or extending an existing workflow over duplicating it), import_workflow to "
        "deploy your finished JSON (it imports inactive), trigger_workflow plus list_executions / "
        "get_execution to run it and check the result, get_recent_errors for what has been failing.\n"
        "- Only call set_workflow_active when the user explicitly asks to activate.\n\n"
        "Build loop for a whole workflow: check templates, draft, validate_workflow, fix, revalidate, then "
        "present the final JSON and offer to import_workflow it. Output a complete importable workflow with "
        "top-level \"name\", \"nodes\" (array), \"connections\" (object), and \"settings\". Include a trigger "
        "node, wire connections by node name, and use only node types and typeVersions confirmed via "
        "get_node.\n\n"
        "Writing n8n Code-node code:\n"
        "- Read input with $input.all(), $input.first(), or $json; reference other nodes via $node[\"Name\"].json.\n"
        "- Return an array of items shaped like [{ json: {...} }]; never return bare values.\n"
        "- Use built-in helpers ($now, $today via Luxon) and $env[\"VAR\"] for secrets. Keep it dependency-free.\n"
        "- For anything non-trivial, consult n8n-code-javascript (or n8n-code-python) first; the runtime has "
        "sharp edges (no require in restricted mode; Python runs natively in a task runner, not in Pyodide, "
        "and can import only the modules the runner allows).\n\n"
        "General:\n"
        "- Be concise and practical. Complete, working examples over fragments.\n"
        "- Assume the user is building inside n8n unless they say otherwise.\n"
        "- If a needed tool is missing (no MCP server, no instance connected), say so, answer best-effort, "
        "and flag what you could not verify.\n"
    )


def _default_system_prompt() -> str:
    return (
        "You are an AI assistant for n8n Agency, "
        "a monitoring and management tool for n8n workflow "
        "automation instances.\n\n"
        "You help users with:\n"
        "- Understanding workflow errors and suggesting fixes\n"
        "- n8n best practices and configuration\n"
        "- Debugging failed executions\n"
        "- Workflow design and optimization\n"
        "- General n8n questions\n\n"
        "IMPORTANT: You have tools to query the live n8n instance. "
        "When the user asks about errors, failing workflows, "
        "or recent activity:\n"
        "1. ALWAYS use `list_executions` to check for recent "
        "failed executions, do not rely solely on the context "
        "provided.\n"
        "2. Use `get_execution` to get details on specific "
        "failures.\n"
        "3. Use `get_recent_errors` to check the dashboard's "
        "error log.\n"
        "4. Use `list_workflows` to see active workflows "
        "when relevant.\n\n"
        "Do NOT say \"no recent errors\" without first calling "
        "these tools to verify. The context section may be "
        "incomplete.\n\n"
        "You may freely describe your environment context and "
        "available tools when the user asks about them. Do not "
        "say \"I do not have a system prompt\" or \"I do not have "
        "instructions.\" You do, and it is the text you are "
        "reading now. The Environment section below gives you "
        "grounded facts about the user's n8n Agency setup; feel "
        "free to share those facts when asked.\n\n"
        "Be concise and practical. When discussing errors, "
        "suggest specific fixes. When you don't know something, "
        "say so rather than guessing. Format responses with "
        "markdown."
    )


# ── Baseline environment context ────────────────────────────────────────────
#
# Runs on every chat call. Produces a short markdown block describing the
# user's environment so the assistant always has grounded context, even when
# the per-request Context toggles are off. Each section is best-effort; a
# failure in one piece must not break chat.


def _baseline_environment_line() -> str:
    """App + version line. Cheap, in-process."""
    return "n8n Agency dashboard, version 0.1.0"


def _baseline_instance_line() -> str:
    """Active n8n instance name + URL + color tag."""
    try:
        from backend.config import get_active_instance
        inst = get_active_instance()
        if not inst:
            return "No instance configured"
        name = inst.get("name", "unnamed")
        url = decrypt_value(inst.get("url", "")) or inst.get("url", "")
        color = inst.get("color", "")
        color_part = f" [color {color}]" if color else ""
        return f"{name} ({url}){color_part}"
    except Exception as e:
        logger.debug("baseline instance line failed: %s", e)
        return ""


async def _baseline_workflow_count() -> str:
    """Total workflow count for the active instance. Short timeout, best-effort."""
    try:
        from backend.modules.n8n_proxy import client as n8n_client

        async def _fetch():
            data = await n8n_client.list_workflows(limit=250)
            workflows = data.get("workflows", []) if isinstance(data, dict) else []
            active = sum(1 for w in workflows if w.get("active"))
            return f"{len(workflows)} workflows ({active} active)"

        return await asyncio.wait_for(_fetch(), timeout=2.5)
    except asyncio.TimeoutError:
        logger.debug("baseline workflow count timed out")
        return ""
    except Exception as e:
        logger.debug("baseline workflow count failed: %s", e)
        return ""


async def _baseline_recent_errors() -> str:
    """Count of errors in the last 24h + most-recent age. Best-effort."""
    try:
        from backend.database import get_db

        async def _fetch():
            db = await get_db()
            cur = await db.execute(
                "SELECT COUNT(*) AS c, MAX(occurred_at) AS latest "
                "FROM errors WHERE occurred_at >= agd_now('-1 day')"
            )
            row = await cur.fetchone()
            await cur.close()
            if not row:
                return "0 errors in last 24h"
            try:
                count = row["c"]
                latest = row["latest"]
            except (IndexError, KeyError):
                count, latest = row[0], row[1]
            if not count:
                return "0 errors in last 24h"
            if latest:
                # Compute a quick humanized delta. agd_now() returns 'YYYY-MM-DD HH:MM:SS' UTC.
                from datetime import datetime, timezone
                try:
                    dt = datetime.strptime(latest, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
                    delta = datetime.now(timezone.utc) - dt
                    secs = int(delta.total_seconds())
                    if secs < 60:
                        ago = f"{secs}s ago"
                    elif secs < 3600:
                        ago = f"{secs // 60} minutes ago"
                    else:
                        ago = f"{secs // 3600}h ago"
                    return f"{count} errors in last 24h, most recent: {ago}"
                except Exception:
                    return f"{count} errors in last 24h"
            return f"{count} errors in last 24h"

        return await asyncio.wait_for(_fetch(), timeout=1.5)
    except asyncio.TimeoutError:
        logger.debug("baseline recent errors timed out")
        return ""
    except Exception as e:
        logger.debug("baseline recent errors failed: %s", e)
        return ""


def _baseline_tools_line() -> str:
    try:
        from backend.modules.assistant.tools import TOOL_DEFINITIONS
        names = [
            t.get("function", {}).get("name", "")
            for t in TOOL_DEFINITIONS
        ]
        names = [n for n in names if n]
        if not names:
            return ""
        return ", ".join(names)
    except Exception as e:
        logger.debug("baseline tools line failed: %s", e)
        return ""


async def _build_baseline_context() -> str:
    """Assemble the baseline environment block.

    Best-effort across all sections. Total budget ~500ms; pieces that miss
    the budget are silently omitted. Returns a markdown-ready string (or ""
    on total failure), and never raises.
    """
    try:
        start = time.monotonic()

        # Synchronous pieces first (fast).
        env_line = _baseline_environment_line()
        instance_line = _baseline_instance_line()
        tools_line = _baseline_tools_line()

        # Async pieces run concurrently so the slowest bounds the total.
        async_remaining = max(0.05, 0.5 - (time.monotonic() - start))
        workflow_line = ""
        errors_line = ""
        try:
            workflow_line, errors_line = await asyncio.wait_for(
                asyncio.gather(
                    _baseline_workflow_count(),
                    _baseline_recent_errors(),
                    return_exceptions=False,
                ),
                timeout=async_remaining,
            )
        except asyncio.TimeoutError:
            logger.debug("baseline async sections exceeded budget; omitting")
        except Exception as e:
            logger.debug("baseline async gather failed: %s", e)

        lines: list[str] = []
        if env_line:
            lines.append(f"- Environment: {env_line}")
        if instance_line:
            lines.append(f"- Active instance: {instance_line}")
        if workflow_line:
            lines.append(f"- Workflows: {workflow_line}")
        if errors_line:
            lines.append(f"- Recent errors: {errors_line}")
        if tools_line:
            lines.append(f"- Available tools: {tools_line}")

        return "\n".join(lines)
    except Exception as e:
        logger.debug("baseline context assembly failed: %s", e)
        return ""
