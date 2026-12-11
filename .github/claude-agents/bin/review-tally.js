#!/usr/bin/env node
// Tallies 👍 (real) and 👎 (false, or not worth fixing) reactions on the Claude reviewers' inline comments, per reviewer,
// so a reviewer that mostly makes noise shows up. React on GitHub; then run:
//   node .github/claude-agents/bin/review-tally.js [owner/repo] [--since YYYY-MM-DD]
// Counts only top-level comments tagged [<reviewer>][<severity>] by claude[bot]. Uses the gh CLI.
const { execFileSync } = require("node:child_process");
const args = process.argv.slice(2);
const repo = args.find((a) => /^[\w.-]+\/[\w.-]+$/.test(a)) || JSON.parse(execFileSync("gh", ["repo", "view", "--json", "nameWithOwner"], { encoding: "utf8" })).nameWithOwner;
const since = args.includes("--since") ? args[args.indexOf("--since") + 1] : null;
const page = (p) => JSON.parse(execFileSync("gh", ["api", `repos/${repo}/pulls/comments?per_page=100&page=${p}&sort=created&direction=desc${since ? `&since=${since}T00:00:00Z` : ""}`], { encoding: "utf8" }));

const by = {};
for (let p = 1; p <= 50; p++) {
  const list = page(p);
  for (const c of list) {
    if (c.user?.login !== "claude[bot]" || c.in_reply_to_id) continue;
    const m = /^\[([a-z0-9-]+)\](?:\[(high|medium|low)\])?/.exec(c.body || "");
    if (!m) continue;
    const r = (by[m[1]] ||= { comments: 0, up: 0, down: 0, unrated: 0, high: 0 });
    r.comments++; if (m[2] === "high") r.high++;
    const up = c.reactions?.["+1"] || 0, down = c.reactions?.["-1"] || 0;
    r.up += up > 0 ? 1 : 0; r.down += down > 0 && !up ? 1 : 0; r.unrated += !up && !down ? 1 : 0;
  }
  if (list.length < 100) break;
}
const rows = Object.entries(by).sort();
if (!rows.length) { console.log("No tagged reviewer comments found."); process.exit(0); }
console.log(`Reviewer comments in ${repo}${since ? ` since ${since}` : ""} (👍 real, 👎 not; precision = 👍 / rated)\n`);
console.log("| Reviewer | Comments | High | 👍 | 👎 | Unrated | Precision |\n|---|---|---|---|---|---|---|");
for (const [a, r] of rows) {
  const rated = r.up + r.down;
  console.log(`| ${a} | ${r.comments} | ${r.high} | ${r.up} | ${r.down} | ${r.unrated} | ${rated ? `${Math.round((100 * r.up) / rated)}%` : "n/a"}${rated >= 10 && r.up / rated < 0.6 ? " ⚠ below 60%" : ""} |`);
}
