"""The Workflow Auditor graph: resolve → check → assess.

    START → resolve → (found?) → check → assess → END
                          └─ not found ─────────→ END

`resolve` turns the run target into one raw workflow through injected ops (an
id, a name fragment, an AgeniusDesk error id, or "latest" for the workflow
behind the newest error). `check` runs the deterministic checks and posts a
tally. `assess` hands the model a values-free digest plus the findings and asks
for a ranked AuditReport via structured output; if that fails the deterministic
findings are rendered as the report. The report lands on the `report` channel
(the runner persists it) and its markdown is the run's final message.

Pure factory, no `backend.*` imports. Every intermediate node emits a named
AIMessage whose name equals its node id so the live graph lights the right node.
"""

from __future__ import annotations

import json
from typing import Literal, Optional

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langgraph.graph import END, START, MessagesState, StateGraph
from pydantic import BaseModel, Field

from ..prompts import AUDIT_ASSESS_PROMPT
from ..structured import structured
from .checks import Finding, digest, run_checks, score

Severity = Literal["high", "medium", "low", "info"]


class AuditFinding(BaseModel):
    severity: Severity
    node: str = Field(default="", description="Node name the finding is about, or empty for workflow-level.")
    title: str = Field(description="Short label for the finding.")
    detail: str = Field(description="One or two sentences: what is wrong and why it matters here.")
    fix: str = Field(description="The concrete change to make, naming the node and setting.")


class AuditReport(BaseModel):
    score: int = Field(ge=0, le=100, description="Overall readiness score, 100 = nothing to fix.")
    summary: str = Field(description="Two or three sentences on the workflow's state, leading with the biggest risk.")
    findings: list[AuditFinding] = Field(description="Ranked, most important first.")
    suggestions: list[str] = Field(default_factory=list, description="Design-level improvements beyond the checks.")


class AuditState(MessagesState):
    triage_target: str
    workflow: Optional[dict]
    findings: list
    report: Optional[dict]


def render_audit_md(report: AuditReport, workflow_name: str) -> str:
    lines = [
        f"## Workflow audit: {workflow_name or 'workflow'}",
        f"- **Score:** {report.score}/100",
        f"- **Summary:** {report.summary}",
    ]
    if report.findings:
        lines.append("- **Findings:**")
        for f in report.findings:
            where = f" ({f.node})" if f.node else ""
            lines.append(f"  - **{f.severity.upper()}** {f.title}{where}: {f.detail}")
            lines.append(f"    - Fix: {f.fix}")
    else:
        lines.append("- **Findings:** none")
    if report.suggestions:
        lines.append("- **Suggestions:**")
        lines.extend(f"  {i}. {s}" for i, s in enumerate(report.suggestions, 1))
    return "\n".join(lines)


def report_from_findings(findings: list[Finding]) -> AuditReport:
    """Deterministic report when the model pass is unavailable."""
    counts = {s: sum(1 for f in findings if f.severity == s) for s in ("high", "medium", "low", "info")}
    summary = (
        f"{counts['high']} high, {counts['medium']} medium, {counts['low']} low, {counts['info']} info "
        "findings from the static checks. Ranked by severity; no model assessment."
    )
    return AuditReport(
        score=score(findings),
        summary=summary,
        findings=[AuditFinding(severity=f.severity, node=f.node, title=f.check.replace("_", " "),
                               detail=f.message, fix=f.fix) for f in findings],
    )


def build_audit_graph(llm, ops: dict, checkpointer=None):
    """Compile the auditor. `ops["resolve"](target) -> raw workflow dict or None`."""

    async def resolve(state: AuditState) -> dict:
        target = (state.get("triage_target") or "latest").strip() or "latest"
        try:
            wf = await ops["resolve"](target)
        except Exception as e:  # noqa: BLE001 - a lookup failure is a finding, not a crash
            wf = None
            note = f"Lookup failed for '{target}': {e}"
        else:
            note = "" if wf else f"No workflow matched '{target}'."
        if not wf:
            return {"workflow": None, "messages": [
                AIMessage(content=note, name="resolve"),
                AIMessage(content=f"## Workflow audit\n{note} Give a workflow id, a name, or an error id."),
            ]}
        d = digest(wf)
        state_word = "active" if d["active"] else "inactive"
        text = f"Auditing {d['name'] or d['id']} ({d['id']}): {d['node_count']} nodes, {state_word}."
        return {"workflow": wf, "messages": [AIMessage(content=text, name="resolve")]}

    def check(state: AuditState) -> dict:
        findings = run_checks(state["workflow"] or {})
        tally = {s: sum(1 for f in findings if f.severity == s) for s in ("high", "medium", "low", "info")}
        text = (
            f"{len(findings)} findings: {tally['high']} high, {tally['medium']} medium, "
            f"{tally['low']} low, {tally['info']} info. Static score {score(findings)}/100."
        )
        return {"findings": [f.as_dict() for f in findings], "messages": [AIMessage(content=text, name="check")]}

    async def assess(state: AuditState) -> dict:
        wf = state["workflow"] or {}
        findings = [Finding(**f) for f in state.get("findings") or []]
        d = digest(wf)
        human = HumanMessage(content=(
            "Workflow digest:\n" + json.dumps(d, ensure_ascii=False)
            + "\n\nStatic findings (already verified against the workflow JSON):\n"
            + json.dumps([f.as_dict() for f in findings], ensure_ascii=False)
            + f"\n\nStatic score: {score(findings)}/100. Write the audit report."
        ))
        try:
            structured_llm = structured(llm, AuditReport)
            rep = await structured_llm.ainvoke([SystemMessage(content=AUDIT_ASSESS_PROMPT), human])
            if not isinstance(rep, AuditReport):
                rep = AuditReport.model_validate(rep)
            step = "Ranked the findings and wrote the fixes."
        except Exception:  # noqa: BLE001 - the static findings are still a valid report
            rep = report_from_findings(findings)
            step = "Model assessment unavailable; reporting the static findings as ranked."
        return {"report": rep.model_dump(), "messages": [
            AIMessage(content=step, name="assess"),
            AIMessage(content=render_audit_md(rep, d.get("name") or d.get("id") or "")),
        ]}

    def after_resolve(state: AuditState) -> str:
        return "check" if state.get("workflow") else END

    g = StateGraph(AuditState)
    g.add_node("resolve", resolve)
    g.add_node("check", check)
    g.add_node("assess", assess)
    g.add_edge(START, "resolve")
    g.add_conditional_edges("resolve", after_resolve, {"check": "check", END: END})
    g.add_edge("check", "assess")
    g.add_edge("assess", END)
    return g.compile(checkpointer=checkpointer)
