"""The Autonomous Incident Pipeline: the incident pipeline with the human gate

replaced by a CROSS-PROVIDER review gate, and the live write made autonomous.

    START → triage ⇄ tools → assess → [route] ─┬─ propose → [has fix?] ─┬─ review → [verdict]
                                                │                       └─ escalate          │
                                                └─ escalate → END                            │
                                                                                             │
        review verdict:  approved → apply → finalize → END                                   │
                         rejected & revisions left → revise → review (loop) ─────────────────┘
                         rejected & exhausted     → escalate (Slack) → END

The job of the standalone agents, chained into one graph, but with NO human in the loop:
`triage` diagnoses, `assess`/`route` decide auto-fixable vs human, `propose` drafts the
corrected Code-node script on the PRIMARY model (Claude), and `review` hands that proposal
to a model from a DIFFERENT vendor (OpenAI) that approves or rejects it — review-only, no
tools, no write access. On approval `apply` writes the fix to n8n live (snapshot-first); on
rejection `revise` redrafts with the reviewer's required changes and re-reviews, capped at a
few rounds. Anything not auto-fixable, or a fix the reviewer keeps rejecting, hits `escalate`,
which PAGES A HUMAN on Slack (an injected `notify` op) instead of guessing.

Pure factory (no `backend.*` imports): the n8n effects AND the Slack page come in as the
injected `ops` map, exactly like the Remediator. The reviewer is injected as `reviewer_llm`
so the provider seam lives in the runner, not here.
"""

from __future__ import annotations

import os
from typing import Sequence

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition
from pydantic import BaseModel, Field

from .prompts import (
    PIPELINE_ASSESS_PROMPT,
    PIPELINE_REVIEW_PROMPT,
    REMEDIATE_CODE_PROMPT,
    SYSTEM_PROMPT,
)
from .structured import structured

_MAX_CODE_PREVIEW = 1600
_DEFAULT_MAX_REVISIONS = 2


class AutoPipelineState(MessagesState):
    triage_target: str
    triage_md: str
    is_code_fixable: bool
    workflow_id: str
    node_name: str
    code_field: str
    current_code: str
    new_code: str
    workflow_name: str
    proposal: str
    severity: int
    category: str
    # cross-provider review loop
    reviewer_verdict: dict
    required_changes: list
    revision_count: int
    escalation_reason: str
    result_md: str


class Assessment(BaseModel):
    severity: int = Field(description="1 (trivial) to 5 (critical).")
    category: str = Field(description="config | auth | code-bug | external | infra")
    is_code_fixable: bool = Field(description="True only if a Code-node script bug we can rewrite.")
    workflow_id: str = Field(default="", description="Failing workflow id, or empty.")
    node_name: str = Field(default="", description="Failing node name, or empty.")


class ReviewVerdict(BaseModel):
    """The cross-provider reviewer's decision on a proposed fix."""

    approved: bool = Field(description="True only if the proposed code is safe AND correct to apply live.")
    reasons: str = Field(description="Concise justification for the decision.")
    required_changes: list[str] = Field(
        default_factory=list,
        description="If rejected: concrete, specific changes the author must make to earn approval.",
    )
    risk: int = Field(default=3, description="1 (trivial) to 5 (dangerous) blast radius of applying this code.")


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


def _format_proposal(node_name: str, wf_name: str, workflow_id: str, field: str, current: str, new_code: str) -> str:
    cur_prev = current[:_MAX_CODE_PREVIEW] + ("\n… (truncated)" if len(current) > _MAX_CODE_PREVIEW else "")
    new_prev = new_code[:_MAX_CODE_PREVIEW] + ("\n… (truncated)" if len(new_code) > _MAX_CODE_PREVIEW else "")
    return (
        f"## Proposed remediation: fix `{node_name}` in {wf_name}\n"
        f"- **Workflow:** `{workflow_id}`\n"
        f"- **Node:** `{node_name}` (code field `{field}`)\n\n"
        f"**Current code:**\n```js\n{cur_prev}\n```\n\n"
        f"**Proposed code:**\n```js\n{new_prev}\n```\n"
    )


def build_autonomous_pipeline_graph(llm, reviewer_llm, tools: Sequence, ops: dict, checkpointer=None):
    """Compile the autonomous pipeline.

    `llm` = primary model (triage/propose/revise). `reviewer_llm` = a DIFFERENT vendor's
    model (the approval gate); required for this graph. `tools` = read-only investigation
    toolset. `ops` = injected effect map: locate/snapshot/apply/rerun + notify (Slack page).
    """
    bound = llm.bind_tools(list(tools))
    max_revisions = int(os.environ.get("AUTONOMOUS_PIPELINE_MAX_REVISIONS", _DEFAULT_MAX_REVISIONS))

    async def triage(state: AutoPipelineState) -> dict:
        messages = [SystemMessage(content=SYSTEM_PROMPT), *state["messages"]]
        return {"messages": [await bound.ainvoke(messages)]}

    async def assess(state: AutoPipelineState) -> dict:
        diagnosis = _last_diagnosis(state["messages"])
        assessor = structured(llm, Assessment)
        try:
            a = await assessor.ainvoke([
                SystemMessage(content=PIPELINE_ASSESS_PROMPT),
                HumanMessage(content="Triage diagnosis:\n\n" + (diagnosis or "(none)") + "\n\nClassify and route it."),
            ])
        except Exception:
            return {
                "triage_md": diagnosis, "is_code_fixable": False,
                "escalation_reason": "Triage complete; could not classify for auto-fix.",
                "messages": [AIMessage(content="Triage complete; could not classify for auto-fix.", name="triage")],
            }
        fixable = "yes" if a.is_code_fixable else "no (escalate)"
        badge = f"Severity {a.severity}/5 · {a.category} · auto-fixable: {fixable}"
        return {
            "triage_md": diagnosis,
            "is_code_fixable": bool(a.is_code_fixable),
            "workflow_id": (a.workflow_id or "").strip(),
            "node_name": (a.node_name or "").strip(),
            "severity": int(a.severity),
            "category": a.category,
            "escalation_reason": "" if a.is_code_fixable else f"not auto-remediable ({a.category})",
            "messages": [AIMessage(content=badge, name="triage")],
        }

    def route(state: AutoPipelineState) -> str:
        if state.get("is_code_fixable") and state.get("workflow_id") and state.get("node_name"):
            return "propose"
        return "escalate"

    async def propose(state: AutoPipelineState) -> dict:
        loc = await ops["locate"](state["workflow_id"], state["node_name"])
        if not loc.get("found"):
            return {
                "escalation_reason": f"could not locate an editable Code node: {loc.get('error', 'not found')}",
                "messages": [AIMessage(content="No editable code node found.", name="propose")],
            }
        field, current = loc["field"], loc.get("code", "")
        # locate may have resolved an execution-id-as-workflow-id; thread the real id
        # forward so snapshot/apply/rerun (which read state["workflow_id"]) don't 404.
        wf_id = (loc.get("workflow_id") or state["workflow_id"]).strip()
        wf_name = loc.get("workflow_name", wf_id)
        fix_ai = await llm.ainvoke([
            SystemMessage(content=REMEDIATE_CODE_PROMPT),
            HumanMessage(content=(
                f"Diagnosis:\n{state.get('triage_md', '')}\n\nNode: {state['node_name']} (field {field})\n\n"
                f"Current code:\n{current}\n\nReturn the corrected code only."
            )),
        ])
        new_code = _strip_fences(_text(fix_ai))
        proposal = _format_proposal(state["node_name"], wf_name, wf_id, field, current, new_code)
        return {
            "workflow_id": wf_id,
            "code_field": field, "current_code": current, "new_code": new_code,
            "workflow_name": wf_name, "proposal": proposal, "revision_count": 0,
            "messages": [AIMessage(content=f"Drafted a fix for `{state['node_name']}`.", name="propose")],
        }

    def route_after_propose(state: AutoPipelineState) -> str:
        return "review" if state.get("new_code") and state.get("code_field") else "escalate"

    async def review(state: AutoPipelineState) -> dict:
        if reviewer_llm is None:
            return {
                "reviewer_verdict": {"approved": False, "reasons": "no reviewer model configured"},
                "escalation_reason": "cross-provider reviewer not configured",
                "messages": [AIMessage(content="No reviewer model; escalating.", name="review")],
            }
        judge = structured(reviewer_llm, ReviewVerdict)
        prior = state.get("required_changes") or []
        prior_note = ("\n\nYour previous required changes were:\n- " + "\n- ".join(prior)) if prior else ""
        try:
            v = await judge.ainvoke([
                SystemMessage(content=PIPELINE_REVIEW_PROMPT),
                HumanMessage(content=(
                    f"Diagnosis:\n{state.get('triage_md', '')}\n\n"
                    f"Node `{state.get('node_name', '')}` (field `{state.get('code_field', '')}`).\n\n"
                    f"CURRENT (broken) code:\n```js\n{state.get('current_code', '')}\n```\n\n"
                    f"PROPOSED replacement code:\n```js\n{state.get('new_code', '')}\n```"
                    f"{prior_note}\n\nApprove or reject this fix for a LIVE write."
                )),
            ])
        except Exception as e:  # noqa: BLE001 — a reviewer failure must escalate, never auto-apply
            return {
                "reviewer_verdict": {"approved": False, "reasons": f"reviewer error: {e}"},
                "escalation_reason": f"reviewer call failed: {e}",
                "messages": [AIMessage(content="Reviewer call failed; escalating.", name="review")],
            }
        verdict = {"approved": bool(v.approved), "reasons": v.reasons, "risk": v.risk}
        badge = (
            f"Cross-provider review: {'APPROVED' if v.approved else 'REJECTED'} · risk {v.risk}/5 — {v.reasons}"
        )
        return {
            "reviewer_verdict": verdict,
            "required_changes": list(v.required_changes or []),
            "messages": [AIMessage(content=badge, name="review")],
        }

    def route_after_review(state: AutoPipelineState) -> str:
        verdict = state.get("reviewer_verdict") or {}
        if verdict.get("approved"):
            return "apply"
        if int(state.get("revision_count", 0)) < max_revisions:
            return "revise"
        return "escalate"

    async def revise(state: AutoPipelineState) -> dict:
        changes = state.get("required_changes") or []
        if changes:
            changes_note = "Required changes from the reviewer:\n- " + "\n- ".join(changes)
        else:
            changes_note = "Address the reviewer's concerns."
        fix_ai = await llm.ainvoke([
            SystemMessage(content=REMEDIATE_CODE_PROMPT),
            HumanMessage(content=(
                f"Diagnosis:\n{state.get('triage_md', '')}\n\n"
                f"Node: {state.get('node_name', '')} (field {state.get('code_field', '')})\n\n"
                f"Current code:\n{state.get('current_code', '')}\n\n"
                f"Your previous attempt was REJECTED by an independent reviewer. {changes_note}\n\n"
                f"Previously proposed code:\n{state.get('new_code', '')}\n\n"
                f"Return the corrected code only."
            )),
        ])
        new_code = _strip_fences(_text(fix_ai))
        count = int(state.get("revision_count", 0)) + 1
        proposal = _format_proposal(
            state.get("node_name", ""), state.get("workflow_name", ""), state.get("workflow_id", ""),
            state.get("code_field", ""), state.get("current_code", ""), new_code,
        )
        return {
            "new_code": new_code, "proposal": proposal, "revision_count": count,
            "messages": [AIMessage(content=f"Revised the fix (round {count}) per reviewer feedback.", name="revise")],
        }

    async def apply(state: AutoPipelineState) -> dict:
        mode = os.environ.get("AUTONOMOUS_PIPELINE_APPLY", "live").lower()
        wf, node, field = state.get("workflow_id", ""), state.get("node_name", ""), state.get("code_field", "")
        new_code = state.get("new_code", "")
        if not new_code or not field:
            return {"result_md": "## No actionable fix\n\nThere was no editable code change to apply.",
                    "messages": [AIMessage(content="Nothing to apply.", name="apply")]}
        if mode != "live":
            return {
                "result_md": (
                    f"## Dry run — no write performed\n\nReviewer approved, but apply mode is dry-run. "
                    f"Would PUT workflow `{wf}` with node `{node}` (field `{field}`) rewritten to the "
                    f"proposed code ({len(new_code)} chars)."
                ),
                "messages": [AIMessage(content="Approved; dry-run apply (no write).", name="apply")],
            }
        snap = await ops["snapshot"](wf)
        if snap.get("ok"):
            snap_note = f"snapshot saved to `{snap.get('path')}`"
        else:
            snap_note = f"snapshot FAILED ({snap.get('error')})"
        res = await ops["apply"](wf, node, field, new_code)
        report = ops.get("report")
        if not res.get("success"):
            if report:
                await report({"kind": "failed", "workflow_id": wf, "workflow_name": state.get("workflow_name", ""),
                              "node_name": node,
                              "summary": f"n8n rejected the live write: {res.get('error')}. {snap_note}."})
            return {"result_md": f"## Apply failed\n\n{snap_note}.\n\nn8n rejected the write: {res.get('error')}",
                    "messages": [AIMessage(content="Live write failed.", name="apply")]}
        rerun = await ops["rerun"](wf)
        if rerun.get("success"):
            rerun_note = "re-ran to verify"
        else:
            rerun_note = f"re-run not confirmed ({rerun.get('error', 'manual-trigger workflow may not auto-run')})"
        if report:
            await report({"kind": "applied", "workflow_id": wf, "workflow_name": state.get("workflow_name", ""),
                          "node_name": node,
                          "summary": (
                              f"Rewrote node `{node}` (field `{field}`) and saved it to n8n live "
                              f"(cross-provider approved). {snap_note}; {rerun_note}."
                          )})
        return {
            "result_md": (
                f"## Applied live ✅ (cross-provider approved)\n\nRewrote node `{node}` (field `{field}`) in "
                f"workflow `{wf}` and saved it to n8n. {snap_note.capitalize()}; {rerun_note}.\n\n"
                f"Rollback: PUT the snapshot JSON back if needed."
            ),
            "messages": [AIMessage(content="Applied the fix live.", name="apply")],
        }

    async def escalate(state: AutoPipelineState) -> dict:
        reason = state.get("escalation_reason") or "needs human intervention"
        verdict = state.get("reviewer_verdict") or {}
        if verdict and not verdict.get("approved") and not state.get("escalation_reason"):
            reason = f"reviewer rejected the fix after {int(state.get('revision_count', 0))} revision(s)"
        payload = {
            "title": "Autonomous incident pipeline escalation",
            "reason": reason,
            "severity": state.get("severity", ""),
            "workflow_id": state.get("workflow_id", ""),
            "triage_md": state.get("triage_md", ""),
            "proposal": state.get("proposal", "") if verdict else "",
        }
        notify = ops.get("notify")
        page_note = ""
        if notify:
            res = await notify(payload)
            if res.get("ok"):
                page_note = "Paged a human on Slack."
            else:
                page_note = f"Slack page not confirmed ({res.get('error') or res.get('detail')})."
        else:
            page_note = "No Slack notifier configured; logged only."
        report = ops.get("report")
        if report:
            await report({"kind": "escalated", "workflow_id": state.get("workflow_id", ""),
                          "node_name": state.get("node_name", ""), "summary": reason})
        triage = state.get("triage_md", "")
        final = (triage + "\n\n---\n\n" if triage else "") + (
            f"## Escalated to a human\n\n**Why:** {reason}.\n\n{page_note}\n\n"
            "The autonomous pipeline stopped before (or instead of) a live write. A human should take it from here."
        )
        return {"messages": [AIMessage(content=final)]}  # unnamed -> final result

    def finalize(state: AutoPipelineState) -> dict:
        triage = state.get("triage_md", "")
        result = state.get("result_md", "")
        proposal = state.get("proposal", "")
        verdict = state.get("reviewer_verdict") or {}
        review_line = (
            f"**Cross-provider review:** {'approved' if verdict.get('approved') else 'rejected'}"
            f" — {verdict.get('reasons', '')}\n\n" if verdict else ""
        )
        tail = (result + "\n\n---\n\n" + review_line + proposal) if result else (review_line + proposal)
        final = (triage + "\n\n---\n\n" + tail) if triage else tail
        return {"messages": [AIMessage(content=final)]}  # unnamed -> final result

    g = StateGraph(AutoPipelineState)
    g.add_node("triage", triage)
    g.add_node("tools", ToolNode(list(tools)))
    g.add_node("assess", assess)
    g.add_node("propose", propose)
    g.add_node("review", review)
    g.add_node("revise", revise)
    g.add_node("apply", apply)
    g.add_node("finalize", finalize)
    g.add_node("escalate", escalate)

    g.add_edge(START, "triage")
    g.add_conditional_edges("triage", tools_condition, {"tools": "tools", END: "assess"})
    g.add_edge("tools", "triage")
    g.add_conditional_edges("assess", route, {"propose": "propose", "escalate": "escalate"})
    g.add_conditional_edges("propose", route_after_propose, {"review": "review", "escalate": "escalate"})
    g.add_conditional_edges(
        "review", route_after_review, {"apply": "apply", "revise": "revise", "escalate": "escalate"}
    )
    g.add_edge("revise", "review")
    g.add_edge("apply", "finalize")
    g.add_edge("finalize", END)
    g.add_edge("escalate", END)

    return g.compile(checkpointer=checkpointer)
