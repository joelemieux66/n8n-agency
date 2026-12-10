"""Code-defined registry of the LangGraph agents AgeniusDesk manages.

The fleet (2026-09-06): error-triage, health-reporter, workflow-auditor,
remediator, incident-pipeline, autonomous-incident-pipeline. All operate on
the n8n fleet.
The content agents that used to live here were removed on 2026-09-06.

The headline frame: AgeniusDesk operates LangGraph agents the way it operates
n8n instances. This registry is the catalog. Each agent is an `AgentDef`:
identity + metadata + a pure graph factory + how it turns a kickoff into graph
state. The catalog UI lists these; `runner.py` dispatches a run to the right
graph by `agent_id`. Adding an agent is adding one `AgentDef` here and nothing
else: the runner, router, storage, and frontend are all agent-agnostic.

Boot discipline (mirrors runner.py): heavy langchain/langgraph imports happen
INSIDE the builder/state functions, never at module scope. The module must
import cleanly at app boot even when the optional `langgraph` extra is absent,
because module auto-discovery imports the package on the way to `router`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Optional

from backend.model_defaults import CLAUDE_DEFAULT, CLAUDE_FAST, OPENAI_DEFAULT

# ── Agent definition ────────────────────────────────────────────────────────


@dataclass(frozen=True)
class AgentDef:
    """One managed LangGraph agent.

    build: (llm, checkpointer) -> compiled graph. Pure factory; imports its
        graph + tools lazily so this module stays boot-safe.
    initial_state: (task, target) -> the dict fed to graph.astream.
    kickoff: (error_id, prompt) -> the human task string the run starts from.
    hitl: True when the graph interrupts for human approval (needs a
        checkpointer + a thread_id + a resume path).
    """

    id: str
    name: str
    tagline: str
    description: str
    badges: tuple[str, ...]
    default_model: str
    build: Callable[..., Any]
    initial_state: Callable[[str, str], dict]
    kickoff: Callable[[Optional[int], str], str]
    model_env: str = ""
    max_tokens: int = 2048
    max_tokens_env: str = ""
    hitl: bool = False
    # Cross-provider reviewer (autonomous-incident-pipeline). When reviewer_provider is
    # set, the runner builds a SECOND model from that vendor and passes it to build() as
    # reviewer_llm. Empty = single-provider agent (the default for the rest of the fleet).
    reviewer_provider: str = ""  # "" | "openai" | "anthropic"
    reviewer_model: str = ""
    reviewer_model_env: str = ""
    # Free-text hint shown in the run composer (what to type / pick).
    run_hint: str = ""
    # True for ops agents that operate on an AgeniusDesk error (the composer shows
    # the error picker and runs default to "most recent error"). False for content
    # agents like Lab Notes that have nothing to do with errors.
    uses_errors: bool = True
    # Workspace (harness) writes. Every tool-loop agent can read the workspace;
    # only agents with this on get workspace_write/append/archive bound, so a
    # read-only agent stays read-only.
    workspace_write: bool = False
    # Execution framework. "langgraph" runs through the graph driver;
    # "pydantic-ai" runs through the runner's PydanticAI adapter.
    framework: str = "langgraph"
    # "builtin" for the code-defined catalog, "workspace" for an agent the
    # operator registered from Code Lab (vault/agents/<id>/).
    source: str = "builtin"

    def card(self) -> dict[str, Any]:
        """The agent-agnostic payload the catalog UI renders."""
        return {
            "id": self.id,
            "name": self.name,
            "tagline": self.tagline,
            "description": self.description,
            "badges": list(self.badges),
            "model": self.default_model,
            "reviewer_provider": self.reviewer_provider,
            "reviewer_model": self.reviewer_model,
            "hitl": self.hitl,
            "run_hint": self.run_hint,
            "uses_errors": self.uses_errors,
            "workspace_write": self.workspace_write,
            "framework": self.framework,
            "source": self.source,
        }


# ── Shared kickoff/state helpers ────────────────────────────────────────────


def _kickoff_triage(error_id: Optional[int], prompt: str) -> str:
    """Human task for the tool-loop agents (error-triage, health-reporter)."""
    if error_id is not None:
        return f"Triage n8n Agency error id {error_id}."
    if prompt.strip():
        return prompt.strip()
    return "Triage the most recent error."


def _messages_state(task: str, target: str) -> dict:
    """MessagesState kickoff with the explicit triage_target channel."""
    from langchain_core.messages import HumanMessage

    return {"messages": [HumanMessage(content=task)], "triage_target": target}


def _kickoff_health(error_id: Optional[int], prompt: str) -> str:
    """The fleet sweep ignores a specific error; it reports on the whole fleet."""
    return prompt.strip() or "Produce a current fleet health report."


def _health_state(task: str, target: str) -> dict:
    """Health state seeds the additive `findings` channel empty."""
    from langchain_core.messages import HumanMessage

    return {"messages": [HumanMessage(content=task)], "triage_target": target, "findings": []}



# ── error-triage (read-only tool loop) ──────────────────────────────────────


def _build_error_triage(llm, checkpointer=None):
    from .agent.graph import build_graph
    from .tools_local import fleet_tools

    return build_graph(llm, fleet_tools(ERROR_TRIAGE.workspace_write), checkpointer=checkpointer)


ERROR_TRIAGE = AgentDef(
    id="error-triage",
    name="Error Triage",
    tagline="Investigates a failed execution and reports the root cause with a suggested fix.",
    description=(
        "Pulls the failing execution and its workflow, checks whether the same failure "
        "recurs across recent runs, and writes a structured triage: severity, root "
        "cause, the node at fault, and the fix to make. Read-only; it never changes a "
        "workflow."
    ),
    badges=("read-only", "tool-loop"),
    # Read-only diagnosis is well within Haiku's range; route it to the cheap
    # model and reserve Sonnet for the write path. Override via ERROR_TRIAGE_MODEL.
    default_model=CLAUDE_FAST,
    model_env="ERROR_TRIAGE_MODEL",
    max_tokens_env="LANGGRAPH_MAX_TOKENS",
    build=_build_error_triage,
    initial_state=_messages_state,
    kickoff=_kickoff_triage,
    run_hint="Pick an error, or describe what to triage. Blank = most recent error.",
)


# ── health-reporter (parallel fan-out) ──────────────────────────────────────


def _build_health_reporter(llm, checkpointer=None):
    from .agent.graph_health import build_health_graph
    from .tools_local import fleet_tools

    return build_health_graph(llm, fleet_tools(HEALTH_REPORTER.workspace_write), checkpointer=checkpointer)


HEALTH_REPORTER = AgentDef(
    id="health-reporter",
    name="Health Reporter",
    tagline="Sweeps every instance for failures, health, and error volume and writes one fleet report.",
    description=(
        "Runs three checks across the fleet at once: recent failures, instance health "
        "metrics, and error-execution volume, then reconciles them into a single report "
        "that names the instances and workflows needing attention first. Read-only and "
        "quick, meant to run on a schedule."
    ),
    badges=("read-only", "parallel", "schedulable"),
    # Lens summaries + synthesis are easy work; route to Haiku. Override via
    # HEALTH_REPORTER_MODEL.
    default_model=CLAUDE_FAST,
    model_env="HEALTH_REPORTER_MODEL",
    max_tokens_env="LANGGRAPH_MAX_TOKENS",
    build=_build_health_reporter,
    initial_state=_health_state,
    kickoff=_kickoff_health,
    run_hint="Run a full fleet sweep. Input is ignored; this reports on the whole fleet.",
)


# ── workflow-auditor (static checks + ranking pass) ───────────────────────────


def _build_workflow_auditor(llm, checkpointer=None):
    from .agent.audit.graph import build_audit_graph
    from .tools_local import AUDIT_OPS

    return build_audit_graph(llm, AUDIT_OPS, checkpointer=checkpointer)


def _kickoff_audit(error_id: Optional[int], prompt: str) -> str:
    if error_id is not None:
        return f"Audit the workflow behind n8n Agency error id {error_id}."
    if prompt.strip():
        return f"Audit workflow {prompt.strip()}."
    return "Audit the workflow behind the most recent error."


def _audit_state(task: str, target: str) -> dict:
    """The target (id, name, error id, or latest) drives resolve; no tool loop."""
    from langchain_core.messages import HumanMessage

    return {"messages": [HumanMessage(content=task)], "triage_target": target,
            "workflow": None, "findings": [], "report": None}


WORKFLOW_AUDITOR = AgentDef(
    id="workflow-auditor",
    name="Workflow Auditor",
    tagline="Checks a workflow for production readiness and ranks what to fix.",
    description=(
        "Runs deterministic checks over the workflow definition: missing error workflow, "
        "no trigger, orphaned or disabled nodes, broken node references, literal secrets "
        "in parameters, HTTP nodes without retry or timeout, empty Code nodes, missing "
        "credentials, pinned data. A model pass then ranks the findings, writes the fix "
        "for each, and scores the workflow. Read-only; the model never sees parameter values."
    ),
    badges=("read-only", "static-analysis", "scored"),
    default_model=CLAUDE_FAST,
    model_env="WORKFLOW_AUDITOR_MODEL",
    max_tokens_env="LANGGRAPH_MAX_TOKENS",
    build=_build_workflow_auditor,
    initial_state=_audit_state,
    kickoff=_kickoff_audit,
    run_hint="Enter a workflow id or name, or pick an error. Blank audits the workflow behind the latest error.",
)


# ── remediator (human-in-the-loop, applies the fix) ─────────────────────────


def _build_remediator(llm, checkpointer=None):
    from .agent.graph_remediate import build_remediate_graph
    from .tools_local import REMEDIATION_OPS, TOOLS

    return build_remediate_graph(llm, TOOLS, REMEDIATION_OPS, checkpointer=checkpointer)


REMEDIATOR = AgentDef(
    id="remediator",
    name="Remediator",
    tagline="Drafts a fix for a failing Code node and applies it to n8n only on your approval.",
    description=(
        "Investigates the failure, drafts corrected code for the failing Code node, and "
        "pauses for your approval. Approve a dry run to see the exact change without "
        "touching n8n, or apply live: the workflow is snapshotted for rollback, the fix "
        "is written, and the workflow is re-run to verify. Dry run is the default."
    ),
    badges=("human-in-the-loop", "writes-to-n8n", "dry-run-first"),
    default_model=CLAUDE_DEFAULT,
    model_env="REMEDIATOR_MODEL",
    max_tokens_env="LANGGRAPH_MAX_TOKENS",
    max_tokens=4096,
    build=_build_remediator,
    initial_state=_messages_state,
    kickoff=_kickoff_triage,
    hitl=True,
    run_hint="Pick an error whose fix is a Code-node edit. Blank = most recent error.",
)


# ── incident-pipeline (triage -> route -> propose -> approve -> remediate) ───


def _build_incident_pipeline(llm, checkpointer=None):
    from .agent.graph_pipeline import build_pipeline_graph
    from .tools_local import REMEDIATION_OPS, TOOLS

    return build_pipeline_graph(llm, TOOLS, REMEDIATION_OPS, checkpointer=checkpointer)


INCIDENT_PIPELINE = AgentDef(
    id="incident-pipeline",
    name="Incident Pipeline",
    tagline="Triage, route, propose, approve, remediate: one run from failure to fix.",
    description=(
        "Handles an incident end to end. It triages and diagnoses the failure, decides "
        "whether it is an auto-fixable Code-node bug or something a person has to "
        "handle, drafts the corrected code, pauses for your approval, then applies the "
        "fix dry-run first. One investigation, every stage."
    ),
    badges=("pipeline", "routing", "human-in-the-loop", "writes-to-n8n"),
    default_model=CLAUDE_DEFAULT,
    model_env="INCIDENT_PIPELINE_MODEL",
    max_tokens_env="LANGGRAPH_MAX_TOKENS",
    max_tokens=4096,
    build=_build_incident_pipeline,
    initial_state=_messages_state,
    kickoff=_kickoff_triage,
    hitl=True,
    run_hint="Pick a failing error to run the full incident pipeline. Blank = most recent.",
)


# ── autonomous-incident-pipeline (cross-provider review gate, no human) ──────


def _build_autonomous_pipeline(llm, checkpointer=None, reviewer_llm=None):
    from .agent.graph_pipeline_auto import build_autonomous_pipeline_graph
    from .tools_local import REMEDIATION_OPS, TOOLS

    return build_autonomous_pipeline_graph(
        llm, reviewer_llm, TOOLS, REMEDIATION_OPS, checkpointer=checkpointer
    )


AUTONOMOUS_INCIDENT_PIPELINE = AgentDef(
    id="autonomous-incident-pipeline",
    name="Autonomous Incident Pipeline",
    tagline="The incident pipeline with a second model as the reviewer instead of a person.",
    description=(
        "Runs the incident pipeline without a human gate. Claude triages, routes, and "
        "drafts the fix; an OpenAI model reviews the proposal with no write access and "
        "approves or rejects it. Approved fixes are applied live, snapshot first; "
        "rejections are revised with the reviewer's feedback for a bounded number of "
        "rounds. Anything not auto-fixable, or a fix the reviewer keeps rejecting, pages "
        "a human on Slack. Use it only where unattended fixes are acceptable."
    ),
    badges=("autonomous", "cross-provider", "review-loop", "writes-to-n8n", "slack-escalate"),
    default_model=CLAUDE_DEFAULT,
    model_env="AUTONOMOUS_PIPELINE_MODEL",
    max_tokens_env="LANGGRAPH_MAX_TOKENS",
    max_tokens=4096,
    reviewer_provider="openai",
    reviewer_model=OPENAI_DEFAULT,
    reviewer_model_env="AUTONOMOUS_PIPELINE_REVIEWER_MODEL",
    build=_build_autonomous_pipeline,
    initial_state=_messages_state,
    kickoff=_kickoff_triage,
    hitl=False,
    run_hint="Pick a failing error to run end to end with no human approval. Blank = most recent.",
)


# ── Registry ────────────────────────────────────────────────────────────────

# Insertion order = catalog display order.
_REGISTRY: dict[str, AgentDef] = {
    a.id: a
    for a in (
        ERROR_TRIAGE, HEALTH_REPORTER, WORKFLOW_AUDITOR, REMEDIATOR,
        INCIDENT_PIPELINE, AUTONOMOUS_INCIDENT_PIPELINE,
    )
}

DEFAULT_AGENT_ID = ERROR_TRIAGE.id


def _workspace_agents() -> list[AgentDef]:
    """Operator-authored agents discovered from the workspace. Lazy import avoids
    a circular dependency (vault_agents imports AgentDef from here) and keeps boot
    light. Never raises: discovery is best-effort."""
    try:
        from . import vault_agents

        return vault_agents.discover()
    except Exception:  # noqa: BLE001 - a discovery failure must not hide the built-ins
        return []


def all_agents() -> list[AgentDef]:
    """Built-in agents first, then workspace agents (skipping any id that collides
    with a built-in). Re-read each call so a newly registered agent shows immediately."""
    builtins = list(_REGISTRY.values())
    ids = {a.id for a in builtins}
    return builtins + [a for a in _workspace_agents() if a.id not in ids]


def get_agent(agent_id: str) -> Optional[AgentDef]:
    if agent_id in _REGISTRY:
        return _REGISTRY[agent_id]
    for a in _workspace_agents():
        if a.id == agent_id:
            return a
    return None


def builtin_ids() -> set[str]:
    """Ids of the built-in (code) agents, which a workspace agent may not shadow."""
    return set(_REGISTRY)


def register(agent: AgentDef) -> None:
    """Add (or replace) an agent. Used by the agent submodules to self-register
    so each agent's graph + def live together."""
    _REGISTRY[agent.id] = agent
