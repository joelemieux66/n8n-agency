"""Slack user -> approver identity. DEFAULT DENY.

slack_bolt verifies the request signature before any handler runs. Only the Slack user
named in AGENT_CHAT_ADMIN_SLACK_ID may invoke agents or decide a paused run; every other
user resolves to None.
"""

from __future__ import annotations

import os
from typing import Optional


def is_fleet_admin(slack_user_id: str | None) -> bool:
    return bool(slack_user_id and slack_user_id == os.environ.get("AGENT_CHAT_ADMIN_SLACK_ID", ""))


def resolve(slack_user_id: str, email: str = "") -> Optional[dict]:
    """The approver identity for the decision payload, or None for anyone but the admin."""
    if not is_fleet_admin(slack_user_id):
        return None
    return {"approver": email or slack_user_id}
