"""The error-triage graph: investigate with tools, then write a structured report.

    START → agent → (tools_condition) → tools → agent → ... → report → END

`agent` is the model bound to the read-only triage tools; `tools` executes the
calls it emits; the conditional edge loops until the model stops calling tools
and writes its prose diagnosis. `report` then turns that diagnosis into a
TriageReport via structured output, storing it on the `report` channel and
emitting its markdown rendering as the run's final message. If structured
output fails the prose stands alone and `report` stays None.

Pure factory: no LLM construction, no env reads, no compiled graph at import
time. Callers bind their own llm + toolset:

  - the dashboard runner binds the in-process async tools (tools_local.py),
  - studio.py binds the HTTP self-call tools for `langgraph dev` / the CLI.
"""

from __future__ import annotations

from typing import Sequence

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition

from .prompts import REPORT_PROMPT, SYSTEM_PROMPT
from .report import TriageReport, render_report_md
from .state import TriageState
from .structured import structured


def _last_ai_text(messages) -> str:
    for m in reversed(messages):
        if isinstance(m, AIMessage) and not (getattr(m, "tool_calls", None) or []):
            content = m.content
            if isinstance(content, list):
                content = "\n".join(
                    b.get("text", "") if isinstance(b, dict) else str(b) for b in content
                )
            return str(content).strip()
    return ""


def build_graph(llm, tools: Sequence, checkpointer=None):
    """Compile the triage graph around a model and a toolset.

    `llm` is any LangChain chat model; it gets `.bind_tools(tools)` here so the
    agent node and the ToolNode always see the same set. Nodes are async so
    async in-process tools and the event-loop-driven `astream` both work.
    """
    bound = llm.bind_tools(list(tools))

    async def _agent(state: TriageState) -> dict:
        """One model turn: reason over the conversation + tool results, decide next move."""
        messages = [SystemMessage(content=SYSTEM_PROMPT), *state["messages"]]
        return {"messages": [await bound.ainvoke(messages)]}

    async def _report(state: TriageState) -> dict:
        """Structure the prose diagnosis. Falls back to prose-only on any failure."""
        diagnosis = _last_ai_text(state["messages"])
        try:
            structured_llm = structured(llm, TriageReport)
            rep = await structured_llm.ainvoke([
                SystemMessage(content=REPORT_PROMPT),
                HumanMessage(content="Triage diagnosis:\n\n" + (diagnosis or "(none)")),
            ])
            if not isinstance(rep, TriageReport):
                rep = TriageReport.model_validate(rep)
        except Exception:  # noqa: BLE001 - the prose triage is still a valid result
            return {"report": None}
        return {"report": rep.model_dump(), "messages": [AIMessage(content=render_report_md(rep))]}

    def _after_agent(state: TriageState) -> str:
        return "tools" if tools_condition(state) == "tools" else "report"

    g = StateGraph(TriageState)
    g.add_node("agent", _agent)
    g.add_node("tools", ToolNode(list(tools)))
    g.add_node("report", _report)
    g.add_edge(START, "agent")
    g.add_conditional_edges("agent", _after_agent, {"tools": "tools", "report": "report"})
    g.add_edge("tools", "agent")
    g.add_edge("report", END)
    return g.compile(checkpointer=checkpointer)
