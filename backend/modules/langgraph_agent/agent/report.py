"""Structured triage report: the shape the Errors view renders.

Field names and ranges match the Pydantic AI `error_triage` TriageReport so one
renderer serves both runtimes. Pure pydantic; no `backend.*` imports.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

Category = Literal["transient", "config", "logic", "external", "credential"]


class ErrorDiagnosis(BaseModel):
    """One failure, diagnosed."""

    workflow_id: str = Field(default="", description="n8n workflow id, or empty if unknown.")
    workflow_name: str = Field(default="", description="Workflow name as shown in n8n.")
    node_name: str = Field(default="unknown", description="The node that failed, or 'unknown'.")
    root_cause: str = Field(description="One sentence: what broke and why. Name the API, field, or condition.")
    fix: str = Field(description="Concrete fix an operator can apply. Reference exact node and parameter names.")
    confidence: float = Field(ge=0.0, le=1.0, description="0.0 = guess, 1.0 = certain from the evidence.")


class TriageReport(BaseModel):
    """Triage output for one failing execution (and any related failures seen)."""

    severity: int = Field(
        ge=1, le=10,
        description="1 = log noise. 5 = user-visible degradation. 8 = critical workflow broken. "
        "10 = production down or data loss possible.",
    )
    category: Category = Field(
        description="transient = retryable network/timeout. config = misconfigured node. "
        "logic = workflow logic bug. external = third-party API broke. credential = expired or invalid auth."
    )
    summary: str = Field(description="Two or three sentences an operator can read. Lead with what broke.")
    diagnoses: list[ErrorDiagnosis] = Field(description="One entry per distinct failure investigated.")
    needs_human: bool = Field(
        description="True when any diagnosis confidence is below 0.6 or severity is 8 or more."
    )
    suggested_actions: list[str] = Field(
        default_factory=list,
        description="Ordered next steps, one sentence each, starting with a verb.",
    )
    recurring: str = Field(
        default="unknown",
        description="one-off | recurring (with a count or window) | unknown",
    )


def render_report_md(report: TriageReport) -> str:
    """Markdown view of a report for the Agents timeline and the run record."""
    head = (report.diagnoses[0].workflow_name if report.diagnoses else "") or "Triage"
    lines = [
        f"## Triage: {head}",
        f"- **Severity:** {report.severity}/10 · {report.category}"
        + (" · needs a human" if report.needs_human else ""),
        f"- **Summary:** {report.summary}",
        f"- **Recurring?:** {report.recurring}",
    ]
    for d in report.diagnoses:
        where = d.workflow_name or d.workflow_id or "workflow"
        if d.node_name and d.node_name != "unknown":
            where += f" / {d.node_name}"
        lines.append(f"- **{where}** (confidence {int(round(d.confidence * 100))}%)")
        lines.append(f"  - Root cause: {d.root_cause}")
        lines.append(f"  - Fix: {d.fix}")
    if report.suggested_actions:
        lines.append("- **Next steps:**")
        lines.extend(f"  {i}. {a}" for i, a in enumerate(report.suggested_actions, 1))
    return "\n".join(lines)
