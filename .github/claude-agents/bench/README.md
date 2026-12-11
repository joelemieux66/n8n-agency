# Reviewer benchmark

Scores the reviewers in `.github/claude-agents` against bugs we know are real, so a change to a reviewer's focus or
model is judged by numbers instead of by feel.

- `cases/<id>.patch`: each plants one real bug into the current code. The first four are findings of the full-repo
  scan of 2026-12-11, reverted from their fixes.
- `cases.json`: what each case is and which reviewers are expected to find it.

## Run it

Ask Claude Code to "benchmark the reviewers" (the change-review skill). It plants every case into a copy of the repo
as one commit (`bin/bench.js plant`), with the review kit and the `bench_hide` files removed and a fresh history so
nothing names the cases, runs every diff reviewer on that commit, and scores them (`bin/bench-score.js`):

- **Recall**: of the planted bugs it was expected to find, how many it found.
- **On a planted bug**: how many of its findings point at one. The rest are listed for a person to judge: a finding off
  the planted bugs may still be real, so it is not counted as false automatically.

Scores are kept in the clone's git folder (`claude-review/bench/`); the skill compares each run with the last one. A
reviewer should not lose recall.

## Add a case

1. Make the buggy change, then `git diff -- <file> > .github/claude-agents/bench/cases/<id>.patch` and undo it.
2. Add `{id, agents, about}` to `cases.json`.
3. Add the tests that catch it (and any doc that describes the fix) to `bench_hide` in `config.json`, so the planted
   copy does not give the answer away.
4. Run `node tests/js/review_bench.test.js` (pytest runs it as `tests/test_review_kit.py`). It checks that every case
   applies to the current code, alone and together, at its exact lines, and that the planted copy names none of them.
   If a later change stops a case from applying, that test fails: update the case (`bin/bench.js refresh` when only
   the line numbers moved).

A good case is a bug that really happened (or nearly did), is one small change, and is caught by a test where possible,
which proves it is a bug.
