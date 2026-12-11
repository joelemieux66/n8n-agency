# Claude reviewers

Briefs for the single-concern reviewers that the `repo-review` skill runs in a Claude Code session: each reviewer is
a background subagent, its findings stay private in that session, and nothing is posted to GitHub. (These used to run
on GitHub Actions; that was removed on 2026-12-11.)

```text
config.json        product: the line every brief starts with; required_checks: for merge-gate.js; scan_tools: extra
                   commands a reviewer may be told it can run
<name>.md          one reviewer: frontmatter + its focus
bin/agents.js      node .github/claude-agents/bin/agents.js prompt <name> scan   prints a reviewer's full brief
bin/merge-gate.js  node .github/claude-agents/bin/merge-gate.js <pr>   PR is open, mergeable, every check green and
                   the required checks passed
```

Frontmatter (all optional except `name`):

| Key | Meaning |
|---|---|
| `name` | The reviewer's tag, as it appears in its findings: `[name][severity]`. |
| `paths` | Comma-separated globs: the code this reviewer is about. |
| `modes` | Leave out, or include `scan` (the mode the skill uses). |
| `when` | `fix-claim`: a reviewer for checking a claimed fix, not for a whole-repo review. |
| `model` | A Claude model id for this reviewer. |
| `max_turns` | A guide to how long its review should take (default 30). |

The body is the reviewer's focus: what it checks and what it must leave to the others. Keep each reviewer to one
concern; overlapping reviewers repeat each other's findings.
