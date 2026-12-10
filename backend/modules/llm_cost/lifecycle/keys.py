"""Model id normalization for lifecycle matching. Keeps date suffixes, equality only."""

from __future__ import annotations

import re
from typing import Optional

_REGION = re.compile(r"^(us|eu|apac|global|jp|au|ca|us-gov)\.")
_VENDOR = re.compile(r"^(anthropic|amazon|meta|cohere|mistral|ai21|deepseek|openai|qwen|writer|stability|google)\.")
_DATE = re.compile(r"^(.+)-(\d{8}|\d{4}-\d{2}-\d{2})$")
_MODEL_ID = re.compile(r"^[a-z0-9][a-z0-9._:/@-]{0,119}$")


def lifecycle_key(model: str) -> str:
    """Lowercase; drop `vendor/`, `models/`, Bedrock region and vendor prefixes, `:tag`, `-vN`; dots to dashes."""
    m = (model or "").strip().lower()
    if not m:
        return ""
    if "/" in m:
        m = m.rsplit("/", 1)[1]
    m = _REGION.sub("", m)
    m = _VENDOR.sub("", m)
    m = re.sub(r":[\w.-]+$", "", m)
    m = re.sub(r"(-\d{8})-v\d+$", r"\1", m)
    return m.replace(".", "-")


def split_date(key: str) -> tuple[str, Optional[str]]:
    """(base, date) for a dated snapshot key, else (key, None). Dates as YYYYMMDD."""
    hit = _DATE.match(key or "")
    if not hit:
        return key, None
    return hit.group(1), hit.group(2).replace("-", "")


def looks_like_model_id(text: str) -> bool:
    """A replacement value that is an id, not prose like 'the most capable model'."""
    return bool(_MODEL_ID.match((text or "").strip().lower()))


def is_floating(raw: str) -> bool:
    return lifecycle_key(raw).endswith("-latest")


# ── platforms ──────────────────────────────────────────────────────────────

FIRST_PARTY = ("anthropic", "openai", "google", "xai", "mistral", "cohere", "deepseek", "groq", "meta")
_FEED_PROVIDER = {"openai": "openai", "anthropic": "anthropic", "google": "google", "google-ai": "google",
                  "gemini": "google", "google-vertex": "vertex", "vertex": "vertex", "google-vertex-ai": "vertex",
                  "azure": "azure", "azure-ai-foundry": "azure", "aws-bedrock": "bedrock", "bedrock": "bedrock",
                  "aws": "bedrock", "amazon-bedrock": "bedrock", "groq": "groq", "cohere": "cohere", "xai": "xai",
                  "x-ai": "xai", "mistral": "mistral", "deepseek": "deepseek", "openrouter": "openrouter"}
_OPENROUTER_VENDOR = {"anthropic": "anthropic", "openai": "openai", "google": "google", "x-ai": "xai",
                      "mistralai": "mistral", "cohere": "cohere", "deepseek": "deepseek", "meta-llama": "meta"}
_NODE_PLATFORM = (
    ("AzureOpenAi", "azure"), ("AwsBedrock", "bedrock"), ("GoogleVertex", "vertex"), ("OpenRouter", "openrouter"),
    ("Anthropic", "anthropic"), ("anthropic", "anthropic"), ("GoogleGemini", "google"), ("googleGemini", "google"),
    ("Groq", "groq"), ("Mistral", "mistral"), ("mistralAi", "mistral"), ("XAiGrok", "xai"), ("xAiGrok", "xai"),
    ("DeepSeek", "deepseek"), ("deepSeek", "deepseek"), ("Cohere", "cohere"), ("OpenAi", "openai"),
    ("openAi", "openai"),
)
_HOST_PLATFORM = {"api.openai.com": "openai", "api.anthropic.com": "anthropic", "openrouter.ai": "openrouter",
                  "generativelanguage.googleapis.com": "google", "api.mistral.ai": "mistral", "api.x.ai": "xai",
                  "api.groq.com": "groq", "api.deepseek.com": "deepseek"}
_GENAI_PROVIDER = {"anthropic": "anthropic", "openai": "openai", "aws.bedrock": "bedrock",
                   "azure.ai.openai": "azure", "azure.ai.inference": "azure", "az.ai.openai": "azure",
                   "gcp.vertex_ai": "vertex", "gcp.gemini": "google", "gcp.gen_ai": "google",
                   "openrouter": "openrouter",
                   "groq": "groq", "mistral_ai": "mistral", "x_ai": "xai", "xai": "xai", "deepseek": "deepseek",
                   "cohere": "cohere", "ollama": "local", "lmstudio": "local"}
_NAME_VENDOR = (
    (("claude",), "anthropic"),
    (("gpt", "o1", "o3", "o4", "chatgpt", "text-embedding", "whisper", "dall-e", "tts-", "davinci", "babbage",
      "omni-moderation", "codex"), "openai"),
    (("gemini", "gemma", "text-bison", "chat-bison", "imagen", "veo"), "google"),
    (("grok",), "xai"),
    (("mistral", "mixtral", "codestral", "pixtral", "ministral", "magistral", "devstral"), "mistral"),
    (("command", "embed-english", "embed-multilingual", "rerank"), "cohere"),
    (("deepseek",), "deepseek"),
    (("llama", "meta-llama"), "meta"),
)


def feed_platform(provider: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (provider or "").lower()).strip("-")
    return _FEED_PROVIDER.get(slug, slug)


def node_platform(node_type: str) -> str:
    short = (node_type or "").rsplit(".", 1)[-1]
    for marker, platform in _NODE_PLATFORM:
        if marker in short:
            return platform
    return ""


def host_platform(host: str) -> str:
    return _HOST_PLATFORM.get((host or "").lower(), "")


def vendor_from_name(model: str) -> str:
    """First-party vendor guessed from the model name, or ''."""
    raw = (model or "").strip().lower()
    if "/" in raw:
        vendor = raw.split("/", 1)[0]
        if vendor in _OPENROUTER_VENDOR:
            return _OPENROUTER_VENDOR[vendor]
    key = lifecycle_key(raw)
    for prefixes, vendor in _NAME_VENDOR:
        if key.startswith(prefixes):
            return vendor
    return ""


def genai_platform(provider: str) -> str:
    """Platform for an OTel `gen_ai.provider.name` (or legacy `gen_ai.system`) value. Local hosts map to `local`."""
    p = (provider or "").strip().lower()
    return _GENAI_PROVIDER.get(p, feed_platform(p) if p else "")


def runtime_platform(model: str, node_type: str = "", provider: str = "") -> str:
    """Platform for a runtime ref: GenAI provider, node type, `vendor/model` means OpenRouter, then the name."""
    p = genai_platform(provider) or node_platform(node_type)
    if p:
        return p
    if "/" in (model or "") and not (model or "").lower().startswith("models/"):
        return "openrouter"
    return vendor_from_name(model)


def match_platforms(platform: str, model_raw: str) -> list[str]:
    """Catalog platforms whose lifecycle applies to a ref, most specific first."""
    if platform == "openrouter":
        upstream = vendor_from_name(model_raw)
        return [p for p in ("openrouter", upstream) if p]
    if platform:
        return [platform]
    guess = vendor_from_name(model_raw)
    return [guess] if guess else []
