#!/usr/bin/env bash
# AgeniusDesk Claude Code hook installer.
#
# Copies install/claude-hook.py to ~/.claude/hooks/ageniusdesk-agent.py and
# merges PreToolUse + PostToolUse entries (matcher=Agent) into
# ~/.claude/settings.json.
#
# Idempotent: re-running updates the script and leaves the settings file
# alone if the entry already exists.
#
# Configure the target AgeniusDesk URL via:
#   AGENIUSDESK_URL=http://10.99.0.53:3000 ./install/install-hooks.sh

set -euo pipefail

HOOK_NAME="ageniusdesk-agent.py"
CLAUDE_DIR="${HOME}/.claude"
HOOKS_DIR="${CLAUDE_DIR}/hooks"
SETTINGS_FILE="${CLAUDE_DIR}/settings.json"
SCRIPT_SRC="$(cd "$(dirname "$0")" && pwd)/claude-hook.py"
SCRIPT_DST="${HOOKS_DIR}/${HOOK_NAME}"
AGENIUSDESK_URL_VAL="${AGENIUSDESK_URL:-http://localhost:3000}"

if [[ ! -f "$SCRIPT_SRC" ]]; then
  echo "ERROR: hook script not found at $SCRIPT_SRC" >&2
  exit 1
fi

mkdir -p "$HOOKS_DIR"
cp "$SCRIPT_SRC" "$SCRIPT_DST"
chmod +x "$SCRIPT_DST"
echo "✓ Hook script installed to $SCRIPT_DST"

# The command invocation always sets AGENIUSDESK_URL so the hook knows where
# to post. The script itself falls back to http://localhost:3000 if unset.
HOOK_CMD="AGENIUSDESK_URL=${AGENIUSDESK_URL_VAL} python3 ${SCRIPT_DST}"

# Merge into settings.json using Python (jq not always available).
python3 - <<PY
import json
import os
from pathlib import Path

settings_path = Path("${SETTINGS_FILE}")
hook_cmd = "${HOOK_CMD}"

settings = {}
if settings_path.exists():
    try:
        settings = json.loads(settings_path.read_text())
    except Exception:
        print("WARN: could not parse existing settings.json, starting fresh")
        settings = {}

settings.setdefault("hooks", {})

def merge_hook(event_name):
    entries = settings["hooks"].setdefault(event_name, [])
    # Find any existing matcher=Agent block so we don't duplicate
    for block in entries:
        if block.get("matcher") == "Agent":
            for h in block.get("hooks", []):
                if h.get("command") == hook_cmd:
                    return False  # already installed
            block.setdefault("hooks", []).append({"type": "command", "command": hook_cmd})
            return True
    entries.append({
        "matcher": "Agent",
        "hooks": [{"type": "command", "command": hook_cmd}],
    })
    return True

added_pre = merge_hook("PreToolUse")
added_post = merge_hook("PostToolUse")

settings_path.parent.mkdir(parents=True, exist_ok=True)
settings_path.write_text(json.dumps(settings, indent=2))

if added_pre or added_post:
    print(f"✓ Hooks added to {settings_path}")
else:
    print(f"• Hooks already present in {settings_path}")

print(f"  AGENIUSDESK_URL = ${AGENIUSDESK_URL_VAL}")
print()
print("Next: start a new Claude Code session and spawn an agent.")
print("Visit the Agents view in n8n Agency to see live activity.")
PY
