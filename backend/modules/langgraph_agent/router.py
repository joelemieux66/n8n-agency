"""FastAPI routes for the managed LangGraph agent fleet.

  GET  /api/langgraph/agents      catalog of registered agents (cards)
  POST /api/langgraph/triage      kick a run {agent_id?, error_id?, execution_id?, prompt?} -> {run_id}
  GET  /api/langgraph/runs        list past runs (no big blobs); ?agent_id= filters
  GET  /api/langgraph/runs/{id}   full run detail (events log + triage markdown)
  DELETE /api/langgraph/runs/{id} remove a run row

Fire-and-forget like the research module: POST returns immediately, the runner
broadcasts `langgraph:run` progress over the WebSocket. The route is
agent-agnostic: it resolves an AgentDef by id and the runner dispatches to that
agent's graph.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from backend.auth_gate import current_user, require_agents_enabled
from backend.config import ALL_WORKSPACES
from backend.model_defaults import CLAUDE_FAST
from backend.roles import require_install_admin
from backend.workspaces import current_workspace

from . import registry, runner, storage
from . import settings as fleet_settings

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/langgraph", tags=["langgraph"])

_AGENT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


def _slugify(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (name or "").strip().lower()).strip("-")[:64]


class TriageRequest(BaseModel):
    agent_id: str = Field(default="", description="Which managed agent to run. Blank = default (error-triage).")
    error_id: Optional[int] = Field(default=None, description="A specific n8n Agency error id to triage.")
    execution_id: str = Field(
        default="",
        description="An n8n execution id to triage (the Errors view path). Checked against n8n first.",
    )
    prompt: str = Field(default="", description="Free-form request. Blank triages the most recent error.")


class RegisterAgentRequest(BaseModel):
    name: str = Field(..., description="Display name; the id is derived from it unless `id` is set.")
    id: str = Field(default="", description="Optional explicit slug id (else derived from name).")
    framework: str = Field(default="langgraph", description="langgraph | pydantic-ai")
    code: str = Field(..., description="The agent's graph.py source (pure factory: build(llm, tools, checkpointer)).")
    model: str = Field(default=CLAUDE_FAST)
    model_env: str = Field(default="")
    max_tokens: int = Field(default=2048)
    tools: list[str] = Field(default_factory=list)
    hitl: bool = Field(default=False)
    badges: list[str] = Field(default_factory=list)
    tagline: str = Field(default="")
    description: str = Field(default="")
    run_hint: str = Field(default="")
    uses_errors: bool = Field(default=True)


class ResumeRequest(BaseModel):
    action: str = Field(default="approve", description="Human verdict: approve | edit | reject.")
    edited: str = Field(default="", description="The edited fix text, when action=edit.")
    mode: str = Field(default="dry_run", description="For write agents: dry_run | live.")
    choice: int | None = Field(default=None, description="1-based pick when the gate offers choices.")


@router.get("/status")
async def fleet_status():
    """Whether the Agent Fleet + Code Lab Agent Builder are shown, and why."""
    from importlib.util import find_spec

    from backend.config import agents_enabled

    try:
        installed = find_spec("langgraph") is not None
    except (ImportError, ValueError):
        installed = False
    return {"agents_enabled": agents_enabled(), "langgraph_installed": installed}


@router.get("/tools", dependencies=[Depends(require_install_admin)])
async def list_tools():
    """The tool catalog a workspace agent can declare in its manifest (for the
    Code Lab register dialog). Empty when the langgraph extra is absent."""
    try:
        from . import tools_local, tools_mcp

        try:
            await tools_mcp.prefetch_all()
        except Exception:  # noqa: BLE001 - a down MCP server hides only its own tools
            pass
        return {"tools": tools_local.tool_catalog() + tools_mcp.catalog()}
    except Exception:  # noqa: BLE001 - extra not installed: nothing to offer
        return {"tools": []}


@router.post("/agents", dependencies=[Depends(require_install_admin), Depends(require_agents_enabled)])
async def register_agent(req: RegisterAgentRequest):
    """Register (create or update) an operator-authored agent in the workspace.

    Writes the reviewed source outside the editable Notes vault. The registry re-discovers
    workspace agents on every read, so it appears in the catalog immediately.
    The agent's graph.py runs IN-PROCESS when the agent is run, so this is an
    installation administrator surface and every registration is audited.
    """
    from backend import audit

    from . import vault_agents

    agent_id = (req.id or _slugify(req.name)).strip()
    if not _AGENT_ID_RE.match(agent_id):
        raise HTTPException(status_code=400, detail="Invalid agent id: use a lowercase slug, e.g. 'my-agent'.")
    if agent_id in registry.builtin_ids():
        raise HTTPException(status_code=409, detail=f"'{agent_id}' is a built-in agent; choose a different name.")
    # Validate the code parses before writing a broken agent.
    try:
        compile(req.code, f"<{agent_id}/graph.py>", "exec")
    except SyntaxError as e:
        raise HTTPException(status_code=400, detail=f"graph.py has a syntax error: {e}") from e
    try:
        manifest = vault_agents.AgentManifest(
            id=agent_id, name=req.name, framework=req.framework, model=req.model,
            model_env=req.model_env, max_tokens=req.max_tokens, tools=req.tools, hitl=req.hitl,
            badges=req.badges, tagline=req.tagline, description=req.description,
            run_hint=req.run_hint, uses_errors=req.uses_errors, enabled=True,
        )
    except Exception as e:  # noqa: BLE001 - surface validation errors to the UI
        raise HTTPException(status_code=400, detail=f"Invalid manifest: {e}") from e

    agent_dir = vault_agents._agents_dir() / agent_id
    try:
        agent_dir.mkdir(parents=True, exist_ok=True)
        (agent_dir / "graph.py").write_text(req.code, encoding="utf-8")
        (agent_dir / "agent.json").write_text(
            json.dumps(manifest.model_dump(), indent=2, ensure_ascii=False), encoding="utf-8"
        )
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"Could not write agent files: {e}") from e
    audit.record("langgraph.agent.registered", agent_id=agent_id, framework=req.framework, tools=req.tools)
    return {"ok": True, "id": agent_id, "name": req.name}


@router.delete("/agents/{agent_id}", dependencies=[Depends(require_install_admin)])
async def delete_agent(agent_id: str):
    """Archive an operator-authored (workspace) agent. Built-ins cannot be removed."""
    from backend import audit

    from . import vault_agents

    if agent_id in registry.builtin_ids():
        raise HTTPException(status_code=400, detail="Built-in agents cannot be deleted.")
    if not _AGENT_ID_RE.match(agent_id):
        raise HTTPException(status_code=400, detail="Invalid agent id.")
    if runner.is_live():
        raise HTTPException(status_code=409, detail="A run is in progress.")
    agent_dir = vault_agents._agents_dir() / agent_id
    if not agent_dir.is_dir():
        raise HTTPException(status_code=404, detail="Agent not found.")
    # Archive, never delete: the folder moves under vault/agents/_archive/<id>-<stamp>/.
    from datetime import datetime, timezone

    archive_root = vault_agents._agents_dir() / "_archive"
    archive_root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    shutil.move(str(agent_dir), str(archive_root / f"{agent_id}-{stamp}"))
    audit.record("langgraph.agent.archived", agent_id=agent_id)
    return {"ok": True, "id": agent_id}


@router.get("/agents")
async def list_agents():
    builtins = registry.builtin_ids()
    cards = []
    for a in registry.all_agents():
        card = a.card()
        # Built-ins are code-defined and cannot be removed; workspace agents can.
        card["builtin"] = a.id in builtins
        cards.append(card)
    return {"agents": cards, "default": registry.DEFAULT_AGENT_ID}


@router.get("/agents/{agent_id}/graph", dependencies=[Depends(require_install_admin), Depends(require_agents_enabled)])
async def agent_graph(agent_id: str):
    """Static topology (nodes + edges) for the in-app graph visualization.

    Builds the agent's graph with a throwaway, never-invoked model (no key, no
    network) purely to read its shape via compiled.get_graph(). The frontend
    lights up nodes live from the langgraph:run event stream."""
    agent = registry.get_agent(agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail=f"Unknown agent '{agent_id}'.")
    try:
        from langchain_anthropic import ChatAnthropic

        llm = ChatAnthropic(model=agent.default_model or CLAUDE_FAST, api_key="topology-only")
        try:
            compiled = (agent.build(llm, None, reviewer_llm=llm)
                        if agent.reviewer_provider else agent.build(llm, None))
        except TypeError:
            compiled = agent.build(llm, None)
        g = compiled.get_graph()
        nodes = list(g.nodes.keys())
        edges = [{"source": e.source, "target": e.target,
                  "conditional": bool(getattr(e, "conditional", False))} for e in g.edges]
        return {"nodes": nodes, "edges": edges}
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Could not build topology: {type(e).__name__}: {e}")


@router.post("/triage", dependencies=[Depends(require_install_admin), Depends(require_agents_enabled)])
async def start_triage(req: TriageRequest, workspace: str = Depends(current_workspace)):
    live = runner.is_live()
    if live:
        raise HTTPException(status_code=409, detail=f"A run is already in progress ({live}).")
    prompt = req.prompt.strip()
    execution_id = req.execution_id.strip()
    target = ""
    if execution_id and req.error_id is None:
        await _assert_execution_live(execution_id)
        target = f"exec:{execution_id}"
        prompt = _execution_kickoff(execution_id, prompt)
    try:
        run = await runner.start(req.agent_id, req.error_id, prompt, target=target, workspace_id=workspace)
    except runner.RunStartError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from None
    return {"run_id": run["id"], "run": run}


def _execution_kickoff(execution_id: str, prompt: str) -> str:
    """The task text for a run started from one n8n execution."""
    task = f"Triage n8n execution {execution_id}."
    return f"{task} {prompt}" if prompt else task


async def _assert_execution_live(execution_id: str) -> None:
    """Refuse to spend a run on an execution n8n no longer has.

    The local errors table outlives n8n's execution history (retention purge or
    a manual delete). Same detail shape as the errors module's triage endpoint so
    the Errors view renders one "purged" state for both.
    """
    from backend.config import get_active_instance_id
    from backend.modules.n8n_proxy import client as n8n

    try:
        live = await n8n.get_execution(execution_id)
    except Exception as exc:  # noqa: BLE001 - a lookup failure is reported as purged, not a 500
        logger.warning("triage pre-check n8n lookup failed for %s: %s", execution_id, exc)
        live = None
    if not live:
        raise HTTPException(
            status_code=404,
            detail={
                "code": "execution_purged",
                "message": (
                    f"Execution {execution_id} is in the local error log but no longer "
                    "exists in n8n (likely purged by retention or manually deleted). Triage skipped."
                ),
                "execution_id": execution_id,
                "instance_id": get_active_instance_id() or "",
            },
        )


@router.post("/runs/{run_id}/resume", dependencies=[Depends(require_install_admin), Depends(require_agents_enabled)])
async def resume_run(run_id: str, req: ResumeRequest, request: Request):
    """Resume a HITL run parked at a human-approval interrupt."""
    if not runner.is_paused(run_id):
        raise HTTPException(status_code=409, detail="Run is not awaiting approval.")
    if runner.is_live():
        raise HTTPException(status_code=409, detail="Another run is in progress.")
    decision = {"action": req.action, "edited": req.edited, "mode": req.mode, "choice": req.choice}
    # The approver is the signed-in identity, set here and never taken from the request body.
    user = await current_user(request)
    identity = user["username"] if user else ""
    if identity:
        decision["by"] = identity
        decision["approver"] = identity
    asyncio.create_task(runner.resume(run_id, decision))
    return {"ok": True}


@router.get("/runs", dependencies=[Depends(require_install_admin)])
async def list_runs(limit: int = 100, agent_id: str = "", workspace: str = Depends(current_workspace)):
    scoped = "" if workspace == ALL_WORKSPACES else workspace
    return {
        "runs": await storage.list_runs(limit=limit, agent_id=agent_id, workspace_id=scoped),
        "live_run_id": runner.is_live(),
        "workspace": workspace,
    }


@router.get("/runs/{run_id}", dependencies=[Depends(require_install_admin)])
async def get_run(run_id: str, workspace: str = Depends(current_workspace)):
    run = await storage.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found.")
    if workspace != ALL_WORKSPACES and (run.get("workspace_id") or "") != workspace:
        raise HTTPException(status_code=404, detail="Run not found.")
    return run


@router.delete("/runs/{run_id}", dependencies=[Depends(require_install_admin)])
async def delete_run(run_id: str):
    if runner.is_live() == run_id:
        raise HTTPException(status_code=409, detail="Run is in progress.")
    ok = await storage.delete_run(run_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Run not found.")
    return {"ok": True}


# ── AI Settings › Agents: provider, key and per-agent models ─────────────────


class FleetSettingsRequest(BaseModel):
    provider: Optional[str] = Field(default=None,
                                    description="anthropic | openai | openrouter; blank follows the assistant.")
    api_key_ref: Optional[str] = Field(default=None,
                                       description="$NAME secret for that provider; blank uses the convention key.")
    models: Optional[dict[str, str]] = Field(default=None, description="agent id -> model id; blank clears the choice.")


def _fleet_settings_payload() -> dict:
    saved = fleet_settings.load()
    provider, source = runner.fleet_provider()
    assistant = runner._assistant_settings().get("provider") or ""
    agents = []
    for a in registry.all_agents():
        model = runner.model_for(a)
        agents.append({
            "id": a.id, "name": a.name, "default_model": a.default_model, "model_env": a.model_env,
            "model": saved["models"].get(a.id, ""), "model_effective": runner.effective_model(provider, model),
            "framework": getattr(a, "framework", "langgraph"),
        })
    return {
        **saved,
        "provider_effective": provider,
        "provider_source": source,
        "assistant_provider": assistant,
        "key_present": bool(runner.resolve_provider_key(provider)),
        "providers": [{"id": p, "label": fleet_settings.PROVIDER_LABELS[p]} for p in fleet_settings.PROVIDERS],
        "agents": agents,
    }


@router.get("/settings", dependencies=[Depends(require_install_admin)])
async def get_fleet_settings():
    """Provider, key and per-agent models the fleet runs on, with the resolved values."""
    return _fleet_settings_payload()


@router.put("/settings", dependencies=[Depends(require_install_admin)])
async def put_fleet_settings(req: FleetSettingsRequest):
    try:
        fleet_settings.save(req.provider, req.api_key_ref, req.models)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _fleet_settings_payload()
