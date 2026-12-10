#!/usr/bin/env python3
"""Code review via OpenAI gpt-5.3-codex.

Usage:
    python scripts/code-review.py [--base BRANCH] [--files FILE ...]

    --base BRANCH   diff against this branch (default: main)
    --files FILE    review specific files instead of git diff
    --staged        review staged changes only (git diff --cached)

Reads OPENAI_KEY from environment (falls back to OPENAI_API_KEY).
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys

MODEL = "gpt-5.3-codex"

SYSTEM_PROMPT = """\
You are a senior software engineer performing a code review. You will be given a
git diff or code snippet from the AgeniusDesk codebase (Python FastAPI backend +
vanilla JS frontend).

Review for: bugs, security issues (XSS, injection, secret leakage), correctness,
edge cases, and anything that would break in production. Also flag obvious
maintainability issues but deprioritise style nits.

Output a JSON object matching this schema exactly — no markdown fences, no prose
outside the JSON:

{
  "summary": "2-3 sentence overall assessment",
  "approved": true|false,
  "findings": [
    {
      "severity": "critical|major|minor|suggestion",
      "category": "bug|security|performance|correctness|maintainability|style",
      "file": "path/to/file or unknown",
      "line_hint": "L42 or L12-18 or empty string",
      "description": "one-sentence diagnosis",
      "suggestion": "concrete fix"
    }
  ]
}

approved is false if there are any critical or major findings.
Be terse. If the diff is clean, say so in summary and return approved: true with
an empty findings list.\
"""


def get_diff(base: str, staged: bool) -> str:
    if staged:
        cmd = ["git", "diff", "--cached"]
    else:
        cmd = ["git", "diff", f"{base}...HEAD"]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        # Fall back to uncommitted changes
        result = subprocess.run(["git", "diff", "HEAD"], capture_output=True, text=True)
    return result.stdout.strip()


def get_file_contents(paths: list[str]) -> str:
    parts = []
    for p in paths:
        try:
            content = open(p).read()
            parts.append(f"=== {p} ===\n{content}")
        except OSError as e:
            parts.append(f"=== {p} === (ERROR: {e})")
    return "\n\n".join(parts)


MAX_CONTENT_CHARS = 80_000  # ~20K tokens; codex context window


def call_openai(content: str, api_key: str) -> dict:
    from urllib.error import HTTPError
    from urllib.request import Request, urlopen

    if len(content) > MAX_CONTENT_CHARS:
        print(
            f"  Diff truncated from {len(content):,} to {MAX_CONTENT_CHARS:,} chars "
            f"(review HEAD files with --files for full coverage)",
            file=sys.stderr,
        )
        content = content[:MAX_CONTENT_CHARS] + "\n\n[... diff truncated ...]"

    input_text = f"{SYSTEM_PROMPT}\n\n### Diff / Code\n\n{content}\n\n### Review (JSON only)\n"

    payload = json.dumps({
        "model": MODEL,
        "input": input_text,
        "temperature": 0.2,
        "max_output_tokens": 2048,
    }).encode()

    req = Request(
        "https://api.openai.com/v1/responses",
        data=payload,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urlopen(req, timeout=120) as resp:
            data = json.loads(resp.read())
    except HTTPError as e:
        body = e.read().decode(errors="replace")
        print(f"OpenAI API error {e.code}: {body}", file=sys.stderr)
        sys.exit(1)

    raw = data["output"][0]["content"][0]["text"].strip()
    # Strip markdown fences if the model wraps anyway
    if raw.startswith("```"):
        raw = raw.split("```")[1]
        if raw.startswith("json"):
            raw = raw[4:]
    return json.loads(raw)


def render(report: dict) -> None:
    approved = report.get("approved", False)
    findings = report.get("findings", [])

    status = "\033[32m APPROVED\033[0m" if approved else "\033[31m REJECTED\033[0m"
    print(f"\n{'='*60}")
    print(f"  Code Review — {MODEL}{status}")
    print(f"{'='*60}")
    print(f"\n{report.get('summary', '')}\n")

    if not findings:
        print("  No findings.\n")
        return

    severity_order = {"critical": 0, "major": 1, "minor": 2, "suggestion": 3}
    severity_color = {
        "critical": "\033[1;31m",
        "major": "\033[33m",
        "minor": "\033[36m",
        "suggestion": "\033[90m",
    }
    reset = "\033[0m"

    findings_sorted = sorted(findings, key=lambda f: severity_order.get(f.get("severity", "suggestion"), 3))

    for f in findings_sorted:
        sev = f.get("severity", "?")
        col = severity_color.get(sev, "")
        loc = f.get("file", "")
        if f.get("line_hint"):
            loc = f"{loc}:{f['line_hint']}"
        print(f"  {col}[{sev.upper()}]{reset} {f.get('category', '')}  {loc}")
        print(f"    {f.get('description', '')}")
        if f.get("suggestion"):
            print(f"    \033[90mFix: {f['suggestion']}\033[0m")
        print()


def main() -> None:
    parser = argparse.ArgumentParser(description="Code review via OpenAI gpt-5.3-codex")
    parser.add_argument("--base", default="main", help="Branch to diff against (default: main)")
    parser.add_argument("--files", nargs="+", metavar="FILE", help="Review specific files")
    parser.add_argument("--staged", action="store_true", help="Review staged changes only")
    args = parser.parse_args()

    api_key = os.environ.get("OPENAI_KEY") or os.environ.get("OPEN_AI_KEY") or os.environ.get("OPENAI_API_KEY")
    if not api_key:
        print("Error: OPENAI_KEY or OPENAI_API_KEY not set in environment", file=sys.stderr)
        sys.exit(1)

    if args.files:
        content = get_file_contents(args.files)
        label = f"Reviewing {len(args.files)} file(s)"
    else:
        content = get_diff(args.base, args.staged)
        if not content:
            print("No diff found — nothing to review.")
            sys.exit(0)
        label = f"Reviewing diff against {args.base}" if not args.staged else "Reviewing staged changes"

    print(f"{label} ({len(content):,} chars) …", file=sys.stderr)

    report = call_openai(content, api_key)
    render(report)


if __name__ == "__main__":
    main()
