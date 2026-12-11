// Tests .github/claude-agents/bin/review-record.js in a throwaway repo: a record is keyed by its head commit, validated,
// and a finding's status can be changed with a reason. (merge-gate.js reads these records; it needs GitHub, so it is
// exercised by hand.)
const assert = require("node:assert");
const fs = require("node:fs"), os = require("node:os"), path = require("node:path");
const { execFileSync } = require("node:child_process");
const BIN = path.join(__dirname, "../../.github/claude-agents/bin/review-record.js");
const repo = fs.mkdtempSync(path.join(os.tmpdir(), "record-"));
const git = (...a) => execFileSync("git", ["-c", "user.name=t", "-c", "user.email=t@invalid", "-c", "commit.gpgsign=false", ...a], { cwd: repo, encoding: "utf8" }).trim();
git("init", "-q", "-b", "main"); git("commit", "-q", "--allow-empty", "-m", "a", "--no-verify"); git("commit", "-q", "--allow-empty", "-m", "b", "--no-verify");
const run = (...a) => execFileSync(process.execPath, [BIN, ...a], { cwd: repo, encoding: "utf8", stdio: "pipe" });
const fails = (re, ...a) => assert.throws(() => run(...a), (e) => re.test(e.stderr));
const write = (o) => { const f = path.join(repo, "..", `r-${Math.random()}.json`); fs.writeFileSync(f, JSON.stringify(o)); return f; };

const good = { base: "HEAD~1", head: "HEAD", reviewers: ["bugs", "security"], findings: [
  { reviewer: "security", severity: "high", file: "src/a.js", line: 3, summary: "token logged" },
  { reviewer: "bugs", severity: "low", file: "src/b.js", line: 9, summary: "nit", status: "wont-fix" }] };
assert.match(run("save", write(good)), /2 reviewers, 2 findings, 1 open high/);
const rec = JSON.parse(run("show"));
assert.strictEqual(rec.head, git("rev-parse", "HEAD"), "keyed by the full head commit");
assert.strictEqual(rec.findings[0].status, "open", "a finding with no status is open");
assert.ok(fs.existsSync(path.join(repo, ".git/claude-review", `${rec.head}.json`)), "kept in the git folder, never in the tree");
assert.strictEqual(git("status", "--porcelain"), "", "the record is not a change to the repo");
fails(/No review recorded/, "show", "HEAD~1");

fails(/say why/, "set", "HEAD", "0", "fixed");
fails(/status must be/, "set", "HEAD", "0", "open", "x");
assert.match(run("set", "HEAD", "0", "fixed", "redacted in 1a2b3c"), /now fixed/);
assert.strictEqual(JSON.parse(run("show")).findings[0].note, "redacted in 1a2b3c");

fails(/not a commit here/, "save", write({ ...good, head: "nope" }));
fails(/is not in "reviewers"/, "save", write({ ...good, findings: [{ ...good.findings[0], reviewer: "docs" }] }));
fails(/severity must be/, "save", write({ ...good, findings: [{ ...good.findings[0], severity: "critical" }] }));
fails(/must list the reviewers/, "save", write({ ...good, reviewers: [] }));
// Import from check_findings.py's findings.json: head, reviewers with Coverage, every finding open, broken ones kept.
git("commit", "-q", "--allow-empty", "-m", "c", "--no-verify");
const fj = (head, findings, reviewers = { bugs: { coverage: true }, security: { coverage: true }, docs: { coverage: false } }) =>
  write({ head, tree_unchanged: true, reviewers, findings });
const H = git("rev-parse", "HEAD");
const imp = run("import", fj("HEAD", [
  { id: "H1", reviewer: "security", severity: "high", title: "secret in brief", where: [{ path: "src/a.js", line: 4 }], fields: { "failing case": "x", fix: "y" }, problems: [] },
  { id: "M1", reviewer: "bugs", severity: "medium", title: "no location", where: [], fields: {}, problems: [{ level: "error", msg: "Where has no path:LINE citation" }] },
  { id: "L1", reviewer: "bugs", severity: "low", title: "accepted", where: [{ path: "src/b.js", line: 1 }], fields: {}, problems: [], accepted: { note: "ok" } },
]), "HEAD~1");
assert.match(imp, /bugs, security; 2 findings, 1 open high/, "a reviewer without Coverage did not run; a baseline-accepted finding is left out");
let r = JSON.parse(run("show"));
assert.strictEqual(r.head, H);
assert.match(r.findings[1].note, /Where has no path:LINE/, "a broken finding is kept, with why");
assert.match(run("set", "HEAD", "H1", "false-positive", "the guard at src/a.js:2 strips it"), /now false-positive/, "set by id");
assert.match(run("regrade", "HEAD", "M1", "low", "needs a manual step"), /now low/);
assert.match(JSON.parse(run("show")).findings[1].note, /was medium: needs a manual step/);
fails(/changed during the review/, "import", write({ head: "HEAD", tree_unchanged: false, reviewers: {}, findings: [] }), "HEAD~1");

// A follow-up review carries the earlier record: same base, union of reviewers, earlier findings with their statuses.
git("commit", "-q", "--allow-empty", "-m", "d", "--no-verify");
const out2 = run("import", fj("HEAD", [{ id: "H1", reviewer: "docs", severity: "high", title: "new", where: [{ path: "x", line: 1 }], fields: {}, problems: [] }], { docs: { coverage: true } }), "HEAD~1", "--carry", "HEAD~1");
assert.match(out2, /bugs, security, docs; 3 findings, 1 open high/);
r = JSON.parse(run("show"));
assert.strictEqual(r.base, git("rev-parse", "HEAD~2"), "the base stays the original change's base");
assert.strictEqual(r.follows, H);
assert.deepStrictEqual(r.findings.map((f) => [f.id, f.status]), [["H1", "false-positive"], ["M1", "open"], ["H1'", "open"]], "ids stay unique");
fails(/is not an ancestor/, "import", fj("HEAD~2", []), "HEAD~3", "--carry", "HEAD~1");
fails(/no review recorded/, "import", fj("HEAD", []), "HEAD~1", "--carry", "HEAD~3");
// An explicit reviewer list is used as given, with or without --carry.
git("commit", "-q", "--allow-empty", "-m", "e", "--no-verify");
const listed = (...extra) => { run("import", fj("HEAD", []), "HEAD~1", ...extra); return JSON.parse(run("show")).reviewers; };
assert.deepStrictEqual(listed("security"), ["security"], "the list is kept when there is no --carry");
// "infra" is in neither the earlier record nor the Coverage, so only a kept list puts it there.
assert.deepStrictEqual(listed("--carry", "HEAD~1", "infra"), ["bugs", "security", "docs", "infra"], "and after --carry");
assert.deepStrictEqual(listed("infra", "--carry", "HEAD~1"), ["bugs", "security", "docs", "infra"], "and before --carry");
// The gate's base check: a record covers the PR only if its base is the PR's merge-base or earlier.
process.chdir(repo);
const R = require(BIN), at = (ref) => git("rev-parse", ref), tip = at("HEAD");
assert.strictEqual(R.coversBase({ base: at("HEAD~3"), head: tip }, at("HEAD~3"), tip), null, "base at the merge-base");
assert.strictEqual(R.coversBase({ base: at("HEAD~4"), head: tip }, at("HEAD~3"), tip), null, "base before it");
assert.match(R.coversBase({ base: at("HEAD~1"), head: tip }, at("HEAD~3"), tip), /not the whole PR/, "a review of the last commit only");
assert.match(R.coversBase({ base: at("HEAD~3"), head: tip }, "0".repeat(40), tip), /fetch/, "base commit not here");
// The base branch moved on after the PR branched (the usual case): its tip is not the merge-base.
const forkAt = at("HEAD~3");
git("checkout", "-q", "-b", "side", forkAt); git("commit", "-q", "--allow-empty", "-m", "main moved", "--no-verify");
const movedTip = at("HEAD"); git("checkout", "-q", "main");
assert.strictEqual(R.coversBase({ base: forkAt, head: tip }, movedTip, tip), null, "base at the merge-base, base branch moved on");
assert.match(R.coversBase({ base: at("HEAD~2"), head: tip }, movedTip, tip), /not the whole PR/, "later than the merge-base, base branch moved on");
assert.match(R.coversBase({ base: movedTip, head: tip }, movedTip, tip), /not the whole PR/, "a base on the base branch past the fork is not the merge-base");

// The gate reads the kit from the PR's base: config.json and the reviewer files as they were, and it notices when its
// own scripts differ from the base.
{
  const kit = path.join(repo, ".github/claude-agents");
  fs.mkdirSync(path.join(kit, "bin"), { recursive: true });
  fs.writeFileSync(path.join(kit, "config.json"), JSON.stringify({ required_checks: ["lint-and-test"] }));
  fs.writeFileSync(path.join(kit, "security.md"), "---\nname: security\n---\nSecurity.\n");
  for (const f of R.GATE_FILES) fs.writeFileSync(path.join(kit, f), `// ${f} v1\n`);
  git("add", "-A"); git("commit", "-q", "-m", "kit", "--no-verify");
  const base = at("HEAD");
  fs.writeFileSync(path.join(kit, "config.json"), JSON.stringify({ required_checks: [] }));
  fs.rmSync(path.join(kit, "security.md"));
  fs.writeFileSync(path.join(kit, "bin/merge-gate.js"), "// weakened\n");
  git("add", "-A"); git("commit", "-q", "-m", "weaken the kit", "--no-verify");
  const old = R.baseKit(base);
  assert.deepStrictEqual(JSON.parse(fs.readFileSync(path.join(old, "config.json"), "utf8")).required_checks, ["lint-and-test"], "config from the base");
  assert.ok(fs.existsSync(path.join(old, "security.md")), "a reviewer the PR deleted is still read");
  assert.deepStrictEqual(R.gateChanged(base, kit), ["bin/merge-gate.js"], "the changed gate script is named");
  assert.deepStrictEqual(R.gateChanged(base, old), [], "the base's own gate is unchanged");
  process.env.AGENTS_KIT_DIR = old;
  delete require.cache[require.resolve("../../.github/claude-agents/bin/agents.js")];
  const A = require("../../.github/claude-agents/bin/agents.js");
  assert.deepStrictEqual(A.all().map((a) => a.name), ["security"], "agents.js reads the reviewers from AGENTS_KIT_DIR");
  delete process.env.AGENTS_KIT_DIR;
}

// Ids stay unique over several follow-ups: a third H1 becomes H1''.
{
  const r2 = fs.mkdtempSync(path.join(os.tmpdir(), "record-ids-"));
  const g2 = (...a) => execFileSync("git", ["-c", "user.name=t", "-c", "user.email=t@invalid", "-c", "commit.gpgsign=false", ...a], { cwd: r2, encoding: "utf8" }).trim();
  const run2 = (...a) => execFileSync(process.execPath, [BIN, ...a], { cwd: r2, encoding: "utf8", stdio: "pipe" });
  const one = (title) => write({ head: "HEAD", tree_unchanged: true, reviewers: { docs: { coverage: true } },
    findings: [{ id: "H1", reviewer: "docs", severity: "low", title, where: [{ path: "x", line: 1 }], fields: {}, problems: [] }] });
  g2("init", "-q", "-b", "main");
  for (const m of ["a", "b"]) g2("commit", "-q", "--allow-empty", "-m", m, "--no-verify");
  run2("import", one("first"), "HEAD~1");
  g2("commit", "-q", "--allow-empty", "-m", "c", "--no-verify");
  run2("import", one("second"), "HEAD~1", "--carry", "HEAD~1");
  g2("commit", "-q", "--allow-empty", "-m", "d", "--no-verify");
  run2("import", one("third"), "HEAD~1", "--carry", "HEAD~1");
  const ids = JSON.parse(run2("show")).findings.map((f) => f.id);
  assert.deepStrictEqual(ids, ["H1", "H1'", "H1''"], "each carried clash gets one more prime");
}
console.log("review tests passed");
