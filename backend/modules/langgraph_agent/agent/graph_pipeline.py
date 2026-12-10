"""The Incident Pipeline graph: the whole incident response chained into one agent.

    START → triage ⇄ tools → assess → [route] → propose → approval[interrupt]
                                          │                    → apply → finalize → END
                                          └─ (not auto-fixable) → escalate → END

This composes the jobs of the three standalone agents into a single graph that runs
on a failure: `triage` investigates and diagnoses (the Ops Triage job), `assess`
classifies it and `route` decides whether it is an auto-remediable Code-node bug or
needs a human, `propose` drafts the corrected code (the Fix Proposer job), `approval`
HALTS for a human (the human-in-the-loop gate, mid-pipeline), and `apply` writes the
fix back to n8n dry-run-first (the Remediator job). It investigates ONCE and flows
through the stages, rather than re-running three separate agents.

Pure factory (no `backend.*` imports): the n8n effects come in as the injected `ops`
map, exactly like the Remediator. Studio-safe in principle, but it needs `ops`, so it
is exposed from the dashboard, not the portable Studio toolset.
"""

from __future__ import annotations

from typing import Sequence

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition
from langgraph.types import interrupt
from pydantic import BaseModel, Field

from .prompts import PIPELINE_ASSESS_PROMPT, REMEDIATE_CODE_PROMPT, SYSTEM_PROMPT
from .structured import structured

_MAX_CODE_PREVIEW = 1600


class PipelineState(MessagesState):
    triage_target: str
    triage_md: str
    is_code_fixable: bool
    workflow_id: str
    node_name: str
    code_field: str
    current_code: str
    new_code: str
    proposal: str
    decision: dict
    result_md: str


class Assessment(BaseModel):
    severity: int = Field(description="1 (trivial) to 5 (critical).")
    category: str = Field(description="config | auth | code-bug | external | infra")
    is_code_fixable: bool = Field(description="True only if a Code-node script bug we can rewrite.")
    workflow_id: str = Field(default="", description="Failing workflow id, or empty.")
    node_name: str = Field(default="", description="Failing node name, or empty.")


def _text(msg) -> str:
    content = getattr(msg, "content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [
            b.get("text", "") if isinstance(b, dict) and b.get("type") == "text" else (b if isinstance(b, str) else "")
            for b in content
        ]
        return "\n".join(p for p in parts if p)
    return str(content)


def _strip_fences(code: str) -> str:
    s = code.strip()
    if s.startswith("```"):
        lines = s.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        s = "\n".join(lines)
    return s.strip()


def _last_diagnosis(messages) -> str:
    for m in reversed(messages):
        if isinstance(m, AIMessage) and not (getattr(m, "tool_calls", None) or []):
            return _text(m).strip()
    return ""


def build_pipeline_graph(llm, tools: Sequence, ops: dict, checkpointer=None):
    """Compile the incident pipeline. `tools` = read-only investigation toolset;
    `ops` = injected n8n effect map (locate/snapshot/apply/rerun)."""
    bound = llm.bind_tools(list(tools))

    async def triage(state: PipelineState) -> dict:
        messages = [SystemMessage(content=SYSTEM_PROMPT), *state["messages"]]
        return {"messages": [await bound.ainvoke(messages)]}

    async def assess(state: PipelineState) -> dict:
        diagnosis = _last_diagnosis(state["messages"])
        assessor = structured(llm, Assessment)
        try:
            a = await assessor.ainvoke([
                SystemMessage(content=PIPELINE_ASSESS_PROMPT),
                HumanMessage(content="Triage diagnosis:\n\n" + (diagnosis or "(none)") + "\n\nClassify and route it."),
            ])
        except Exception:
            # If classification fails, treat as not-auto-fixable (escalate to a human).
            return {
                "triage_md": diagnosis,
                "is_code_fixable": False,
                "messages": [AIMessage(content="Triage complete; could not classify for auto-fix.", name="triage")],
            }
        fixable = "yes" if a.is_code_fixable else "no (escalate)"
        badge = f"Severity {a.severity}/5 · {a.category} · auto-fixable: {fixable}"
        return {
            "triage_md": diagnosis,
            "is_code_fixable": bool(a.is_code_fixable),
            "workflow_id": (a.workflow_id or "").strip(),
            "node_name": (a.node_name or "").strip(),
            "messages": [AIMessage(content=badge, name="triage")],
        }

    def route(state: PipelineState) -> str:
        if state.get("is_code_fixable") and state.get("workflow_id") and state.get("node_name"):
            return "propose"
        return "escalate"

    async def propose(state: PipelineState) -> dict:
        loc = await ops["locate"](state["workflow_id"], state["node_name"])
        if not loc.get("found"):
            return {
                "proposal": f"## Could not locate an editable Code node\n\n> {loc.get('error', 'not found')}",
                "messages": [AIMessage(content="No editable code node found.", name="propose")],
            }
        field, current = loc["field"], loc.get("code", "")
        wf_name = loc.get("workflow_name", state.get("workflow_id", ""))
        fix_ai = await llm.ainvoke([
            SystemMessage(content=REMEDIATE_CODE_PROMPT),
            HumanMessage(content=(
                f"Diagnosis:\n{state.get('triage_md', '')}\n\nNode: {state['node_name']} (field {field})\n\n"
                f"Current code:\n{current}\n\nReturn the corrected code only."
            )),
        ])
        new_code = _strip_fences(_text(fix_ai))
        cur_prev = current[:_MAX_CODE_PREVIEW] + ("\n… (truncated)" if len(current) > _MAX_CODE_PREVIEW else "")
        new_prev = new_code[:_MAX_CODE_PREVIEW] + ("\n… (truncated)" if len(new_code) > _MAX_CODE_PREVIEW else "")
        proposal = (
            f"## Proposed remediation: fix `{state['node_name']}` in {wf_name}\n"
            f"- **Workflow:** `{state['workflow_id']}`\n"
            f"- **Node:** `{state['node_name']}` (code field `{field}`)\n\n"
            f"**Current code:**\n```js\n{cur_prev}\n```\n\n"
            f"**Proposed code:**\n```js\n{new_prev}\n```\n\n"
            f"_Approve **dry-run** to preview, **apply live** to write it, or reject._"
        )
        return {
            "code_field": field, "current_code": current, "new_code": new_code, "proposal": proposal,
            "messages": [AIMessage(content=f"Drafted a fix for `{state['node_name']}`.", name="propose")],
        }

    def approval(state: PipelineState) -> dict:
        decision = interrupt({"proposal": state.get("proposal", ""), "modes": ["dry_run", "live"]})
        return {"decision": decision or {}}

    async def apply(state: PipelineState) -> dict:
        d = state.get("decision") or {}
        action = (d.get("action") or "approve").lower()
        mode = (d.get("mode") or "dry_run").lower()
        wf, node, field = state.get("workflow_id", ""), state.get("node_name", ""), state.get("code_field", "")
        new_code = state.get("new_code", "")

        if action == "reject":
            return {"result_md": "## Decision: Rejected\n\nNo change applied; escalated for manual handling.",
                    "messages": [AIMessage(content="Rejected.", name="apply")]}
        if not new_code or not field:
            return {"result_md": "## No actionable fix\n\nThere was no editable code change to apply.",
                    "messages": [AIMessage(content="Nothing to apply.", name="apply")]}
        if mode != "live":
            return {
                "result_md": (
                    f"## Dry run — no write performed\n\nWould PUT workflow `{wf}` with node `{node}` "
                    f"(field `{field}`) rewritten to the proposed code ({len(new_code)} chars). "
                    f"Re-run with **Apply live** to write it."
                ),
                "messages": [AIMessage(content="Dry run — computed the write, wrote nothing.", name="apply")],
            }
        snap = await ops["snapshot"](wf)
        if snap.get("ok"):
            snap_note = f"snapshot saved to `{snap.get('path')}`"
        else:
            snap_note = f"snapshot FAILED ({snap.get('error')})"
        res = await ops["apply"](wf, node, field, new_code)
        if not res.get("success"):
            return {"result_md": f"## Apply failed\n\n{snap_note}.\n\nn8n rejected the write: {res.get('error')}",
                    "messages": [AIMessage(content="Live write failed.", name="apply")]}
        rerun = await ops["rerun"](wf)
        if rerun.get("success"):
            rerun_note = "re-ran to verify"
        else:
            rerun_note = f"re-run not confirmed ({rerun.get('error', 'manual-trigger workflow may not auto-run')})"
        return {
            "result_md": (
                f"## Applied live ✅\n\n"
                f"Rewrote node `{node}` (field `{field}`) in workflow `{wf}` and saved it to n8n. "
                f"{snap_note.capitalize()}; {rerun_note}.\n\nRollback: PUT the snapshot JSON back if needed."
            ),
            "messages": [AIMessage(content="Applied the fix live.", name="apply")],
        }

    def finalize(state: PipelineState) -> dict:
        triage = state.get("triage_md", "")
        result = state.get("result_md", "")
        proposal = state.get("proposal", "")
        tail = (result + "\n\n---\n\n" + proposal) if result else proposal
        final = (triage + "\n\n---\n\n" + tail) if triage else tail
        return {"messages": [AIMessage(content=final)]}  # unnamed -> final result

    def escalate(state: PipelineState) -> dict:
        triage = state.get("triage_md", "")
        final = (triage + "\n\n---\n\n" if triage else "") + (
            "## Escalated to a human\n\nThis failure is not an auto-remediable Code-node bug "
            "(it looks like a config/auth/external/infra issue), so the pipeline stopped before "
            "proposing a code change. A human should take it from here."
        )
        return {"messages": [AIMessage(content=final)]}  # unnamed -> final result

    g = StateGraph(PipelineState)
    g.add_node("triage", triage)
    g.add_node("tools", ToolNode(list(tools)))
    g.add_node("assess", assess)
    g.add_node("propose", propose)
    g.add_node("approval", approval)
    g.add_node("apply", apply)
    g.add_node("finalize", finalize)
    g.add_node("escalate", escalate)

    g.add_edge(START, "triage")
    g.add_conditional_edges("triage", tools_condition, {"tools": "tools", END: "assess"})
    g.add_edge("tools", "triage")
    g.add_conditional_edges("assess", route, {"propose": "propose", "escalate": "escalate"})
    g.add_edge("propose", "approval")
    g.add_edge("approval", "apply")
    g.add_edge("apply", "finalize")
    g.add_edge("finalize", END)
    g.add_edge("escalate", END)

    return g.compile(checkpointer=checkpointer)
