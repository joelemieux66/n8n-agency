"""Agent roster API — event ingest, reads, workflow runner, and builder."""

from __future__ import annotations

import asyncio
import importlib
import logging
import re
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from backend.auth_gate import require_agents_enabled, require_trusted_request
from backend.model_defaults import PYDANTIC_AI_FAST
from backend.roles import is_install_admin, require_install_admin

from . import storage

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/agents",
    tags=["agents"],
    dependencies=[Depends(require_trusted_request)],
)

_SLUG_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")


def _check_slug(slug: str) -> None:
    if not _SLUG_RE.match(slug):
        raise HTTPException(status_code=400, detail="invalid_slug")


# ── Event ingest ─────────────────────────────────────────────────────────────


class AgentEvent(BaseModel):
    """Flexible event shape.

    Canonical shape from our hook wrapper:
      { event: 'agent.started' | 'agent.completed',
        run_id: str,
        session_id: str,
        parent_run_id: str | None,
        subagent_type, description, prompt, result, error,
        token_usage: dict }

    We also accept the raw Claude Code hook body (hook_event_name, tool_name,
    tool_input, tool_response) and translate it.
    """

    event: str | None = None
    run_id: str | None = None
    session_id: str | None = None
    parent_run_id: str | None = None
    subagent_type: str | None = None
    description: str | None = None
    prompt: str | None = None
    result: str | None = None
    error: str | None = None
    token_usage: dict[str, Any] | None = None

    # Raw Claude Code hook fields (optional, coerced)
    hook_event_name: str | None = None
    tool_name: str | None = None
    tool_input: dict[str, Any] | None = None
    tool_response: dict[str, Any] | None = None


def _coerce(payload: AgentEvent) -> dict[str, Any]:
    """Normalize whichever shape came in into {event, fields...}."""
    if payload.event:
        return payload.model_dump(exclude_none=True)

    # Translate Claude Code hook body.
    if payload.hook_event_name == "PreToolUse" and payload.tool_name == "Agent":
        ti = payload.tool_input or {}
        return {
            "event": "agent.started",
            "session_id": payload.session_id or "unknown",
            "run_id": payload.run_id,  # may be None; storage will generate one
            "parent_run_id": payload.parent_run_id,
            "subagent_type": ti.get("subagent_type", ""),
            "description": ti.get("description", ""),
            "prompt": ti.get("prompt", ""),
        }
    if payload.hook_event_name == "PostToolUse" and payload.tool_name == "Agent":
        tr = payload.tool_response or {}
        return {
            "event": "agent.completed",
            "run_id": payload.run_id or "",
            "result": tr.get("result", "") or tr.get("content", ""),
            "error": tr.get("error", ""),
            "token_usage": tr.get("usage"),
        }

    return {"event": "unknown", "raw": payload.model_dump(exclude_none=True)}


@router.post("/events", dependencies=[Depends(require_install_admin)])
async def ingest_event(payload: AgentEvent):
    data = _coerce(payload)
    evt = data.get("event")

    if evt == "agent.started":
        res = await storage.start_run(
            session_id=data.get("session_id") or "unknown",
            subagent_type=data.get("subagent_type") or "",
            description=data.get("description") or "",
            prompt=data.get("prompt") or "",
            parent_run_id=data.get("parent_run_id"),
            run_id=data.get("run_id"),
        )
        return {"ok": True, "event": evt, **res}

    if evt == "agent.completed":
        run_id = data.get("run_id")
        if not run_id:
            raise HTTPException(status_code=400, detail="run_id_required")
        res = await storage.complete_run(
            run_id=run_id,
            result=data.get("result") or "",
            error=data.get("error") or "",
            token_usage=data.get("token_usage"),
        )
        if not res:
            raise HTTPException(status_code=404, detail="run_not_found")
        return {"ok": True, "event": evt, **res}

    return {"ok": False, "event": evt, "reason": "unrecognized_event"}


# ── Reads ────────────────────────────────────────────────────────────────────


@router.get("/sessions", dependencies=[Depends(require_install_admin)])
async def list_sessions(limit: int = 50):
    sessions = await storage.list_sessions(limit=limit)
    return {"count": len(sessions), "sessions": sessions}


@router.get("/sessions/{session_id}", dependencies=[Depends(require_install_admin)])
async def get_session(session_id: str):
    runs = await storage.get_session_runs(session_id)
    if not runs:
        raise HTTPException(status_code=404, detail="session_not_found")
    return {"session_id": session_id, "count": len(runs), "runs": runs}


@router.get("/live", dependencies=[Depends(require_install_admin)])
async def live_runs():
    runs = await storage.get_live_runs()
    return {"count": len(runs), "runs": runs}


@router.get("/runs/{run_id}", dependencies=[Depends(require_install_admin)])
async def get_run(run_id: str):
    run = await storage.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="run_not_found")
    return run


@router.get("/runs/{run_id}/steps", dependencies=[Depends(require_install_admin)])
async def get_run_steps(run_id: str):
    """Return child step runs for a parent run (tool calls recorded by pydantic_runner)."""
    run = await storage.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="run_not_found")
    steps = await storage.get_run_steps(run_id)
    return {"run_id": run_id, "count": len(steps), "steps": steps}


@router.post("/gc", dependencies=[Depends(require_install_admin)])
async def gc_stale():
    """Manually trigger the stale-run sweeper. Runs older than 1h in
    status='running' get flipped to 'stale'. Useful after a hook misfire.
    """
    count = await storage.gc_stale_runs()
    return {"stale_marked": count}


# ── Pydantic AI runner endpoint ───────────────────────────────────────────────


class _PydanticRunRequest(BaseModel):
    prompt: str
    session_id: str = "dashboard"
    description: str = ""
    model: str = PYDANTIC_AI_FAST
    system_prompt: str = "You are a helpful assistant inside n8n Agency."


@router.post("/pydantic/run", dependencies=[Depends(require_install_admin)])
async def run_pydantic_agent(body: _PydanticRunRequest):
    """Trigger an ad-hoc Pydantic AI agent run tracked in the Agents tab.

    Requires pydantic-ai[anthropic,openai] to be installed (assistant extras).
    Returns the run_id immediately; the run record updates in the DB as it progresses.
    """
    try:
        from pydantic_ai import Agent

        from .pydantic_runner import AgentRunner
    except ImportError:
        raise HTTPException(
            status_code=503,
            detail="pydantic-ai not installed — add assistant extras: pip install 'n8n-agency[assistant]'",
        )

    agent = Agent(body.model, system_prompt=body.system_prompt)
    runner = AgentRunner()

    import asyncio

    async def _run_bg():
        try:
            await runner.run(
                agent,
                body.prompt,
                session_id=body.session_id,
                description=body.description or body.prompt[:80],
            )
        except Exception:
            pass  # errors already recorded in the run record

    asyncio.create_task(_run_bg())
    return {"ok": True, "session_id": body.session_id, "queued": True}


# ── Workflow registry ─────────────────────────────────────────────────────────


@router.get("/workflows")
async def list_workflows(request: Request):
    """List all available workflows: built-in registry + saved agent files."""
    from .builder import list_agent_files, read_agent_metadata
    from .workflows import REGISTRY

    builtin = list(REGISTRY.values())

    if not is_install_admin(request):
        return {"count": len(builtin), "workflows": builtin}

    saved = []
    for fname in list_agent_files():
        meta = read_agent_metadata(fname)
        saved.append(
            {
                "id": f"file:{fname}",
                "name": meta.get("name", fname),
                "description": meta.get("description", ""),
                "default_prompt": meta.get("prompt", ""),
                "source": "file",
                "filename": fname,
            }
        )

    return {"count": len(builtin) + len(saved), "workflows": builtin + saved}


class _WorkflowRunRequest(BaseModel):
    prompt: str = ""
    session_id: str = ""


@router.post("/workflows/{workflow_id}/run", dependencies=[Depends(require_install_admin)])
async def run_workflow(workflow_id: str, body: _WorkflowRunRequest):
    """Run a named built-in workflow. Queues the run and returns immediately."""
    try:
        from pydantic_ai import Agent  # noqa: F401

        from .pydantic_runner import AgentRunner
    except ImportError:
        raise HTTPException(
            status_code=503,
            detail="pydantic-ai not installed — rebuild with assistant extras",
        )

    from .workflows import REGISTRY

    wf = REGISTRY.get(workflow_id)
    if not wf:
        raise HTTPException(status_code=404, detail="workflow_not_found")

    try:
        module = importlib.import_module(wf["module_path"])
        agent = module.create_agent()
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"workflow_load_failed: {exc}")

    # Agents declared with deps_type=<dataclass> need the caller to construct
    # deps and invoke via a dedicated route. The generic runner has no way
    # to synthesize typed deps from a workflow_id alone; refuse rather than
    # crash deep in tool execution.
    deps_type = getattr(agent, "deps_type", None)
    if deps_type is not None and deps_type is not type(None):  # noqa: E721
        raise HTTPException(
            status_code=409,
            detail=(
                f"workflow {workflow_id!r} requires typed deps; invoke its "
                "dedicated route instead of the generic workflow runner"
            ),
        )

    prompt = body.prompt or wf["default_prompt"]
    session_id = body.session_id or f"workflow:{workflow_id}"

    from backend.config import settings

    # S2.5: use subprocess runner when Vault is configured; in-process fallback otherwise.
    if settings.vault_proxy_url and workflow_id in ("health-check", "error-analyzer"):
        import uuid

        from backend.modules.execution_contracts.contracts import ExecutionContract, compute_agent_hash

        from . import subprocess_runner
        from .workflows import SUBPROCESS_AGENTS

        agent_path = SUBPROCESS_AGENTS[workflow_id]
        contract = ExecutionContract(
            run_id=uuid.uuid4().hex,
            agent_slug=workflow_id.replace("-", "_"),
            tenant_id="default",
            allowed_secrets=["anthropic_api_key"],
            max_wall_clock_seconds=300,
            agent_definition_hash=compute_agent_hash(
                __import__("pathlib").Path(agent_path).parent
            ),
        )

        # Map workflow_id to the env var the subprocess entry point reads.
        _prompt_env = {
            "health-check": "AGD_HEALTH_PROMPT",
            "error-analyzer": "AGD_ANALYZER_PROMPT",
        }
        extra_env = {
            _prompt_env[workflow_id]: prompt,
            "AGD_AGENT_SESSION_ID": session_id,
        }

        async def _bg_subprocess() -> None:
            try:
                await subprocess_runner.run(agent_path, contract, extra_env=extra_env)
            except Exception as exc:
                logger.exception(
                    "subprocess workflow %s failed (run_id=%s): %s",
                    workflow_id, contract.run_id, exc,
                )

        asyncio.create_task(_bg_subprocess())
    else:
        runner = AgentRunner()

        async def _bg() -> None:
            try:
                await runner.run(
                    agent, prompt, session_id=session_id, description=wf["name"]
                )
            except Exception:
                pass

        asyncio.create_task(_bg())

    return {"ok": True, "workflow_id": workflow_id, "session_id": session_id, "queued": True}


# ── Agent Builder ─────────────────────────────────────────────────────────────


@router.get("/builder/templates", dependencies=[Depends(require_agents_enabled)])
async def builder_templates():
    from .builder import TEMPLATES
    return {"templates": list(TEMPLATES.keys())}


@router.get("/builder/files", dependencies=[Depends(require_install_admin), Depends(require_agents_enabled)])
async def builder_list_files():
    from .builder import list_agent_files, read_agent_metadata
    files = []
    for name in list_agent_files():
        meta = read_agent_metadata(name)
        files.append({"name": name, "label": meta.get("name", name), "description": meta.get("description", "")})
    return {"files": files}


@router.get("/builder/files/{name}", dependencies=[Depends(require_install_admin), Depends(require_agents_enabled)])
async def builder_read_file(name: str):
    from .builder import read_agent_file
    try:
        code = read_agent_file(name)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="file_not_found")
    except ValueError:
        raise HTTPException(status_code=400, detail="invalid_filename")
    return {"name": name, "code": code}


class _SaveRequest(BaseModel):
    code: str


@router.post("/builder/files/{name}", dependencies=[Depends(require_install_admin), Depends(require_agents_enabled)])
async def builder_save_file(name: str, body: _SaveRequest):
    from .builder import save_agent_file
    try:
        save_agent_file(name, body.code)
    except ValueError:
        raise HTTPException(status_code=400, detail="invalid_filename")
    return {"ok": True, "name": name}


@router.delete("/builder/files/{name}", dependencies=[Depends(require_install_admin), Depends(require_agents_enabled)])
async def builder_delete_file(name: str):
    from .builder import delete_agent_file
    try:
        delete_agent_file(name)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="file_not_found")
    except ValueError:
        raise HTTPException(status_code=400, detail="invalid_filename")
    return {"ok": True}


@router.post("/builder/run", status_code=410)
async def builder_run():
    """Previous clients must never run editor-supplied code in the dashboard."""
    raise HTTPException(status_code=410, detail="Local Agent Builder execution has been retired.")


class _AssistRequest(BaseModel):
    code: str
    question: str


@router.post("/builder/assist", dependencies=[Depends(require_install_admin), Depends(require_agents_enabled)])
async def builder_assist(body: _AssistRequest):
    """Get AI-generated suggestions for the current agent code."""
    from .builder import ai_assist
    reply = await ai_assist(body.code, body.question)
    return {"reply": reply}


# ── Bindings CRUD ─────────────────────────────────────────────────────────────
#
# Route order matters: /resolve must be registered before /{category} so that
# FastAPI (Starlette) doesn't swallow "resolve" as a category parameter.

from backend.modules.assistant.bindings.schema import (  # noqa: E402
    AgentBindings,
    ContainerBinding,
    DatabaseBinding,
    KnowledgeBinding,
    MCPBinding,
    SecretBinding,
)
from backend.modules.public_api.auth import require_install_admin_key  # noqa: E402

_CATEGORY_MODELS: dict[str, type] = {
    "databases": DatabaseBinding,
    "containers": ContainerBinding,
    "secrets": SecretBinding,
    "mcps": MCPBinding,
    "knowledge": KnowledgeBinding,
}


@router.get("/{slug}/bindings")
async def get_bindings(slug: str, _key: dict = Depends(require_install_admin_key)):
    """Return the agent's current AgentBindings (empty if no file exists)."""
    _check_slug(slug)
    from backend.modules.assistant.bindings.io import BindingsLoadError, load_bindings
    try:
        bindings = load_bindings(slug)
    except BindingsLoadError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return bindings.model_dump()


@router.post("/{slug}/bindings")
async def set_bindings(slug: str, body: AgentBindings, _key: dict = Depends(require_install_admin_key)):
    """Replace the agent's entire AgentBindings. Validates then atomically writes."""
    _check_slug(slug)
    from backend.modules.assistant.bindings.io import save_bindings
    save_bindings(slug, body)
    return body.model_dump()


@router.post("/{slug}/bindings/resolve")
async def resolve_bindings_endpoint(slug: str, _key: dict = Depends(require_install_admin_key)):
    """Resolve the agent's bindings against live infrastructure.

    Returns the ResolvedBindings dict (spec §4.1). Each category lists the
    concrete handles the runner would inject at spawn time. Use this to
    verify bindings are wired correctly before running the agent.
    Raises 422 if any binding is unsatisfiable.
    """
    _check_slug(slug)
    from backend.modules.assistant.bindings.resolver import (
        BindingResolveError,
        resolve_bindings,
    )
    try:
        result = await resolve_bindings(slug)
    except BindingResolveError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return result


@router.post("/{slug}/bindings/{category}")
async def add_binding(
    slug: str,
    category: str,
    request: Request,
    _key: dict = Depends(require_install_admin_key),
):
    """Append a single binding to a category. Alias collision → 409."""
    _check_slug(slug)
    if category not in _CATEGORY_MODELS:
        raise HTTPException(status_code=404, detail="unknown_category")

    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=422, detail="invalid_json")

    model_cls = _CATEGORY_MODELS[category]
    try:
        new_binding = model_cls.model_validate(body)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    from backend.modules.assistant.bindings.io import BindingsLoadError, load_bindings, save_bindings
    try:
        bindings = load_bindings(slug)
    except BindingsLoadError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    current: list[Any] = getattr(bindings, category)
    if any(b.alias == new_binding.alias for b in current):
        raise HTTPException(
            status_code=409,
            detail=f"alias '{new_binding.alias}' already exists in {category}",
        )

    updated = bindings.model_copy(update={category: current + [new_binding]})
    save_bindings(slug, updated)
    return new_binding.model_dump()


@router.delete("/{slug}/bindings/{category}/{alias}")
async def delete_binding(
    slug: str,
    category: str,
    alias: str,
    _key: dict = Depends(require_install_admin_key),
):
    """Remove a single binding by alias. 404 if the alias is not found."""
    _check_slug(slug)
    if category not in _CATEGORY_MODELS:
        raise HTTPException(status_code=404, detail="unknown_category")

    from backend.modules.assistant.bindings.io import BindingsLoadError, load_bindings, save_bindings
    try:
        bindings = load_bindings(slug)
    except BindingsLoadError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    current: list[Any] = getattr(bindings, category)
    trimmed = [b for b in current if b.alias != alias]
    if len(trimmed) == len(current):
        raise HTTPException(status_code=404, detail=f"alias '{alias}' not found in {category}")

    updated = bindings.model_copy(update={category: trimmed})
    save_bindings(slug, updated)
    return {"ok": True, "removed": alias, "category": category}
