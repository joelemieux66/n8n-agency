# Review agent benchmark

Scores the Claude reviewers in `.github/claude-agents` against bugs we know are real, so a change to a reviewer's prompt
or model can be judged by numbers instead of by feel.

- `cases/<id>.patch`: each plants one real bug from earlier work into the current code.
- `cases.json`: what each case is and which reviewers are expected to find it.
- `../bin/bench-score.js`: compares the reviewers' findings with the cases.

## Run it

Actions → **Claude review benchmark** → **Run workflow**, on the branch whose reviewers you want to score (`all`, or
one reviewer). The run summary shows a table per reviewer:

- **Recall**: of the planted bugs it was expected to find, how many it found.
- **On a planted bug**: how many of its findings point at one. The rest are listed for a person to judge: a finding off
  the planted bugs may still be real, so it is not counted as false automatically.

Run it before merging any change to an agent file, and compare with the last run on `main`. A reviewer should not lose
recall. 

## Add a case

1. Make the buggy change, then `git diff -- <file> > .github/claude-agents/bench/cases/<id>.patch` and undo the change.
2. Add `{id, agents, about}` to `cases.json`.
3. `node .github/claude-agents/bin/check.js` (also run by `claude-agents-check.yml`) checks that every case applies
   to the current code. If a later change stops a case from applying, that check fails, and the case has to be updated.

A good case is a bug that really happened (or nearly did), is one small change, and is caught by a test where possible,
which proves it is a bug.
