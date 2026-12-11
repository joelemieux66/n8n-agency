# Claude review kit

Claude reviewers for a GitHub repo: each reviewer checks one concern, on PRs (inline comments), on demand over the whole
repo (one issue each), and against planted bugs (a score). Everything the workflows run lives in this folder, so the
kit moves to another repo as this folder plus four workflow files.

```text
.github/claude-agents/
  config.json          what differs per repo (below)
  <name>.md            one file per reviewer: frontmatter + its focus
  bin/agents.js        builds the review matrix, prompts and allowed tools from the reviewer files
  bin/check.js         validates the kit; checks every bench case still applies (claude-agents-check.yml)
  bin/merge-gate.js    says whether a PR may merge: checks green, required checks passed, no open high finding
  bin/run-cost.js      one cost line per reviewer run, for the workflow summary
  bin/review-tally.js  👍/👎 on the reviewers' comments, per reviewer (precision)
  bin/bench-score.js   scores the benchmark run
  bench/               planted bugs (cases.json + cases/<id>.patch), see bench/README.md
.github/workflows/
  claude-review.yml    on PR open / ready, and again on the claude-review label
  claude-scan.yml      manual: whole repo, one issue per reviewer
  claude-bench.yml     manual: score the reviewers on the planted bugs
  claude-agents-check.yml  free: the kit is valid and the bench cases apply
```

## config.json

| Key | Meaning |
|---|---|
| `product` | One line on what the repo is; every prompt starts "You are the X reviewer for <product>". |
| `required_checks` | Check names that must have passed before `merge-gate.js` says ready (a green rollup alone can mean they never ran). |
| `scan_tools` | Extra commands the whole-repo scan may run, as `Bash(<command>)`, e.g. the test command. Empty if tests need services the scan job lacks. |
| `bench_hide` | Files the benchmark deletes before the reviewer looks, because they name the planted bugs (tests of the kit itself). |

## Reviewer files

Frontmatter (all optional except `name`):

| Key | Meaning |
|---|---|
| `name` | The reviewer's tag, as it appears in its comments: `[name][severity]`. |
| `paths` | Comma-separated globs. On a PR the reviewer runs only if the diff touches one. Empty means always. |
| `modes` | Where it runs: `pr`, `scan`, `bench` (comma-separated). Default: all three. |
| `when` | `fix-claim`: on a PR, run only if the PR says it fixes something (`Fixes #N`, or "review comment"). |
| `model` | A Claude model id for this reviewer; empty means the action's default. |
| `tools` | Extra read-only tools on a PR, from a fixed list in `bin/agents.js` (`gh issue view`, `gh api repos/`). |
| `max_turns` | Turn cap on a PR (default 30). The scan uses twice this. |

The body is the reviewer's focus: what it checks and what it must not comment on. Keep each reviewer to one concern
and say what to leave to the others; overlapping reviewers repeat each other's findings.

## Add the kit to another repo

1. Copy this folder and the four `claude-*.yml` workflows. Delete the reviewer files and `bench/cases` that are about
   this repo's code; keep `bin/` and the README files as they are.
2. Write `config.json` for the repo: its `product` line, its own CI job names in `required_checks`.
3. Write reviewers for its risks (start with three or four; add more when the tally shows a gap, not before).
4. Repo secret `ANTHROPIC_API_KEY`, and the Claude GitHub App installed on the repo (github.com/apps/claude).
5. `node .github/claude-agents/bin/check.js` passes, then merge to the default branch. Until the kit is on the default
   branch, the reviewers do not run: the PR workflow loads the kit from the base branch (so a PR cannot change what
   runs with the workflow's token), and the Claude action skips any PR that edits its own workflow file.
6. Add bench cases from real bugs as they are found (see `bench/README.md`), and run the benchmark after any change
   to a reviewer.

Use `bin/` from the repo root: `node .github/claude-agents/bin/merge-gate.js <pr>`, `node .github/claude-agents/bin/review-tally.js`.
