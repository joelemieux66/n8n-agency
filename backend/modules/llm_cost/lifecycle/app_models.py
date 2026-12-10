"""Refs for the models n8n Agency itself is set to call: provider defaults, the model picker
fallback lists, the saved assistant jobs, and agent default and reviewer models."""

from __future__ import annotations

import datetime as dt
import logging
import os
from typing import Any, Optional

from backend.modules.llm_cost.lifecycle import catalog as cat
from backend.modules.llm_cost.lifecycle.keys import lifecycle_key, runtime_platform
from backend.modules.llm_cost.lifecycle.runtime import AGD_INSTANCE

logger = logging.getLogger(__name__)

# Assistant provider -> lifecycle platform. Ollama is local and has no lifecycle.
PROVIDER_PLATFORM = {"openrouter": "openrouter", "openai": "openai", "anthropic": "anthropic"}


def _ref(workflow_id: str, workflow_name: str, model: str, platform: str, source: str) -> Optional[dict]:
    key = lifecycle_key(model)
    if not key or not platform or platform == "local":
        return None
    return {"instance_id": AGD_INSTANCE, "workflow_id": workflow_id, "workflow_name": workflow_name,
            "platform": platform, "model_key": key, "model_raw": model, "node_names": [source], "node_types": [],
            "http_body": False, "dynamic": False, "unresolved": False, "workflow_active": None}


def provider_refs() -> list[Optional[dict]]:
    """Provider defaults and every id in the model picker fallback lists."""
    from backend.modules.assistant import providers

    out: list[Optional[dict]] = []
    for provider, model in providers.PROVIDER_DEFAULTS.items():
        platform = PROVIDER_PLATFORM.get(provider, "")
        out.append(_ref(f"app:default:{provider}", f"Provider default ({provider})", model, platform,
                        "PROVIDER_DEFAULTS"))
    for provider, models in (("openrouter", providers.OPENROUTER_MODELS), ("openai", providers.OPENAI_MODELS),
                             ("anthropic", providers.ANTHROPIC_MODELS)):
        for m in models:
            out.append(_ref(f"app:picker:{provider}", f"Model picker fallback list ({provider})",
                            str(m.get("id") or ""), PROVIDER_PLATFORM[provider], "fallback list"))
    return out


def job_refs() -> list[Optional[dict]]:
    """The model and fallback model of each assistant job, as saved or defaulted."""
    from backend.config import load_config
    from backend.modules.assistant import providers

    out: list[Optional[dict]] = []
    for surface, job in providers.build_jobs(load_config().get("assistant", {}) or {}).items():
        out.append(_ref(f"app:job:{surface}", f"Assistant job: {surface}", str(job.get("model") or ""),
                        PROVIDER_PLATFORM.get(str(job.get("provider") or ""), ""), "job model"))
        out.append(_ref(f"app:job:{surface}", f"Assistant job: {surface}", str(job.get("fallback_model") or ""),
                        PROVIDER_PLATFORM.get(str(job.get("fallback_provider") or ""), ""), "job fallback model"))
    return out


def agent_refs() -> list[Optional[dict]]:
    """Default and reviewer model of every agent, with the env override applied the way the runner does."""
    from backend.modules.langgraph_agent import registry

    out: list[Optional[dict]] = []
    for agent in registry.all_agents():
        model = os.environ.get(agent.model_env, agent.default_model) if agent.model_env else agent.default_model
        out.append(_ref(f"agent:{agent.id}", f"Agent: {agent.name}", model, runtime_platform(model), "default model"))
        if agent.reviewer_provider:
            reviewer = (os.environ.get(agent.reviewer_model_env, agent.reviewer_model)
                        if agent.reviewer_model_env else agent.reviewer_model)
            out.append(_ref(f"agent:{agent.id}", f"Agent: {agent.name}", reviewer,
                            PROVIDER_PLATFORM.get(agent.reviewer_provider, runtime_platform(reviewer)),
                            "reviewer model"))
    return out


def collect() -> list[dict]:
    """Every app model ref, one per (source, platform, model). A source that fails is logged and skipped."""
    merged: dict[tuple, dict] = {}
    for source in (provider_refs, job_refs, agent_refs):
        try:
            refs = source()
        except Exception as exc:
            logger.warning("lifecycle app model refs: %s failed: %s", source.__name__, exc)
            continue
        for r in refs:
            if r is None:
                continue
            cur = merged.setdefault((r["workflow_id"], r["platform"], r["model_key"]), r)
            if cur is not r:
                cur["node_names"] = [*cur["node_names"], *(n for n in r["node_names"] if n not in cur["node_names"])]
    return list(merged.values())


def lifecycle_of(platform: str, model: str, catalog: dict[str, dict], overrides: dict[str, dict],
                 today: str) -> Optional[dict]:
    """The catalog row a model resolves to on one platform, operator overrides applied. None when unlisted."""
    key = lifecycle_key(model)
    if not key:
        return None
    cid, _ = cat.resolve(platform, model, key, catalog, overrides)
    row = catalog.get(cid) if cid else None
    override = overrides.get(key) or (overrides.get(row["model_key"]) if row else None)
    return cat.apply_override(row, override, key, today, platform)


async def flag_models(provider: str, models: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Copies of a picker's model entries, with `lifecycle` set on the deprecated and retired ones."""
    from backend.modules.llm_cost.lifecycle import store as lstore

    platform = PROVIDER_PLATFORM.get((provider or "").lower(), "")
    if not platform or not models:
        return models
    try:
        catalog = await lstore.load_catalog()
        overrides = await lstore.load_overrides()
    except Exception as exc:
        logger.debug("lifecycle catalog not readable, models left unflagged: %s", exc)
        return models
    today = dt.datetime.now(dt.timezone.utc).date().isoformat()
    out = []
    for m in models:
        row = lifecycle_of(platform, str(m.get("id") or ""), catalog, overrides, today) if isinstance(m, dict) else None
        if row and row.get("status") in (cat.DEPRECATED, cat.RETIRED):
            m = {**m, "lifecycle": {"status": row["status"], "retiresOn": row.get("retires_on"),
                                    "replacements": row.get("replacements") or []}}
        out.append(m)
    return out
