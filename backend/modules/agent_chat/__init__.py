"""agent_chat — Slack-first invocation surface for the AgeniusDesk fleet.

Socket Mode (the app dials out to Slack; no public endpoint, no Cloudflare tunnel /
Access change needed — right for a localhost-bound self-host). Invoke any fleet agent
in natural language, stream progress into a threaded message, and approve/reject a
human-in-the-loop write inline with buttons. The approver identity is bound from the
verified Slack user server-side.

Boot-safe: start_slack() is a no-op unless SLACK_BOT_TOKEN + SLACK_APP_TOKEN are set,
and slack_bolt is imported lazily inside it, so the module imports cleanly at app boot
even before the dependency or the tokens exist.
"""

from .app import slack_enabled, start_slack
from .http import router

__all__ = ["start_slack", "slack_enabled", "router"]
