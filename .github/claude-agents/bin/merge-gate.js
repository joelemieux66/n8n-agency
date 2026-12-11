#!/usr/bin/env node
// Refuses a merge until a PR is ready: open, not a draft, mergeable; every check finished and none failed, and the
// required checks (config.json) passed; a change review recorded for the PR's head commit (review-record.js) that
// covers the whole PR (its base is the PR's merge-base or earlier), ran every reviewer the change needs, with no open high finding; no unresolved review thread tagged [<x>][high].
//   --skip-review "<why>"   merge without a recorded review (printed, so the reason is on record in the session)
//   --gate-change "<why>"  accept that this PR changes the gate's own scripts (bin/merge-gate.js, review-record.js,
//                          agents.js), which this run is executing; read that diff yourself first
// When the PR changes .github/claude-agents/, the required checks and the reviewers it needs come from the kit at the
// PR's base, never from the PR. Run the gate from an up-to-date main checkout or worktree, so the gate's code is main's too.
//   node .github/claude-agents/bin/merge-gate.js <pr-number> [owner/repo]       exit 0 = ready, 1 = not ready (reasons printed)
// Uses the gh CLI. GitHub (the main ruleset) enforces only PR + checks; the review record is enforced here, so run this
// before every merge and merge with gh pr merge --squash --match-head-commit <the head it checked>.
const { execFileSync } = require("node:child_process");
const fs = require("node:fs"), path = require("node:path");
let CONFIG = JSON.parse(fs.readFileSync(path.join(__dirname, "..", "config.json"), "utf8"));
const argv = process.argv.slice(2);
const skipAt = argv.indexOf("--skip-review"), skipWhy = skipAt >= 0 ? argv.splice(skipAt, 2)[1] : null;
if (skipAt >= 0 && !skipWhy) { console.error('--skip-review needs a reason: --skip-review "<why>"'); process.exit(2); }
const gateAt = argv.indexOf("--gate-change"), gateWhy = gateAt >= 0 ? argv.splice(gateAt, 2)[1] : null;
if (gateAt >= 0 && !gateWhy) { console.error('--gate-change needs a reason: --gate-change "<why>"'); process.exit(2); }
const [pr, repoArg] = argv;
if (!/^\d+$/.test(pr || "")) { console.error("usage: merge-gate.js <pr-number> [owner/repo]"); process.exit(2); }
const gh = (...a) => JSON.parse(execFileSync("gh", a, { encoding: "utf8" }));
const repo = repoArg || gh("repo", "view", "--json", "nameWithOwner").nameWithOwner;
const [owner, name] = repo.split("/");

const reasons = [];
const view = gh("pr", "view", pr, "--repo", repo, "--json", "state,isDraft,mergeable,statusCheckRollup,headRefOid,baseRefOid,title,body,commits,changedFiles");
if (view.state !== "OPEN") reasons.push(`the PR is ${view.state.toLowerCase()}`);
if (view.isDraft) reasons.push("the PR is a draft");
if (view.mergeable === "CONFLICTING") reasons.push("the PR has merge conflicts");
else if (view.mergeable !== "MERGEABLE") reasons.push(`GitHub has not worked out whether the PR merges cleanly (${String(view.mergeable).toLowerCase()}): try again in a minute`);

// The PR's diff, and the kit it is judged by: the base's when the PR changes the kit.
// Every path the PR touches, with the old name of each renamed file, so a file moved out of the kit still counts.
const files = [...new Set(execFileSync("gh", ["api", "--paginate", `repos/${repo}/pulls/${pr}/files`, "--jq", ".[] | .filename, (.previous_filename // empty)"], { encoding: "utf8" }).split("\n").filter(Boolean))];
// GitHub's file list stops at 3000 files without an error: refuse rather than judge a PR by part of its diff.
if (typeof view.changedFiles === "number" && view.changedFiles > 3000) reasons.push(`the PR changes ${view.changedFiles} files, more than GitHub lists (3000): split it`);
const R = require("./review-record.js");
const kitChanged = files.some((f) => f.startsWith(".github/claude-agents/"));
if (kitChanged) {
  try {
    process.env.AGENTS_KIT_DIR = R.baseKit(view.baseRefOid);
    CONFIG = JSON.parse(fs.readFileSync(path.join(process.env.AGENTS_KIT_DIR, "config.json"), "utf8"));
  } catch { reasons.push(`this PR changes the review kit, and its base ${view.baseRefOid.slice(0, 7)} is not here to read the kit from: git fetch origin, then run the gate again`); }
  const changedGate = (() => { try { return R.gateChanged(view.baseRefOid); } catch { return R.GATE_FILES; } })();
  if (changedGate.length && !gateWhy) reasons.push(`the gate running now differs from the PR's base in ${changedGate.join(", ")}: run it from an up-to-date main checkout, or read that diff yourself and pass --gate-change "<why>"`);
}
const checks = (view.statusCheckRollup || []).map((c) => ({ name: c.name || c.context, status: c.status || (c.state === "PENDING" ? "IN_PROGRESS" : "COMPLETED"), conclusion: c.conclusion || c.state }));
const OK = new Set(["SUCCESS", "SKIPPED", "NEUTRAL"]);
for (const c of checks) {
  if (c.status !== "COMPLETED") reasons.push(`check "${c.name}" has not finished`);
  else if (!OK.has(String(c.conclusion).toUpperCase())) reasons.push(`check "${c.name}" ended ${String(c.conclusion).toLowerCase()}`);
}
// The repo's own test checks (config.json required_checks) must have run and passed: green alone could mean they never ran.
for (const name of CONFIG.required_checks || []) if (!checks.some((c) => c.name === name && String(c.conclusion).toUpperCase() === "SUCCESS")) reasons.push(`the "${name}" check has not passed`);

// Every review thread, page by page (a PR can have more than 100).
const q = `query($o:String!,$n:String!,$p:Int!,$c:String){repository(owner:$o,name:$n){pullRequest(number:$p){reviewThreads(first:100,after:$c){pageInfo{hasNextPage endCursor}nodes{isResolved path line comments(first:1){nodes{body}}}}}}}`;
const threads = [];
for (let cursor = null; ;) {
  const page = gh("api", "graphql", "-f", `query=${q}`, "-F", `o=${owner}`, "-F", `n=${name}`, "-F", `p=${pr}`, ...(cursor ? ["-f", `c=${cursor}`] : [])).data.repository.pullRequest.reviewThreads;
  threads.push(...page.nodes);
  if (!page.pageInfo.hasNextPage) break;
  cursor = page.pageInfo.endCursor;
}
for (const t of threads) {
  const body = t.comments.nodes[0]?.body || "";
  const tag = /^\[([a-z0-9-]+)\]\[high\]/.exec(body);
  if (!t.isResolved && tag) reasons.push(`unresolved high finding from ${tag[1]} at ${t.path}:${t.line ?? "?"}`);
}

// The change review: recorded locally for exactly this head commit, covering every reviewer the change needs.
let reviewNote = "";
if (skipWhy) reviewNote = `review skipped: ${skipWhy}`;
else {
  const A = require("./agents.js");
  const os = require("node:os"), tmp = path.join(fs.mkdtempSync(path.join(os.tmpdir(), "gate-")), "changed.txt");
  fs.writeFileSync(tmp, files.join("\n"));
  process.env.CONTEXT = [view.title, view.body, ...(view.commits || []).map((c) => `${c.messageHeadline}\n${c.messageBody || ""}`)].join("\n");
  const needed = A.matrix("diff", tmp).map((a) => a.name);
  let rec = null;
  try { rec = R.load(view.headRefOid); } catch { rec = null; }
  if (!rec) reasons.push(`no change review recorded for the head commit ${view.headRefOid.slice(0, 7)} (fetch it, run the change-review skill, or --skip-review "<why>")`);
  else {
    const partial = R.coversBase(rec, view.baseRefOid, view.headRefOid);
    if (partial) reasons.push(partial);
    const missing = needed.filter((n) => !rec.reviewers.includes(n));
    if (missing.length) reasons.push(`the recorded review did not run ${missing.join(", ")}, which this change needs`);
    for (const f of R.open(rec)) reasons.push(`open high finding from ${f.reviewer} at ${f.file}:${f.line ?? "?"}: ${f.summary}`);
    const med = R.open(rec, "medium").length;
    reviewNote = `reviewed by ${rec.reviewers.join(", ")}${med ? `; ${med} medium finding(s) still open` : ""}`;
  }
}

if (reasons.length) { console.log(`PR #${pr} is not ready to merge:\n- ${reasons.join("\n- ")}`); process.exit(1); }
console.log(`PR #${pr} is ready to merge: ${checks.length} checks passed, ${reviewNote}${kitChanged ? `; kit read from the base ${view.baseRefOid.slice(0, 7)}` : ""}${gateWhy ? `; gate change accepted: ${gateWhy}` : ""}.\nHead checked: ${view.headRefOid}\nMerge with: gh pr merge ${pr} --squash --delete-branch --match-head-commit ${view.headRefOid}`);
