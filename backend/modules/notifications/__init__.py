"""Unified notification router: event-class → Slack + Discord sinks."""

from backend.modules.notifications.dispatch import send
from backend.modules.notifications.router import router

__all__ = ["router", "send"]
