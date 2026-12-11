#!/usr/bin/env node
// The record of a change review, kept in this clone's git folder (never committed, never pushed): which reviewers ran on
// which commits, and every verified finding with its status. merge-gate.js refuses a PR whose head commit has no record,
// whose record misses a reviewer the change needs, or that still has an open high finding.
//
//   node .github/claude-agents/bin/review-record.js import <findings.json> <base> [<reviewer,...>]
//        build and store a record from check_findings.py's findings.json (the repo-review skill's validator): the head
//        is the commit it checked, the reviewers those that wrote a findings file with a Coverage section (or the list
//        given), every finding open. Then mark what checking against the code dropped with `set`.
//        --carry <earlier-commit>: a follow-up review of earlier..head. The record keeps the earlier record's base,
//        reviewers and findings (with their statuses) and adds the new ones; the earlier commit must be an ancestor.
//   node .github/claude-agents/bin/review-record.js save <review.json>        validate and store (keyed by its head commit)
//   node .github/claude-agents/bin/review-record.js show [<commit>]           print it (default HEAD)
//   node .github/claude-agents/bin/review-record.js set <commit> <n|id> <fixed|wont-fix|false-positive> "<why>"
//        <id> is the finding's id from findings.json (H1, M2...)
//   node .github/claude-agents/bin/review-record.js regrade <commit> <n|id> <high|medium|low> "<why>"
//
// review.json: {"base": "<commit>", "head": "<commit>", "reviewers": ["bugs", ...],
//   "findings": [{"reviewer", "severity": "high|medium|low", "file", "line", "summary", "failing_case", "fix",
//                 "status": "open|fixed|wont-fix|false-positive", "note"}]}
// Only findings that were checked against the code belong here; drop the ones that did not hold before saving.
const fs = require("node:fs");
const path = require("node:path");
const { execFileSync } = require("node:child_process");

const git = (...a) => execFileSync("git", a, { encoding: "utf8" }).trim();
const sha = (ref) => git("rev-parse", "--verify", `${ref}^{commit}`);
const dir = () => path.join(path.resolve(git("rev-parse", "--git-common-dir")), "claude-review");
const file = (commit) => path.join(dir(), `${sha(commit)}.json`);
const SEVERITIES = ["high", "medium", "low"], STATUSES = ["open", "fixed", "wont-fix", "false-positive"];

function validate(r) {
  const bad = (m) => { throw new Error(`review record: ${m}`); };
  if (!r || typeof r !== "object") bad("not an object");
  for (const k of ["base", "head"]) { if (typeof r[k] !== "string") bad(`"${k}" must be a commit`); try { r[k] = sha(r[k]); } catch { bad(`"${k}" (${r[k]}) is not a commit here`); } }
  if (!Array.isArray(r.reviewers) || !r.reviewers.length || !r.reviewers.every((x) => typeof x === "string")) bad('"reviewers" must list the reviewers that ran');
  if (!Array.isArray(r.findings)) bad('"findings" must be a list (empty if none)');
  r.findings.forEach((f, i) => {
    if (!f || typeof f !== "object") bad(`finding ${i} is not an object`);
    if (!r.reviewers.includes(f.reviewer)) bad(`finding ${i}: reviewer "${f.reviewer}" is not in "reviewers"`);
    if (!SEVERITIES.includes(f.severity)) bad(`finding ${i}: severity must be ${SEVERITIES.join("|")}`);
    if (typeof f.file !== "string" || typeof f.summary !== "string") bad(`finding ${i}: needs "file" and "summary"`);
    f.status ??= "open";
    if (!STATUSES.includes(f.status)) bad(`finding ${i}: status must be ${STATUSES.join("|")}`);
  });
  return r;
}

function load(commit = "HEAD") {
  let f;
  try { f = file(commit); } catch { return null; }
  return fs.existsSync(f) ? JSON.parse(fs.readFileSync(f, "utf8")) : null;
}
function save(r) {
  validate(r);
  fs.mkdirSync(dir(), { recursive: true });
  r.saved = new Date().toISOString();
  fs.writeFileSync(path.join(dir(), `${r.head}.json`), JSON.stringify(r, null, 2) + "\n");
  return r;
}
// check_findings.py's output -> a record. A finding the validator found broken (no valid location, missing fields) is
// kept, open: it must be repaired or ruled on, never silently lost.
function fromFindings(fj, base, reviewers) {
  if (!fj || !Array.isArray(fj.findings) || !fj.reviewers) throw new Error("not a check_findings.py findings.json");
  if (fj.tree_unchanged === false) throw new Error("findings.json says the repo changed during the review: settle that first");
  const ran = reviewers?.length ? reviewers : Object.entries(fj.reviewers).filter(([, r]) => r.coverage).map(([n]) => n);
  return {
    base, head: fj.head, reviewers: ran,
    findings: fj.findings.filter((f) => !f.accepted).map((f) => ({
      id: f.id, reviewer: f.reviewer, severity: f.severity, file: f.where?.[0]?.path || "(no valid location)", line: f.where?.[0]?.line ?? null,
      summary: f.title, failing_case: f.fields?.["failing case"] || "", fix: f.fields?.fix || "", status: "open",
      ...(f.problems?.some((p) => p.level === "error") ? { note: `validator: ${f.problems.filter((p) => p.level === "error").map((p) => p.msg).join("; ")}` } : {}),
    })),
  };
}

// A follow-up record: the earlier review's base, reviewers and findings carried onto the new head.
function carry(rec, earlierCommit) {
  const prev = load(earlierCommit);
  if (!prev) throw new Error(`no review recorded for ${earlierCommit} to carry forward`);
  try { execFileSync("git", ["merge-base", "--is-ancestor", prev.head, rec.head], { stdio: "pipe" }); }
  catch { throw new Error(`${prev.head.slice(0, 7)} is not an ancestor of ${rec.head.slice(0, 7)}: review the whole change again`); }
  const ids = new Set(prev.findings.map((f) => f.id).filter(Boolean));
  // A clashing id gets primes until it is free, so ids stay unique however many follow-ups carry the record.
  const fresh = rec.findings.map((f) => {
    if (!f.id) return f;
    let id = f.id;
    while (ids.has(id)) id += "'";
    ids.add(id);
    return id === f.id ? f : { ...f, id };
  });
  return { ...rec, base: prev.base, reviewers: [...new Set([...prev.reviewers, ...rec.reviewers])], findings: [...prev.findings, ...fresh], follows: prev.head };
}
// Whether a record covers the whole PR: its base must be the PR's merge-base or earlier. Returns null when it does,
// otherwise the reason. A review of only the last commits would otherwise pass for the whole PR.
function coversBase(rec, baseOid, headOid) {
  let mb;
  try { mb = execFileSync("git", ["merge-base", baseOid, headOid], { encoding: "utf8", stdio: "pipe" }).trim(); }
  catch { return `cannot find the PR's merge-base here: fetch ${String(baseOid).slice(0, 7)} (git fetch origin) and run the gate again`; }
  try { execFileSync("git", ["merge-base", "--is-ancestor", rec.base, mb], { stdio: "pipe" }); return null; }
  catch { return `the recorded review covers ${String(rec.base).slice(0, 7)}..${String(rec.head).slice(0, 7)}, not the whole PR (from ${mb.slice(0, 7)}): review the whole change`; }
}
// The kit as it is at <baseOid>, extracted to a temp dir: what the gate reads config.json and the reviewer files from
// when a PR changes .github/claude-agents/. Returns the dir.
const KIT = ".github/claude-agents";
function baseKit(baseOid) {
  const out = fs.mkdtempSync(path.join(require("node:os").tmpdir(), "base-kit-"));
  const tar = path.join(out, "kit.tar");
  execFileSync("git", ["archive", "--format=tar", "-o", tar, baseOid, KIT], { stdio: "pipe" });
  execFileSync("tar", ["-xf", tar, "-C", out]); fs.rmSync(tar);
  return path.join(out, KIT);
}
// The gate's own scripts that differ from <baseOid>: a PR that changes them would be judged by its own new gate.
const GATE_FILES = ["bin/merge-gate.js", "bin/review-record.js", "bin/agents.js"];
function gateChanged(baseOid, kitDir = path.join(__dirname, "..")) {
  return GATE_FILES.filter((f) => {
    let before = null;
    try { before = execFileSync("git", ["show", `${baseOid}:${KIT}/${f}`], { encoding: "utf8", stdio: "pipe" }); } catch { before = null; }
    return before !== fs.readFileSync(path.join(kitDir, f), "utf8");
  });
}
const pick = (r, key) => (/^\d+$/.test(key) ? r.findings[Number(key)] : r.findings.find((x) => x.id === key));

const open = (r, severity = "high") => (r?.findings || []).filter((f) => f.status === "open" && f.severity === severity);

if (require.main === module) {
  const [cmd, a, b, c, d] = process.argv.slice(2);
  try {
    if (cmd === "save") { const r = save(JSON.parse(fs.readFileSync(a, "utf8"))); console.log(`Saved the review of ${r.head.slice(0, 7)}: ${r.reviewers.length} reviewers, ${r.findings.length} findings, ${open(r).length} open high.`); }
    else if (cmd === "import") {
      const rest = process.argv.slice(5), ci = rest.indexOf("--carry"), earlier = ci >= 0 ? rest[ci + 1] : null;
      const list = rest.filter((x, i) => ci < 0 || (i !== ci && i !== ci + 1))[0];
      if (!a || !b || (ci >= 0 && !earlier)) throw new Error("usage: review-record.js import <findings.json> <base> [<reviewer,...>] [--carry <earlier-commit>]");
      let rec = fromFindings(JSON.parse(fs.readFileSync(a, "utf8")), b, list ? list.split(",").map((x) => x.trim()).filter(Boolean) : null);
      rec.head = sha(rec.head);
      if (earlier) rec = carry(rec, earlier);
      const r = save(rec);
      console.log(`Saved the review of ${r.head.slice(0, 7)}: ${r.reviewers.join(", ")}; ${r.findings.length} findings, ${open(r).length} open high.`);
    }
    else if (cmd === "show") { const r = load(a || "HEAD"); if (!r) { console.error(`No review recorded for ${a || "HEAD"}.`); process.exit(1); } console.log(JSON.stringify(r, null, 2)); }
    else if (cmd === "set") {
      const r = load(a); if (!r) throw new Error(`no review recorded for ${a}`);
      const f = pick(r, b);
      if (!f) throw new Error(`no finding ${b} (there are ${r.findings.length}${r.findings.some((x) => x.id) ? `: ${r.findings.map((x) => x.id).join(", ")}` : ""})`);
      if (!STATUSES.includes(c) || c === "open") throw new Error(`status must be fixed, wont-fix or false-positive`);
      if (!d) throw new Error("say why");
      Object.assign(f, { status: c, note: d }); save(r); console.log(`Finding ${b} (${f.summary}) is now ${c}.`);
    } else if (cmd === "regrade") {
      const r = load(a); if (!r) throw new Error(`no review recorded for ${a}`);
      const f = pick(r, b); if (!f) throw new Error(`no finding ${b}`);
      if (!SEVERITIES.includes(c)) throw new Error(`severity must be ${SEVERITIES.join("|")}`);
      if (!d) throw new Error("say why");
      Object.assign(f, { severity: c, note: `${f.note ? f.note + "; " : ""}was ${f.severity}: ${d}` }); save(r); console.log(`Finding ${b} (${f.summary}) is now ${c}.`);
    } else throw new Error("usage: review-record.js regrade <commit> <n|id> <severity> \"<why>\" | import <findings.json> <base> [<reviewers>] | save <review.json> | show [<commit>] | set <commit> <n|id> <status> \"<why>\"");
  } catch (e) { console.error(e.message); process.exit(1); }
}
module.exports = { validate, load, save, open, dir, fromFindings, carry, coversBase, baseKit, gateChanged, GATE_FILES };
