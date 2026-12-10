"""The Remediator graph: a human-in-the-loop agent that actually applies a fix.

    START → investigate ⇄ tools → plan_fix → approval[interrupt] → apply → finalize → END

`investigate` (ReAct, read-only) pinpoints the failing workflow + Code node. `plan_fix`
extracts the target via structured output, fetches the node's current code, and asks the
model for corrected code — then builds a diff for review. `approval` HALTS on an
interrupt; the human approves DRY-RUN (default, writes nothing), approves LIVE, or
rejects. `apply` performs the chosen action: dry-run just reports the would-be write;
live snapshots the workflow to disk, PUTs the fix, and best-effort re-runs to verify.

Safety is layered: read-only investigation, an explicit human gate, dry-run by default,
and a disk snapshot before any live write (one-call rollback). The graph stays pure (NO
`backend.*` imports) — all n8n effects are injected as the `ops` callable map, so this
module is still importable from `langgraph dev` / Studio.
"""

from __future__ import annotations

from typing import Sequence

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition
from langgraph.types import interrupt
from pydantic import BaseModel, Field

from .prompts import REMEDIATE_CODE_PROMPT, REMEDIATE_INVESTIGATE_PROMPT
from .structured import structured

_MAX_CODE_PREVIEW = 1600


class RemediateState(MessagesState):
    triage_target: str
    workflow_id: str
    node_name: str
    code_field: str
    current_code: str
    new_code: str
    proposal: str
    decision: dict
    result_md: str


class FixTarget(BaseModel):
    """The workflow + node the remediation should touch."""

    workflow_id: str = Field(description="The n8n workflow id of the failing workflow.")
    node_name: str = Field(description="The exact name of the failing Code node.")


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


def build_remediate_graph(llm, tools: Sequence, ops: dict, checkpointer=None):
    """Compile the Remediator graph.

    `tools` is the read-only investigation toolset; `ops` is the injected effect map
    with async callables: locate(wf,node)->dict, snapshot(wf)->dict, apply(wf,node,
    field,code)->dict, rerun(wf)->dict.
    """
    bound = llm.bind_tools(list(tools))

    async def investigate(state: RemediateState) -> dict:
        messages = [SystemMessage(content=REMEDIATE_INVESTIGATE_PROMPT), *state["messages"]]
        return {"messages": [await bound.ainvoke(messages)]}

    async def plan_fix(state: RemediateState) -> dict:
        diagnosis = _last_diagnosis(state["messages"])
        # 1. Structured extraction of the target (clean 2-turn prompt, ends on user).
        target_llm = structured(llm, FixTarget)
        try:
            target = await target_llm.ainvoke([
                SystemMessage(content="Extract the failing workflow id and the exact failing Code node name."),
                HumanMessage(content="From this diagnosis:\n\n" + (diagnosis or "(none)")),
            ])
            workflow_id, node_name = target.workflow_id.strip(), target.node_name.strip()
        except Exception as e:  # noqa: BLE001
            return {
                "proposal": f"## Remediation blocked\n\nCould not determine the target workflow/node: {e}",
                "messages": [AIMessage(content="Could not identify a fix target.", name="plan")],
            }

        # 2. Locate the code node and pull its current script.
        loc = await ops["locate"](workflow_id, node_name)
        if not loc.get("found"):
            return {
                "workflow_id": workflow_id, "node_name": node_name,
                "proposal": (
                    f"## Remediation blocked\n\nCould not locate an editable Code node "
                    f"`{node_name}` in workflow `{workflow_id}`.\n\n> {loc.get('error', 'not found')}"
                ),
                "messages": [AIMessage(content=f"Target {node_name} not editable.", name="plan")],
            }
        field, current_code = loc["field"], loc.get("code", "")
        wf_name = loc.get("workflow_name", workflow_id)

        # 3. Ask the model for corrected code (clean prompt, code only).
        fix_ai = await llm.ainvoke([
            SystemMessage(content=REMEDIATE_CODE_PROMPT),
            HumanMessage(content=(
                f"Diagnosis:\n{diagnosis}\n\nNode: {node_name} (field {field})\n\n"
                f"Current code:\n{current_code}\n\nReturn the corrected code only."
            )),
        ])
        new_code = _strip_fences(_text(fix_ai))

        truncated = "\n… (truncated)" if len(current_code) > _MAX_CODE_PREVIEW else ""
        cur_prev = current_code[:_MAX_CODE_PREVIEW] + truncated
        new_prev = new_code[:_MAX_CODE_PREVIEW] + ("\n… (truncated)" if len(new_code) > _MAX_CODE_PREVIEW else "")
        proposal = (
            f"## Proposed remediation: fix `{node_name}` in {wf_name}\n"
            f"- **Workflow:** `{workflow_id}`\n"
            f"- **Node:** `{node_name}` (code field `{field}`)\n"
            f"- **Action:** rewrite the node script with the corrected code below.\n\n"
            f"**Current code:**\n```js\n{cur_prev}\n```\n\n"
            f"**Proposed code:**\n```js\n{new_prev}\n```\n\n"
            f"_Approve **dry-run** to preview the write, **apply live** to write it to n8n "
            f"(a snapshot is saved first for rollback), or reject._"
        )
        return {
            "workflow_id": workflow_id, "node_name": node_name, "code_field": field,
            "current_code": current_code, "new_code": new_code, "proposal": proposal,
            "messages": [AIMessage(content=f"Drafted a fix for `{node_name}`.", name="plan")],
        }

    def approval(state: RemediateState) -> dict:
        decision = interrupt({"proposal": state.get("proposal", ""), "modes": ["dry_run", "live"]})
        return {"decision": decision or {}}

    async def apply(state: RemediateState) -> dict:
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
                    f"## Dry run — no write performed\n\n"
                    f"Would PUT workflow `{wf}` with node `{node}` (field `{field}`) rewritten "
                    f"to the proposed code ({len(new_code)} chars). Re-run with **Apply live** to write it."
                ),
                "messages": [AIMessage(content="Dry run — computed the write, wrote nothing.", name="apply")],
            }

        # Live: snapshot first (rollback insurance), then write, then best-effort verify.
        snap = await ops["snapshot"](wf)
        if snap.get("ok"):
            snap_note = f"snapshot saved to `{snap.get('path')}`"
        else:
            snap_note = f"snapshot FAILED ({snap.get('error')})"
        res = await ops["apply"](wf, node, field, new_code)
        if not res.get("success"):
            return {
                "result_md": f"## Apply failed\n\n{snap_note}.\n\nn8n rejected the write: {res.get('error')}",
                "messages": [AIMessage(content="Live write failed.", name="apply")],
            }
        rerun = await ops["rerun"](wf)
        rerun_note = (
            "re-ran the workflow to verify" if rerun.get("success")
            else f"re-run not confirmed ({rerun.get('error', 'manual-trigger workflow may not auto-run')})"
        )
        return {
            "result_md": (
                f"## Applied live ✅\n\n"
                f"Rewrote node `{node}` (field `{field}`) in workflow `{wf}` and saved it to n8n. "
                f"{snap_note.capitalize()}; {rerun_note}.\n\n"
                f"Rollback: PUT the snapshot JSON back via the n8n API if needed."
            ),
            "messages": [AIMessage(content="Applied the fix live.", name="apply")],
        }

    def finalize(state: RemediateState) -> dict:
        result = state.get("result_md", "")
        proposal = state.get("proposal", "")
        final = result + "\n\n---\n\n" + proposal if result else proposal
        return {"messages": [AIMessage(content=final)]}  # unnamed -> final result

    g = StateGraph(RemediateState)
    g.add_node("investigate", investigate)
    g.add_node("tools", ToolNode(list(tools)))
    g.add_node("plan_fix", plan_fix)
    g.add_node("approval", approval)
    g.add_node("apply", apply)
    g.add_node("finalize", finalize)

    g.add_edge(START, "investigate")
    g.add_conditional_edges("investigate", tools_condition, {"tools": "tools", END: "plan_fix"})
    g.add_edge("tools", "investigate")
    g.add_edge("plan_fix", "approval")
    g.add_edge("approval", "apply")
    g.add_edge("apply", "finalize")
    g.add_edge("finalize", END)

    return g.compile(checkpointer=checkpointer)
