"""Minimal LLM completion helper.

Reuses AgeniusDesk's saved assistant provider config (provider, model, API key)
so the operator does not configure a key twice, but issues a direct, tool-free
completion with a large output budget (turning a long transcript into a
multi-thousand-token breakdown needs more than the assistant's chat defaults).

Importing the host's assistant module is allowed for a community module (it runs
in-process); the scanner surfaces it as an INFO host-import. The actual network
egress is to the configured provider host (api.openai.com / api.anthropic.com /
openrouter.ai), all declared in the manifest.
"""

from __future__ import annotations

import logging
import re

import httpx

from . import _host

logger = logging.getLogger(__name__)

MAX_TOKENS = 8000
_FALLBACK_FLOORS = [4096, 2048]
TIMEOUT = 300.0
TEMPERATURE = 0.4  # sent only to models that accept one

# Request rules per model family: (id prefixes, rules). First match wins.
# A second copy by contract: an isolated module cannot import the host table
# (backend/modules/assistant/providers.py, MODEL_FAMILIES). The host suite
# compares the two in tests/test_llm_rule_drift.py; change both together.
_DEFAULT_RULES = {"temperature": True, "reasoning": False, "effort": "", "max_tokens": 2048, "responses_api": False}
_FAMILIES = (
    (("claude-sonnet-5", "claude-opus-5", "claude-haiku-5", "claude-fable-5", "claude-mythos-5"),
     {"temperature": False, "reasoning": True, "effort": "medium", "max_tokens": 16000}),
    (("claude-opus-4-7", "claude-opus-4-8"), {"temperature": False, "max_tokens": 16000}),
    (("claude-opus-4", "claude-sonnet-4", "claude-haiku-4"), {"max_tokens": 16000}),
    (("gpt-5", "gpt-6"), {"temperature": False, "reasoning": True, "max_tokens": 25000, "responses_api": True}),
    (("o1", "o3", "o4", "codex"), {"temperature": False, "responses_api": True}),
)


class LLMError(RuntimeError):
    """An LLM completion failure with an operator-facing message."""


def _config() -> dict:
    """Resolve the saved assistant provider config from the host app.

    When the global assistant has no stored key (operators commonly set the key
    as a per-area $REF in Models instead), fall back to the conventional
    provider secret ($OPEN_ROUTER_KEY / $OPEN_AI_KEY / $ANTHROPIC_KEY), the same
    convention the assistant's own per-area resolution uses.
    """
    try:
        from backend.modules.assistant.providers import get_assistant_config
    except Exception as e:  # pragma: no cover - host without the assistant module
        raise LLMError(f"n8n Agency assistant config is unavailable: {e}") from e
    cfg = dict(get_assistant_config())
    provider = cfg.get("provider", "")
    if provider != "ollama" and not cfg.get("api_key"):
        try:
            from backend.config import decrypt_value
            from backend.modules.assistant.providers import PROVIDER_KEY_MAP
            name = PROVIDER_KEY_MAP.get(provider)
            if name:
                resolved = decrypt_value(f"${name}")
                if resolved and resolved != name:
                    cfg["api_key"] = resolved
        except Exception:  # pragma: no cover - fall through to the empty-key error
            pass
    return cfg


def _rules(model: str) -> dict:
    """Request rules for a model id. Unknown ids get the default row."""
    key = (model or "").strip().lower().rsplit("/", 1)[-1].removeprefix("ft:").split(":", 1)[0]
    if key.startswith("claude-"):
        key = key.replace(".", "-")
    for prefixes, rules in _FAMILIES:
        if key.startswith(prefixes):
            return {**_DEFAULT_RULES, **rules}
    return dict(_DEFAULT_RULES)


def _first_cap(model: str, max_tokens: int) -> int:
    """First output cap to try. Reasoning counts toward it, so a small request is raised."""
    rules = _rules(model)
    return max(max_tokens, rules["max_tokens"]) if rules["reasoning"] else max_tokens


def _parse_supported_max(body: str) -> int | None:
    m = re.search(r"(?:at most|maximum(?: of)?|up to)\s+(\d{3,6})", body, re.I)
    if m:
        return int(m.group(1))
    nums = [int(n) for n in re.findall(r"\b(\d{3,6})\b", body)]
    return min(nums) if nums else None


async def complete(system: str, user: str, *, max_tokens: int = MAX_TOKENS, model: str = "") -> str:
    """Run one tool-free completion against the configured provider.

    `model` overrides the saved default for this call. If the provider rejects
    max_tokens as too large, retry with the model's actual ceiling (parsed from
    the error) or a fallback floor. Raises LLMError on misconfiguration or an
    unrecoverable provider failure.

    Under isolation the host runs the completion through its tool-free bridge
    executor (the key never reaches this worker); in_process we dispatch to the
    provider directly using the saved assistant config below.
    """
    if _host.ISOLATED:
        try:
            return await _host.assistant_complete(system, user, model=model, max_tokens=max_tokens)
        except _host.HostError as e:
            raise LLMError(str(e)) from e

    cfg = _config()
    provider = cfg["provider"]
    model = model or cfg["model"]
    api_key = cfg.get("api_key") or ""

    if provider != "ollama" and not api_key:
        raise LLMError("No AI provider configured. Add an API key in Settings > AI.")

    tried: set[int] = set()
    attempt = _first_cap(model, max_tokens)
    while True:
        tried.add(attempt)
        try:
            return await _dispatch(provider, cfg, system, user, model, api_key, attempt)
        except httpx.HTTPStatusError as e:
            body = e.response.text[:500] if e.response is not None else ""
            status = e.response.status_code if e.response is not None else 0
            if status == 400 and "max_tokens" in body.lower() and "large" in body.lower():
                ceiling = _parse_supported_max(body)
                nxt = ceiling if ceiling and ceiling < attempt else next(
                    (f for f in _FALLBACK_FLOORS if f < attempt and f not in tried), None
                )
                if nxt and nxt not in tried:
                    logger.info("max_tokens %d too large; retrying with %d", attempt, nxt)
                    attempt = nxt
                    continue
            raise LLMError(f"Provider HTTP {status}: {body[:300]}") from e
        except httpx.TimeoutException as e:
            raise LLMError(f"Provider timed out after {TIMEOUT}s") from e


async def _dispatch(provider, cfg, system, user, model, api_key, max_tokens) -> str:
    if provider == "anthropic":
        return await _anthropic(system, user, model, api_key, max_tokens)
    if provider == "ollama":
        return await _ollama(system, user, model, cfg.get("ollama_url", ""), max_tokens)
    if provider == "openai":
        if _rules(model)["responses_api"]:
            return await _openai_responses(system, user, model, api_key, max_tokens)
        return await _openai_compat(
            system, user, model, api_key, max_tokens,
            "https://api.openai.com/v1/chat/completions", "openai",
        )
    return await _openai_compat(
        system, user, model, api_key, max_tokens,
        "https://openrouter.ai/api/v1/chat/completions", "openrouter",
        extra_headers={
            "HTTP-Referer": "https://github.com/Mfrostbutter/ageniusdesk-community-modules",
            "X-Title": "n8n Agency YouTube Research",
        },
    )


def _openai_compat_payload(system: str, user: str, model: str, max_tokens: int, provider: str) -> dict:
    rules = _rules(model)
    payload: dict = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "max_tokens": max_tokens,
    }
    if rules["temperature"]:
        payload["temperature"] = TEMPERATURE
    if rules["effort"] and provider == "openrouter":
        payload["reasoning"] = {"effort": rules["effort"]}
    return payload


def _openai_responses_payload(system: str, user: str, model: str, max_tokens: int) -> dict:
    return {
        "model": model,
        "input": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "max_output_tokens": max_tokens,
    }


def _anthropic_payload(system: str, user: str, model: str, max_tokens: int) -> dict:
    rules = _rules(model)
    payload: dict = {
        "model": model,
        "max_tokens": max_tokens,
        "system": system,
        "messages": [{"role": "user", "content": user}],
    }
    if rules["temperature"]:
        payload["temperature"] = TEMPERATURE
    if rules["effort"]:
        payload["output_config"] = {"effort": rules["effort"]}
    return payload


async def _post(url: str, headers: dict, payload: dict) -> dict:
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        resp = await client.post(url, headers=headers, json=payload)
        resp.raise_for_status()
        return resp.json()


async def _openai_compat(system, user, model, api_key, max_tokens, url, provider, extra_headers=None) -> str:
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    if extra_headers:
        headers.update(extra_headers)
    data = await _post(url, headers, _openai_compat_payload(system, user, model, max_tokens, provider))
    content = data.get("choices", [{}])[0].get("message", {}).get("content", "")
    if not content:
        raise LLMError("Provider returned an empty completion.")
    return content


async def _openai_responses(system, user, model, api_key, max_tokens) -> str:
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    data = await _post("https://api.openai.com/v1/responses", headers,
                       _openai_responses_payload(system, user, model, max_tokens))
    text = "".join(
        part.get("text", "")
        for item in data.get("output", []) or [] if item.get("type") == "message"
        for part in item.get("content", []) or [] if part.get("type") in ("output_text", "text")
    ) or data.get("output_text", "") or ""
    if not text:
        raise LLMError("Provider returned an empty completion.")
    return text


async def _anthropic(system, user, model, api_key, max_tokens) -> str:
    headers = {
        "x-api-key": api_key,
        "anthropic-version": "2023-06-01",
        "content-type": "application/json",
    }
    data = await _post("https://api.anthropic.com/v1/messages", headers,
                       _anthropic_payload(system, user, model, max_tokens))
    if data.get("stop_reason") == "refusal":
        raise LLMError("The model declined this request.")
    # Thinking blocks are never completion text.
    text = "\n".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
    if not text:
        raise LLMError("Anthropic returned an empty completion.")
    return text


async def _ollama(system, user, model, ollama_url, max_tokens) -> str:
    if not ollama_url:
        raise LLMError("Ollama selected but no Ollama URL is configured.")
    url = f"{ollama_url.rstrip('/')}/api/chat"
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "stream": False,
        "options": {"num_predict": max_tokens},
    }
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        resp = await client.post(url, json=payload)
        resp.raise_for_status()
        data = resp.json()
    content = data.get("message", {}).get("content", "")
    if not content:
        raise LLMError("Ollama returned an empty completion.")
    return content
