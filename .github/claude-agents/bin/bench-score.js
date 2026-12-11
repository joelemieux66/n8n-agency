#!/usr/bin/env node
// Scores the reviewers against the planted bugs in bench/. Prints a Markdown report.
//   node .github/claude-agents/bin/bench-score.js <run-dir>
// <run-dir> holds findings.json from the repo-review skill's check_findings.py (every reviewer's findings, each with its
// validated locations), or, older form, <agent>.json files of [{file, line, severity, summary}]. A finding matches a case
// when one of its locations is in the case's file within 3 lines of the case's changed lines (read from the patch).
const fs = require("node:fs");
const path = require("node:path");
const ROOT = path.join(__dirname, "..");
const SLACK = 3;

// The lines a patch changes, in the file after the change: [{file, from, to}].
function spans(patch) {
  const out = [];
  let file = null, line = 0, first = null, last = null;
  const flush = () => { if (file && first != null) out.push({ file, from: first, to: last }); first = last = null; };
  for (const l of patch.split("\n")) {
    if (l.startsWith("+++ ")) { flush(); file = l.slice(4).replace(/^b\//, ""); continue; }
    const h = /^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@/.exec(l);
    if (h) { flush(); line = Number(h[1]); continue; }
    if (!file || l.startsWith("--- ")) continue;
    if (l.startsWith("+")) { first ??= line; last = line; line++; }
    else if (l.startsWith("-")) { first ??= line; last = Math.max(last ?? line, line); }
    else if (l.startsWith(" ")) line++;
  }
  flush();
  return out;
}

function score(dir) {
  const { cases } = JSON.parse(fs.readFileSync(path.join(ROOT, "bench/cases.json"), "utf8"));
  for (const c of cases) c.spans = spans(fs.readFileSync(path.join(ROOT, "bench/cases", `${c.id}.patch`), "utf8"));
  // Normalise both forms to {agent: [{locs: [{file, line}], severity, summary}]}; null means the file was unreadable.
  const by = {};
  const fj = path.join(dir, "findings.json");
  if (fs.existsSync(fj)) {
    const j = JSON.parse(fs.readFileSync(fj, "utf8"));
    for (const n of Object.keys(j.reviewers || {})) by[n] = [];
    for (const f of j.findings || []) (by[f.reviewer] ||= []).push({ locs: (f.where || []).map((w) => ({ file: w.path, line: w.line })), severity: f.severity, summary: f.title });
  } else for (const n of fs.readdirSync(dir).filter((f) => f.endsWith(".json")).map((f) => f.slice(0, -5))) {
    try {
      const list = JSON.parse(fs.readFileSync(path.join(dir, `${n}.json`), "utf8"));
      by[n] = Array.isArray(list) ? list.filter((f) => f && typeof f === "object" && typeof f.file === "string").map((f) => ({ locs: [{ file: f.file, line: f.line }], severity: f.severity, summary: f.summary })) : "findings file is not a list";
    } catch { by[n] = "findings file is not JSON"; }
  }
  const agents = Object.keys(by).sort();
  const hit = (f, c) => c.spans.some((s) => f.locs.some((l) => l.file === s.file && Number(l.line) >= s.from - SLACK && Number(l.line) <= s.to + SLACK));
  const rows = [];
  for (const a of agents) {
    const found = by[a];
    if (typeof found === "string") { rows.push({ a, error: found }); continue; }
    const expected = cases.filter((c) => c.agents.includes(a));
    const caught = expected.filter((c) => found.some((f) => hit(f, c)));
    const onCase = found.filter((f) => cases.some((c) => hit(f, c)));
    const other = found.filter((f) => !cases.some((c) => hit(f, c)));
    rows.push({ a, expected: expected.length, caught, missed: expected.filter((c) => !caught.includes(c)), total: found.length, onCase: onCase.length, other });
  }
  const pct = (n, d) => (d ? `${Math.round((100 * n) / d)}%` : "n/a");
  const out = ["## Review agent benchmark", "", `${cases.length} planted bugs. Recall: planted bugs the agent was expected to find and did. On a planted bug: its findings that point at one (the rest are listed for a person to judge: they may be real).`, "",
    "| Agent | Recall | Findings | On a planted bug | Missed |", "|---|---|---|---|---|"];
  for (const r of rows) out.push(r.error ? `| ${r.a} | error: ${r.error} | | | |`
    : `| ${r.a} | ${r.caught.length}/${r.expected} (${pct(r.caught.length, r.expected)}) | ${r.total} | ${r.onCase} (${pct(r.onCase, r.total)}) | ${r.missed.map((c) => c.id).join(", ") || "none"} |`);
  const others = rows.filter((r) => r.other?.length);
  if (others.length) {
    out.push("", "### Findings not on a planted bug");
    for (const r of others) for (const f of r.other) out.push(`- ${r.a}: ${f.locs.map((l) => `${l.file}:${l.line}`).join(", ") || "(no location)"} [${f.severity}] ${String(f.summary || "").slice(0, 200)}`);
  }
  return { rows, text: out.join("\n") };
}

if (require.main === module) {
  const dir = process.argv[2];
  if (!dir) { console.error("usage: bench-score.js <findings-dir>"); process.exit(2); }
  console.log(score(dir).text);
}
module.exports = { spans, score };
