#!/usr/bin/env python3
"""AgeniusDesk agent-roster hook for Claude Code.

Installed as BOTH PreToolUse and PostToolUse hook, matched on tool_name=Agent.
Claude Code pipes the hook event JSON to stdin; we parse it, compute a stable
run_id (so pre and post events correlate), and POST to AgeniusDesk.

Hook contract:
  - Never block the tool call (exit 0 on any error)
  - Don't print to stdout (Claude Code may interpret it as hook output)
  - Log failures to stderr so they show up in journalctl but don't disrupt
    the user's session.

Install via: install/install-hooks.sh
Configure via env vars:
  AGENIUSDESK_URL    base URL (default http://localhost:3000)
  AGENIUSDESK_TOKEN  AGD_ADMIN_TOKEN bearer; required when AGD_REQUIRE_AUTH is on
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import urllib.error
import urllib.request

AGENIUSDESK_URL = os.environ.get("AGENIUSDESK_URL", "http://localhost:3000").rstrip("/")
AGENIUSDESK_TOKEN = os.environ.get("AGENIUSDESK_TOKEN", "")
TIMEOUT_SECONDS = 2.0


def compute_run_id(session_id: str, tool_input: dict) -> str:
    """Deterministic ID so PreToolUse and PostToolUse hash to the same value.

    Claude Code doesn't expose a tool_use_id across hook events, so we fall
    back to hashing (session + canonicalized tool_input). Same input bytes
    in both hooks = same hash.
    """
    canonical = json.dumps(tool_input, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(f"{session_id}::{canonical}".encode()).hexdigest()
    return digest[:16]


def build_payload(body: dict) -> dict | None:
    """Coerce the Claude Code hook body into our canonical event shape."""
    hook_event = body.get("hook_event_name") or body.get("hook_type")
    tool_name = body.get("tool_name")
    session_id = body.get("session_id", "unknown")
    tool_input = body.get("tool_input") or {}

    # Only care about Agent tool invocations.
    if tool_name != "Agent":
        return None

    run_id = compute_run_id(session_id, tool_input)

    if hook_event == "PreToolUse":
        return {
            "event": "agent.started",
            "run_id": run_id,
            "session_id": session_id,
            "subagent_type": tool_input.get("subagent_type", ""),
            "description": tool_input.get("description", ""),
            "prompt": tool_input.get("prompt", ""),
        }

    if hook_event == "PostToolUse":
        tool_response = body.get("tool_response") or {}
        result = ""
        error = ""
        if isinstance(tool_response, dict):
            # FastMCP / standard tool response shapes:
            result = (
                tool_response.get("result")
                or tool_response.get("content")
                or tool_response.get("output")
                or ""
            )
            error = tool_response.get("error", "") or ""
            # If content is a list of blocks, flatten text.
            if isinstance(result, list):
                texts = []
                for block in result:
                    if isinstance(block, dict) and "text" in block:
                        texts.append(block["text"])
                result = "\n".join(texts)
        elif isinstance(tool_response, str):
            result = tool_response

        return {
            "event": "agent.completed",
            "run_id": run_id,
            "result": str(result)[:10000],
            "error": str(error)[:2000],
            "token_usage": tool_response.get("usage") if isinstance(tool_response, dict) else None,
        }

    return None


def post(payload: dict) -> None:
    url = f"{AGENIUSDESK_URL}/api/agents/events"
    headers = {"Content-Type": "application/json"}
    if AGENIUSDESK_TOKEN:
        headers["Authorization"] = f"Bearer {AGENIUSDESK_TOKEN}"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers=headers,
        method="POST",
    )
    urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS).read()


def main() -> int:
    try:
        body = json.load(sys.stdin)
    except Exception as e:
        print(f"n8n-agency-hook: failed to read stdin: {e}", file=sys.stderr)
        return 0

    try:
        payload = build_payload(body)
        if payload is None:
            return 0
        post(payload)
    except (urllib.error.URLError, TimeoutError) as e:
        # AgeniusDesk unreachable — silent fail, we never block the tool.
        print(f"n8n-agency-hook: post failed ({e})", file=sys.stderr)
    except Exception as e:
        print(f"n8n-agency-hook: unexpected error: {e}", file=sys.stderr)

    return 0


if __name__ == "__main__":
    sys.exit(main())
