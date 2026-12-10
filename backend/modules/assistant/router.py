"""AI Assistant API routes — chat, config, model listing, knowledge files."""

import os as _os
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel

from backend import audit
from backend.auth_gate import require_role
from backend.config import assistant_config, decrypt_value, get_active_instance, load_config, write_assistant
from backend.modules.assistant import approvals, providers
from backend.modules.assistant.baseline import loader as _baseline_loader
from backend.modules.assistant.baseline.schema import PutBaselineRequest
from backend.net import guarded_client
from backend.roles import is_install_admin, require_install_admin

router = APIRouter(prefix="/api/assistant", tags=["assistant"])

_admin = [Depends(require_install_admin)]

FILES_DIR = Path("data/assistant_files")
FILES_DIR.mkdir(parents=True, exist_ok=True)
MAX_TOTAL_BYTES = 20 * 1024 * 1024  # 20 MB
ALLOWED_EXTENSIONS = {
    ".txt", ".md", ".markdown", ".json", ".jsonl", ".csv",
    ".py", ".js", ".ts", ".html", ".css", ".yaml", ".yml",
    ".xml", ".sh", ".env", ".toml", ".ini", ".conf",
}


class ChatRequest(BaseModel):
    messages: list[dict]
    context: str = ""
    model: str = ""  # Deprecated: legacy single-field override (model id only)
    override: dict | None = None  # Full {provider, model} override. Session-only.
    fallback: dict | None = None  # Optional {provider, model} fallback used if primary fails.
    surface: str = ""  # identifies the calling UI: "codelab" | "triage" | "assistant"


# Per-area agents. Each surface (Code Lab / Error Triage / General Assistant)
# owns its provider, model, instructions, and optional fallback.
VALID_SURFACES = {"codelab", "triage", "assistant"}


class JobsRequest(BaseModel):
    # {surface: {provider, model, instructions, fallback_provider, fallback_model}}
    jobs: dict = {}


class ConfigRequest(BaseModel):
    provider: str = "openrouter"
    api_key: str = ""
    model: str = providers.PROVIDER_DEFAULTS["openrouter"]
    ollama_url: str = "http://localhost:11434"
    qdrant_url: str = ""
    qdrant_collection: str = ""
    system_prompt: str = ""
    codelab_instructions: str | None = None  # None = leave unchanged
    fallback_provider: str = ""
    fallback_model: str = ""
    fallback_api_key: str = ""


def _mask_key(raw: str) -> str:
    if not raw:
        return ""
    if raw.startswith("$"):
        return raw
    resolved = decrypt_value(raw)
    return resolved[:4] + "..." + resolved[-3:] if len(resolved) > 8 else "configured"


def _configured(ai: dict) -> bool:
    return bool(ai.get("api_key") or (
        ai.get("provider") == "ollama" and ai.get("ollama_url", "http://localhost:11434")
    ))


@router.get("/status", dependencies=[Depends(require_role("viewer"))])
async def assistant_status(installation: bool = Depends(is_install_admin)):
    ai = load_config().get("assistant", {})
    return {"configured": _configured(ai), "can_configure": installation}


@router.get("/config", dependencies=_admin)
async def get_config():
    """Get assistant configuration (keys masked)."""
    config = load_config()
    ai = config.get("assistant", {})
    raw_key = ai.get("api_key", "")
    key_display = _mask_key(raw_key)

    provider = ai.get("provider", "openrouter")
    ollama_url = ai.get("ollama_url", "http://localhost:11434")
    return {
        "configured": _configured(ai),
        # Per-surface jobs (Code Lab / Error Triage / General Assistant): each owns
        # its provider, model, instructions, and optional fallback.
        "jobs": providers.build_jobs(ai),
        "job_labels": providers.JOB_LABELS,
        "key_status": providers.provider_key_status(),
        "instruction_defaults": {
            "codelab": providers.default_codelab_instructions(),
            "triage": providers.default_triage_instructions(),
            "assistant": providers.default_assistant_instructions(),
        },
        "provider": provider,
        "api_key_display": key_display,
        "model": ai.get("model", providers.PROVIDER_DEFAULTS["openrouter"]),
        "ollama_url": ollama_url,
        "qdrant_url": ai.get("qdrant_url", ""),
        "qdrant_collection": ai.get("qdrant_collection", ""),
        "system_prompt": ai.get("system_prompt", ""),
        "fallback_provider": ai.get("fallback_provider", ""),
        "fallback_model": ai.get("fallback_model", ""),
        "fallback_api_key_display": _mask_key(ai.get("fallback_api_key", "")),
    }


@router.post("/jobs", dependencies=_admin)
async def save_jobs(req: JobsRequest):
    """Save the per-surface agents (Code Lab / Error Triage / General Assistant).

    Each entry is {provider, model, instructions, fallback_provider, fallback_model}.
    Provider keys are NOT stored here; they resolve from the secrets store by
    provider at chat time. Saving jobs never touches the Harness AGENTS.md.
    """
    ai = assistant_config()
    existing = providers.build_jobs(ai)
    incoming = req.jobs or {}
    cleaned: dict = {}
    for surface in providers.JOB_SURFACES:
        base = dict(existing.get(surface) or {})
        sel = incoming.get(surface)
        if isinstance(sel, dict):
            if sel.get("provider"):
                base["provider"] = str(sel["provider"]).strip()
            if "model" in sel:
                base["model"] = str(sel.get("model") or "").strip()
            if "instructions" in sel:
                base["instructions"] = str(sel.get("instructions") or "")
            if "fallback_provider" in sel:
                base["fallback_provider"] = str(sel.get("fallback_provider") or "").strip()
            if "fallback_model" in sel:
                base["fallback_model"] = str(sel.get("fallback_model") or "").strip()
        cleaned[surface] = base
    write_assistant({"jobs": cleaned})
    return {"success": True, "jobs": cleaned}


@router.post("/config", dependencies=_admin)
async def save_assistant_config(req: ConfigRequest):
    """Save assistant configuration. Each key is its own stored row; only the keys set here are written."""
    ai: dict = {}

    ai["provider"] = req.provider
    ai["model"] = req.model
    ai["ollama_url"] = req.ollama_url
    ai["qdrant_url"] = req.qdrant_url
    ai["qdrant_collection"] = req.qdrant_collection
    ai["system_prompt"] = req.system_prompt
    if req.codelab_instructions is not None:
        ai["codelab_instructions"] = req.codelab_instructions
    ai["fallback_provider"] = req.fallback_provider
    ai["fallback_model"] = req.fallback_model

    if req.fallback_api_key:
        if req.fallback_api_key.startswith("$"):
            ai["fallback_api_key"] = req.fallback_api_key
        else:
            from backend.config import encrypt_value
            ai["fallback_api_key"] = encrypt_value(req.fallback_api_key)

    # Only update key if provided (non-empty)
    if req.api_key:
        # Store $VAR references as-is, encrypt raw keys
        if req.api_key.startswith("$"):
            ai["api_key"] = req.api_key
        else:
            from backend.config import encrypt_value
            ai["api_key"] = encrypt_value(req.api_key)

    write_assistant(ai)
    return {"success": True}


def _check_instance_scope() -> None:
    if get_active_instance() == {}:
        raise HTTPException(status_code=403, detail="The selected instance is unavailable in this workspace.")


@router.post("/chat")
async def chat(
    req: ChatRequest,
    user: dict | None = Depends(require_role("operator")),
    installation: bool = Depends(is_install_admin),
):
    """Send a message to the AI assistant.

    Request body supports two override paths:
      - `model`: legacy single-field override (model id only, uses saved provider+key).
      - `override`: full `{provider, model}` object. When `override.provider` is
        given, the backend resolves the provider-specific secret at request time
        and uses that key for this one request. The saved config is never
        mutated, overrides are session-only.
      - `fallback`: optional `{provider, model}` object. Used only if primary
        fails. Response includes `served_by` and (when fallback served)
        `primary_error`.

    A state-changing tool the model selects is NOT executed here (unless
    AGD_ASSISTANT_AUTORUN=true). It comes back in `pending_actions` for the
    operator to confirm via POST /api/assistant/tools/confirm.
    """
    _check_instance_scope()
    # Resolve the job for this surface (Code Lab / Error Triage / General
    # Assistant). Each job owns its provider, model, instructions, and fallback.
    job = providers.get_job_config(req.surface)

    # An explicit session override (the inline picker) wins; otherwise the job's
    # configured provider and model. Both resolve their key the same way.
    override = (req.override if installation else None) or {"provider": job["provider"], "model": job["model"]}
    fallback = req.fallback if installation else None
    if fallback is None and job.get("fallback_provider"):
        fallback = {"provider": job["fallback_provider"], "model": job.get("fallback_model", "")}

    with audit.with_actor(user):
        result = await providers.chat(
            req.messages,
            req.context,
            model_override=req.model if installation else "",
            override=override,
            fallback=fallback,
            surface=req.surface,
            instructions=job["instructions"],
            installation=installation,
        )
    if "error" in result:
        raise HTTPException(status_code=502, detail=result["error"])
    return result


# ── Tool confirmation gate ────────────────────────────────────────────────────


class ToolActionRequest(BaseModel):
    id: str


@router.post("/tools/confirm")
async def confirm_tool(
    req: ToolActionRequest,
    user: dict | None = Depends(require_role("operator")),
    installation: bool = Depends(is_install_admin),
):
    """Execute a state-changing tool call the assistant proposed.

    The human boundary in front of the assistant's write tools: the id only
    exists because a chat turn produced a proposal, it is single-use, it
    expires, and reaching this route takes an operator identity. A prompt
    injection can make the model propose an action; it cannot click.
    """
    _check_instance_scope()
    record = approvals.pop(req.id, installation=installation)
    if record is None:
        raise HTTPException(
            status_code=404,
            detail="This action is no longer pending. It may have expired, already run, or been declined.",
        )
    with audit.with_actor(user):
        try:
            result = await approvals.execute_approved(record)
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"Tool execution failed: {e}") from e
    return {"success": True, "tool": record["tool"], "result": result}


@router.post("/tools/reject")
async def reject_tool(
    req: ToolActionRequest,
    user: dict | None = Depends(require_role("operator")),
    installation: bool = Depends(is_install_admin),
):
    """Discard a proposed tool call the operator declined."""
    with audit.with_actor(user):
        found = approvals.reject(req.id, installation=installation)
    return {"success": found}


@router.get("/model-defaults", dependencies=[Depends(require_role("viewer"))])
async def model_defaults_route():
    """The model ids the app picks for itself, so the UI holds no copy of them.

    `providers` maps each assistant provider to its default model, `agent` is the
    default for a new fleet agent, `agent_pydantic_ai` the same as a Pydantic AI
    model string.
    """
    from backend import model_defaults

    return model_defaults.as_dict()


@router.get("/models", dependencies=_admin)
async def list_models(provider: str = "openrouter", ollama_url: str = ""):
    """List available models for a provider.

    Strategy:
      - For `ollama`, always hits the live /api/tags endpoint.
      - For `anthropic` / `openai` / `openrouter`, calls the live /v1/models
        endpoint when an API key is configured (resolved from the conventional
        `$ANTHROPIC_KEY` / `$OPEN_AI_KEY` / `$OPEN_ROUTER_KEY` secrets). Result
        is cached in-memory for 5 minutes.
      - On any failure (missing key, auth error, network, timeout) we return
        the hardcoded fallback list. The client always sees SOME models.

    Response shape: `{"models": [...], "provider": "<p>", "source": "live"
    | "cached" | "fallback", "default": "<provider default id>", "cached_at": <ts>?}`.
    """
    p = (provider or "").lower()
    if p == "ollama":
        url = ollama_url
        if not url:
            cfg = providers.get_assistant_config()
            url = cfg.get("ollama_url", "http://localhost:11434")
        models = await providers.list_ollama_models(url)
        source = "live" if models else "fallback"
        return {"models": models, "provider": "ollama", "source": source,
                "default": providers.PROVIDER_DEFAULTS["ollama"]}

    if p in ("anthropic", "openai", "openrouter"):
        result = await providers.list_provider_models(p)
        result["provider"] = p
        result["default"] = providers.PROVIDER_DEFAULTS[p]
        # Deprecated and retired entries carry a `lifecycle` block from the model lifecycle catalog.
        from backend.modules.llm_cost.lifecycle import app_models

        result["models"] = await app_models.flag_models(p, result["models"])
        return result

    # Unknown provider — return empty list without crashing.
    return {"models": [], "provider": p, "source": "fallback", "default": ""}


@router.post("/test", dependencies=_admin)
async def test_connection():
    """Test the AI assistant connection (uses saved config)."""
    result = await providers.chat(
        [{"role": "user", "content": "Respond with just 'Connected!' if you can read this."}]
    )
    if "error" in result:
        return {"connected": False, "error": result["error"]}
    return {"connected": True, "model": result.get("model", ""), "response": result.get("response", "")}


class TestCredsRequest(BaseModel):
    provider: str
    api_key: str = ""
    model: str = ""
    ollama_url: str = ""


@router.post("/test-creds", dependencies=_admin)
async def test_creds(req: TestCredsRequest):
    """Test arbitrary AI provider creds without saving. Used by the setup wizard."""
    import httpx
    p = req.provider
    try:
        if p == "openrouter":
            async with httpx.AsyncClient(timeout=10) as c:
                r = await c.get(
                    "https://openrouter.ai/api/v1/models",
                    headers={"Authorization": f"Bearer {req.api_key}"},
                )
                if r.status_code == 200:
                    return {"ok": True, "model": req.model or providers.PROVIDER_DEFAULTS["openrouter"]}
                return {"ok": False, "error": f"HTTP {r.status_code}: {r.text[:200]}"}
        if p == "openai":
            async with httpx.AsyncClient(timeout=10) as c:
                r = await c.get(
                    "https://api.openai.com/v1/models",
                    headers={"Authorization": f"Bearer {req.api_key}"},
                )
                if r.status_code == 200:
                    return {"ok": True, "model": req.model or providers.PROVIDER_DEFAULTS["openai"]}
                return {"ok": False, "error": f"HTTP {r.status_code}: {r.text[:200]}"}
        if p == "anthropic":
            async with httpx.AsyncClient(timeout=10) as c:
                r = await c.get(
                    "https://api.anthropic.com/v1/models",
                    headers={"x-api-key": req.api_key, "anthropic-version": "2023-06-01"},
                )
                if r.status_code == 200:
                    return {"ok": True, "model": req.model or providers.PROVIDER_DEFAULTS["anthropic"]}
                return {"ok": False, "error": f"HTTP {r.status_code}: {r.text[:200]}"}
        if p == "ollama":
            base = (req.ollama_url or req.api_key or "http://localhost:11434").rstrip("/")
            async with guarded_client(timeout=10) as c:
                r = await c.get(f"{base}/api/tags")
                if r.status_code == 200:
                    return {"ok": True, "model": req.model or "llama3"}
                return {"ok": False, "error": f"HTTP {r.status_code}: {r.text[:200]}"}
        return {"ok": False, "error": f"Unknown provider: {p}"}
    except Exception as e:
        return {"ok": False, "error": str(e)}


# ── Baseline (C3 Constitution) ────────────────────────────────────────────────


def _assert_constitution_enabled() -> None:
    """Raise HTTP 503 when AGD_CONSTITUTION_ENABLED=false."""
    if _os.environ.get("AGD_CONSTITUTION_ENABLED", "true").lower() in {"false", "0", "no"}:
        raise HTTPException(status_code=503, detail="C3 disabled by AGD_CONSTITUTION_ENABLED=false")


@router.get("/baseline", dependencies=_admin)
async def get_baseline():
    """Return the current constitution.

    Response: {"version": int, "updated": ISO8601, "overrideable_sections": [str],
               "content": str, "size": int}
    """
    _assert_constitution_enabled()
    return await _baseline_loader.read()


@router.put("/baseline", dependencies=_admin)
async def put_baseline(req: PutBaselineRequest):
    """Replace the constitution body.

    Optimistic concurrency: ``expected_version`` must match the on-disk version.
    Returns 409 on mismatch, 413 when the body exceeds 64 KiB.
    """
    _assert_constitution_enabled()
    return await _baseline_loader.write(
        expected_version=req.expected_version,
        content=req.content,
        overrideable_sections=req.overrideable_sections,
    )


# ── Knowledge Files ────────────────────────────────────────────────────────────

def _total_files_size() -> int:
    return sum(f.stat().st_size for f in FILES_DIR.iterdir() if f.is_file())


@router.get("/files", dependencies=_admin)
async def list_files():
    """List uploaded knowledge files."""
    files = []
    for f in sorted(FILES_DIR.iterdir()):
        if f.is_file():
            files.append({"name": f.name, "size": f.stat().st_size})
    total = sum(f["size"] for f in files)
    return {"files": files, "total_bytes": total, "max_bytes": MAX_TOTAL_BYTES}


@router.post("/files", dependencies=_admin)
async def upload_file(file: UploadFile = File(...)):
    """Upload a knowledge file (text formats only, 20 MB total cap)."""
    ext = Path(file.filename).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        allowed = ", ".join(sorted(ALLOWED_EXTENSIONS))
        raise HTTPException(
            status_code=400,
            detail=f"File type '{ext}' not allowed. Supported: {allowed}",
        )

    content = await file.read()

    # Check total size after upload
    current = _total_files_size()
    if current + len(content) > MAX_TOTAL_BYTES:
        remaining = MAX_TOTAL_BYTES - current
        raise HTTPException(
            status_code=400,
            detail=f"Storage limit reached. {remaining / 1024:.0f} KB remaining of 20 MB total."
        )

    # Sanitize filename — no path traversal
    safe_name = Path(file.filename).name.replace("..", "").replace("/", "_").replace("\\", "_")
    dest = FILES_DIR / safe_name
    dest.write_bytes(content)

    return {"success": True, "name": safe_name, "size": len(content)}


@router.delete("/files/{filename}", dependencies=_admin)
async def delete_file(filename: str):
    """Delete a knowledge file."""
    # Prevent path traversal
    safe_name = Path(filename).name
    dest = FILES_DIR / safe_name
    if not dest.exists():
        raise HTTPException(status_code=404, detail="File not found")
    dest.unlink()
    return {"success": True}
