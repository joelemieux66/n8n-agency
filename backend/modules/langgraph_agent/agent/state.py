"""Graph state.

MessagesState gives us the `messages` channel (the agent loop). Two extra
fields: the target the run was kicked off with, and the structured report the
final node writes (None when structuring failed and only the prose stands).
"""

from __future__ import annotations

from typing import Optional

from langgraph.graph import MessagesState


class TriageState(MessagesState):
    # The error/context the run was kicked off with (free text, an id, or "latest").
    triage_target: str
    # TriageReport.model_dump() from the report node; None if it could not structure.
    report: Optional[dict]
