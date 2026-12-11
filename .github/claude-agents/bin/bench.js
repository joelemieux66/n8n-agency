#!/usr/bin/env node
// Plants the bugs in bench/cases into a copy of this repo, for scoring the reviewers blind.
//   node .github/claude-agents/bin/bench.js plant <empty-dir>
//   node .github/claude-agents/bin/bench.js refresh      rewrite every case's patch against the code at HEAD
//   node .github/claude-agents/bin/bench.js offsets      list cases that apply only with an offset (exit 1 if any)
// The scorer reads each case's changed lines from its patch, so a patch that applies only with an offset (the code
// above it moved) scores a correct finding as a miss: refresh then.
// The copy is the committed tree at HEAD, without .github/claude-agents (the reviewer files, the cases, this script)
// and without the files config.json lists under bench_hide, with a fresh history of two commits: "base", then
// "change" with every case applied. So nothing in the copy names the planted bugs. Review it in diff mode with
// BASE=HEAD~1, one findings file per reviewer, then: node .github/claude-agents/bin/bench-score.js <findings-dir>.
const fs = require("node:fs");
const path = require("node:path");
const { execFileSync } = require("node:child_process");
const KIT = path.join(__dirname, "..");

function plant(out) {
  const root = execFileSync("git", ["rev-parse", "--show-toplevel"], { encoding: "utf8" }).trim();
  const { cases } = JSON.parse(fs.readFileSync(path.join(KIT, "bench", "cases.json"), "utf8"));
  if (!cases?.length) throw new Error("No bench cases yet: add one (see bench/README.md).");
  fs.mkdirSync(out, { recursive: true });
  if (fs.readdirSync(out).length) throw new Error(`${out} is not empty`);
  const tar = path.join(out, "..", `.bench-${process.pid}.tar`);
  execFileSync("git", ["archive", "--format=tar", "-o", tar, "HEAD"], { cwd: root });
  execFileSync("tar", ["-xf", tar, "-C", out]); fs.rmSync(tar);
  const cfg = JSON.parse(fs.readFileSync(path.join(KIT, "config.json"), "utf8"));
  for (const f of [path.relative(root, KIT), ...(cfg.bench_hide || [])]) fs.rmSync(path.join(out, f), { recursive: true, force: true });
  const g = (...a) => execFileSync("git", ["-c", "user.name=bench", "-c", "user.email=bench@invalid", "-c", "commit.gpgsign=false", ...a], { cwd: out, stdio: "pipe" });
  g("init", "-q", "-b", "main"); g("add", "-A"); g("commit", "-qm", "base", "--no-verify");
  g("apply", ...cases.map((c) => path.join(KIT, "bench", "cases", `${c.id}.patch`)));
  g("commit", "-qam", "change", "--no-verify");
  return { dir: out, cases: cases.length, reviewers: [...new Set(cases.flatMap((c) => c.agents))].sort() };
}

const caseFiles = () => JSON.parse(fs.readFileSync(path.join(KIT, "bench", "cases.json"), "utf8")).cases.map((c) => ({ id: c.id, file: path.join(KIT, "bench", "cases", `${c.id}.patch`) }));
const root = () => execFileSync("git", ["rev-parse", "--show-toplevel"], { encoding: "utf8" }).trim();

// Cases whose hunks land somewhere other than the line the patch names.
function offsets() {
  const out = [];
  for (const c of caseFiles()) {
    const r = require("node:child_process").spawnSync("git", ["apply", "--check", "-v", c.file], { cwd: root(), encoding: "utf8" });
    if (r.status !== 0) out.push({ id: c.id, problem: "does not apply" });
    else if (/offset -?\d+ line/.test(r.stderr + r.stdout)) out.push({ id: c.id, problem: "applies only with an offset" });
  }
  return out;
}

// Re-cut each patch from the committed code at HEAD, so its line numbers are exact again.
function refresh() {
  const done = [];
  for (const c of caseFiles()) {
    const tmp = fs.mkdtempSync(path.join(require("node:os").tmpdir(), "refresh-"));
    execFileSync("git", ["worktree", "add", "-q", "--detach", tmp, "HEAD"], { cwd: root(), stdio: "pipe" });
    try {
      execFileSync("git", ["apply", c.file], { cwd: tmp, stdio: "pipe" });
      fs.writeFileSync(c.file, execFileSync("git", ["diff"], { cwd: tmp, encoding: "utf8" }));
      done.push(c.id);
    } finally { execFileSync("git", ["worktree", "remove", "--force", tmp], { cwd: root(), stdio: "pipe" }); }
  }
  return done;
}

if (require.main === module) {
  const [cmd, dir] = process.argv.slice(2);
  try {
    if (cmd === "refresh") { console.log(`Refreshed ${refresh().length} case patches against HEAD.`); }
    else if (cmd === "offsets") { const o = offsets(); for (const x of o) console.log(`${x.id}: ${x.problem}`); if (o.length) process.exit(1); console.log("Every case applies at its exact lines."); }
    else if (cmd === "plant" && dir) {
      const r = plant(path.resolve(dir));
      console.log(`Planted ${r.cases} cases in ${r.dir}. Reviewers with expected catches: ${r.reviewers.join(", ")}.`);
    } else throw new Error("usage: bench.js plant <empty-dir> | refresh | offsets");
  } catch (e) { console.error(e.message); process.exit(1); }
}
module.exports = { plant, refresh, offsets };
