# Claude reviewers

Single-concern reviewers that Claude Code runs as background subagents, privately (nothing is posted to GitHub):

- **change-review** skill: one change (a PR, branch or commit range), before merging. Its result is recorded, and
  the merge gate requires it.
- **repo-review** skill: the whole repo, now and then.

Both skills give every reviewer the same ground rules and findings format (the repo-review skill's
`references/brief-template.md`) and validate the findings with its `scripts/check_findings.py`: cited files and lines
exist, every reviewer says what it covered, no secret value is copied, and the repo was not touched.

```text
config.json           product: the line every brief starts with; required_checks: CI checks merge-gate.js requires;
                      bench_hide: files the benchmark hides (tests that name the planted bugs)
<name>.md             one reviewer: frontmatter + its focus
bin/agents.js         matrix diff <changed.txt> | matrix scan    which reviewers to run
                      prompt <name> diff|scan                    a reviewer's concern and what to review (env BASE, CONTEXT)
                      brief <name> <mode> <run-dir> <template>   the prompt plus the template's rules and findings format
bin/review-record.js  import <findings.json> <base> [--carry <c>] | set | regrade | show: the record of a change
                      review, kept in the clone's git folder
bin/merge-gate.js     <pr> [--skip-review "<why>"] [--gate-change "<why>"]   checks green, required checks passed, a
                      review recorded for the head commit with every reviewer the change needs, no open high finding.
                      When the PR changes this folder, the required checks and reviewers come from the PR's base; a PR
                      that changes the gate's own scripts needs --gate-change, or run the gate from main
bin/bench.js          plant <dir> | offsets | refresh: the planted copy for scoring blind; keep the patches exact
bin/bench-score.js    <run-dir>: recall per reviewer on the planted bugs, from check_findings.py's findings.json
bench/                cases.json + cases/<id>.patch: real bugs to plant (see bench/README.md)
```

Run everything from the repo root: `node .github/claude-agents/bin/<script>`.

Frontmatter (all optional except `name`):

| Key | Meaning |
|---|---|
| `name` | The reviewer's tag in findings and records. |
| `paths` | Comma-separated globs. In a change review the reviewer runs only if the change touches one. Empty means always. |
| `modes` | `diff`, `scan` or both (default both). |
| `when` | `fix-claim`: in a change review, run only if the change says it fixes something (`Fixes #N`, "review comment"); its brief then carries the claims (CONTEXT), since reviewers make no network calls. |
| `model` | A Claude model id for this reviewer (`claude-haiku-5-5`...); empty means the session's default. |
| `max_turns` | A guide to how long its review should take (default 30). |

The body is the reviewer's focus: what it checks and what it must leave to the others. Keep each reviewer to one
concern; overlapping reviewers repeat each other's findings. After changing a reviewer, benchmark it (change-review
skill, "benchmark the reviewers") and compare with the last score.

How a change uses all this, from branch to merge: [docs/review-process.md](../../docs/review-process.md).

## Add to another repo

Copy this folder, delete the reviewer files and bench cases that are about this repo, write `config.json` and
reviewers for the new repo's risks (start with three or four), and add bench cases from its real bugs as they turn up.
Tests worth copying: `tests/js/review_agents.test.js`, `review_review.test.js` and `review_bench.test.js` (adapt the
reviewer names and the case used by the scorer test); `tests/test_review_kit.py` runs them under pytest.
