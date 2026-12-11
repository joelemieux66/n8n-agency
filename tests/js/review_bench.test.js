// Tests the reviewer benchmark: every planted bug still applies, the planted copy hides the answers, the scorer counts.
const assert = require("node:assert");
const fs = require("node:fs"), os = require("node:os"), path = require("node:path");
const { execFileSync } = require("node:child_process");
const KIT = path.join(__dirname, "../../.github/claude-agents");
const { spans, score } = require(path.join(KIT, "bin/bench-score.js"));
const { plant } = require(path.join(KIT, "bin/bench.js"));
const ROOT = path.join(__dirname, "../..");

const { cases } = require(path.join(KIT, "bench/cases.json"));
const reviewers = new Set(require(path.join(KIT, "bin/agents.js")).all().filter((a) => a.modes.includes("diff")).map((a) => a.name));
const patch = (id) => path.join(KIT, "bench/cases", `${id}.patch`);
for (const c of cases) {
  assert.ok(fs.existsSync(patch(c.id)), `${c.id}: has a patch`);
  // A change to the code can stop a case from applying: then the case must be updated, or the benchmark silently loses it.
  execFileSync("git", ["apply", "--check", patch(c.id)], { cwd: ROOT });
  assert.ok(spans(fs.readFileSync(patch(c.id), "utf8")).length, `${c.id}: changes some lines`);
  for (const a of c.agents) assert.ok(reviewers.has(a), `${c.id}: expects a reviewer that runs on a diff (${a})`);
}
execFileSync("git", ["apply", "--check", ...cases.map((c) => patch(c.id))], { cwd: ROOT });
// The scorer reads lines from the patches, so they must land exactly where they say (else: bench.js refresh).
assert.deepStrictEqual(require(path.join(KIT, "bin/bench.js")).offsets(), [], "every case applies at its exact lines: run node .github/claude-agents/bin/bench.js refresh");

// The planted copy: two commits, the cases in the second, and nothing that names them.
const out = path.join(fs.mkdtempSync(path.join(os.tmpdir(), "plant-")), "repo");
const r = plant(out);
assert.strictEqual(r.cases, cases.length);
const log = execFileSync("git", ["log", "--format=%s"], { cwd: out, encoding: "utf8" }).trim().split("\n");
assert.deepStrictEqual(log, ["change", "base"]);
assert.ok(!fs.existsSync(path.join(out, ".github/claude-agents")), "the reviewer files and cases are not in the copy");
for (const f of require(path.join(KIT, "config.json")).bench_hide) assert.ok(!fs.existsSync(path.join(out, f)), `${f} is hidden`);
let hits = "";
try { hits = execFileSync("git", ["grep", "-l", "-i", "-E", cases.map((c) => c.id).join("|")], { cwd: out, encoding: "utf8", stdio: ["ignore", "pipe", "ignore"] }).trim(); }
catch (e) { if (e.status !== 1) throw e; } // git grep exits 1 when nothing matches
assert.strictEqual(hits, "", "no file in the copy names a case");

// The scorer: a finding within 3 lines of a planted change counts, on the right file only; junk is reported, not scored.
const dir = fs.mkdtempSync(path.join(os.tmpdir(), "bench-"));
const zip = spans(fs.readFileSync(patch("fleet-health-crashed"), "utf8"))[0];
fs.writeFileSync(path.join(dir, "bugs.json"), JSON.stringify([
  { file: zip.file, line: zip.to + 3, severity: "high", summary: "crashed runs not counted" },
  { file: zip.file, line: zip.to + 40, severity: "low", summary: "elsewhere" },
  { file: "backend/other.py", line: zip.from, severity: "low", summary: "wrong file" },
  null,
]));
fs.writeFileSync(path.join(dir, "docs.json"), "not json");
const { rows, text } = score(dir);
const sec = rows.find((x) => x.a === "bugs");
assert.deepStrictEqual([sec.caught.map((c) => c.id), sec.total, sec.onCase, sec.other.length], [["fleet-health-crashed"], 3, 1, 2], "a null finding is skipped");
assert.ok(rows.find((x) => x.a === "docs").error, "a broken findings file is reported, not scored as zero");
assert.match(text, /\| bugs \| 1\/\d+/);
console.log("bench tests passed");
