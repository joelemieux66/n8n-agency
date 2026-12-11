# Review process

How a change gets from a branch to `main`. Reviews run in Claude Code, privately: nothing is posted to GitHub. In
Claude Code, "land this" (the `land-feature` skill) runs every step below and stops twice for you: which findings to
fix, and the go-ahead to merge.

## What GitHub enforces

A ruleset on `main` (repository settings, Rules):

- No direct pushes: every change goes through a pull request. No approval is required, since the maintainer cannot
  approve their own PR.
- The `lint-and-test` and `kubernetes-kind` checks must pass on the PR.
- No force-push to `main`, and `main` cannot be deleted.
- The repository admin can bypass it, for an emergency only (a broken CI that blocks its own fix).

PRs land by squash merge, the only merge method enabled, and the branch is deleted on merge. The change review and
the merge gate below are not enforced by GitHub: the gate is a script, so run it before every merge.

## For every feature or fix

1. **Branch and build.** Work on a branch off `main` (`joe/<feature>`). Run the tests before pushing (CLAUDE.md,
   "Working in this repo"): ruff and pytest against the test Postgres.
2. **Open the PR, then review it.** In Claude Code: "run change-review on PR #<n>". The `change-review` skill:
   - picks the reviewers the changed files need (`.github/claude-agents/*.md`: bugs, security, tenancy, migrations,
     docs), plus `fix-verifier` when the PR says it fixes something ("Fixes #12");
   - runs each one as a background subagent on the PR's diff;
   - validates every finding by script and checks every high and medium against the code;
   - records the result for the PR's head commit in the clone's git folder;
   - reports the findings in chat. Security and tenancy findings never go in a PR body, commit message or comment:
     this repo is public.
3. **Act on the findings.**
   - High: blocks the merge. Fix it, or show it is wrong (the finding is marked `false-positive` with the reason).
   - Medium: fix it, or decide `wont-fix` with a reason. The decision is kept in the record.
   - Low: your call. Lows are passed on without being checked against the code.

   One finding per commit. Security fixes get neutral commit messages.
4. **Review the fixes.** After pushing fixes: "run change-review again". It reviews only the new commits, carries the
   earlier record forward and marks the findings the fixes resolve. Fixes can break things too, so don't skip this.
5. **Gate, then merge.** "Merge it" runs `node .github/claude-agents/bin/merge-gate.js <pr>` first. It refuses unless:
   - the PR is open, not a draft and mergeable;
   - every check is green, and `lint-and-test` and `kubernetes-kind` passed;
   - a review is recorded for the PR's exact head commit;
   - that review covers the whole PR, from its merge-base;
   - every reviewer the change needs ran;
   - no high finding is open, and no review thread tagged `[<reviewer>][high]` is unresolved.

   When it passes, it prints the head commit it checked and the merge command:
   `gh pr merge <pr> --squash --delete-branch --match-head-commit <head>`. `--match-head-commit` refuses the merge if
   anything was pushed after the gate ran. Then fast-forward the local `main` (`git switch main && git pull --ff-only`).
   Don't merge with the GitHub button: it skips the gate.

   The gate has two overrides, each taking a reason it prints:
   - `--skip-review "<why>"` passes without a recorded review. Use it only when you decide a PR needs no review,
     never as a shortcut past open findings.
   - `--gate-change "<why>"` accepts that the PR changes the gate's own scripts while you run the gate from the PR
     branch (see "Know the limits"). Read that diff first.

## Less often

- **Whole-repo review:** "review this repo" (the `repo-review` skill), before a release or a handover, or about
  monthly. It finds what one-change reviews miss.
- **Benchmark the reviewers:** after changing a reviewer's brief or model ("benchmark the reviewers"). When a real bug
  got past the reviewers, add it as a case (`.github/claude-agents/bench/README.md`).

## Know the limits

- The record lives in this clone's `.git` folder. Another machine or a fresh clone has none, so review again there.
- Small PRs get better reviews. A 3-file change gets a closer read than a 22-file one.
- Each reviewer runs only on the paths in its file: `bugs` on `backend/`, `modules/`, `agd_module_worker/` and
  `frontend/js/`; `tenancy` on `backend/` and `modules/`; `migrations` on `backend/migrations/`, `backend/db.py`,
  `backend/database.py` and `backend/state_store.py`. `docs` runs on every change and `security` on most. For a change
  elsewhere (tests, the review kit's scripts) ask for another reviewer by name if it matters.
- A change to `.github/claude-agents/` cannot weaken its own review: `change-review` builds its briefs from the kit
  at the PR's base, and the gate takes the required checks and the reviewers the change needs from the base too. The
  gate's code is whatever runs, so run the gate from an up-to-date `main` checkout. If the PR changes the gate's own
  scripts and you run it from the branch, it refuses until you have read that diff and pass `--gate-change "<why>"`.
  A file renamed out of the kit counts as a kit change: the gate reads each renamed file's old path too.
- The gate refuses a PR of more than 3000 files, the most GitHub lists. Split it.
- A squash merge makes a new commit on `main`, so the record (keyed by the PR's head) does not name `main`'s commit.
  The PR links the two.
