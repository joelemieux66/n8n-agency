#!/usr/bin/env node
// Refuses a merge until a PR is ready: every check finished and none failed (the Tests check must have passed), no
// Claude reviewer still running, and no unresolved review thread that starts with a [<reviewer>][high] finding.
//   node .github/claude-agents/bin/merge-gate.js <pr-number> [owner/repo]       exit 0 = ready, 1 = not ready (reasons printed)
// Uses the gh CLI. Branch protection would enforce this on GitHub, but it needs a paid plan on a private repo.
const { execFileSync } = require("node:child_process");
const fs = require("node:fs"), path = require("node:path");
const CONFIG = JSON.parse(fs.readFileSync(path.join(__dirname, "..", "config.json"), "utf8"));
const [pr, repoArg] = process.argv.slice(2);
if (!/^\d+$/.test(pr || "")) { console.error("usage: merge-gate.js <pr-number> [owner/repo]"); process.exit(2); }
const gh = (...a) => JSON.parse(execFileSync("gh", a, { encoding: "utf8" }));
const repo = repoArg || gh("repo", "view", "--json", "nameWithOwner").nameWithOwner;
const [owner, name] = repo.split("/");

const reasons = [];
const view = gh("pr", "view", pr, "--repo", repo, "--json", "state,isDraft,mergeable,statusCheckRollup");
if (view.state !== "OPEN") reasons.push(`the PR is ${view.state.toLowerCase()}`);
if (view.isDraft) reasons.push("the PR is a draft");
if (view.mergeable === "CONFLICTING") reasons.push("the PR has merge conflicts");
else if (view.mergeable !== "MERGEABLE") reasons.push(`GitHub has not worked out whether the PR merges cleanly (${String(view.mergeable).toLowerCase()}): try again in a minute`);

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

// The Claude action skips itself (and its check still passes) on a PR that changes its own workflow file, so such a
// PR was not reviewed by the Claude reviewers: say so, since a green check here proves nothing.
const files = execFileSync("gh", ["pr", "diff", pr, "--repo", repo, "--name-only"], { encoding: "utf8" }).split("\n");
if (files.some((f) => /^\.github\/workflows\/claude-/.test(f))) console.log(`Note: PR #${pr} changes a Claude workflow, so the Claude reviewers skipped it: review it yourself before merging.`);

if (reasons.length) { console.log(`PR #${pr} is not ready to merge:\n- ${reasons.join("\n- ")}`); process.exit(1); }
console.log(`PR #${pr} is ready to merge: ${checks.length} checks passed, no open high findings.`);
