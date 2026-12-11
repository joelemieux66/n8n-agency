#!/usr/bin/env node
// Checks the review kit in this repo: config.json, every agent file in every mode it runs in, and that each planted
// bug in bench/ names reviewers that exist and still applies to the code (alone and together, as the benchmark
// applies them). Run from the repo root: node .github/claude-agents/bin/check.js. Exit 1 with the reason on failure.
const fs = require("node:fs");
const path = require("node:path");
const { execFileSync } = require("node:child_process");
const KIT = path.join(__dirname, "..");
const fail = (m) => { console.error(`claude-agents check failed: ${m}`); process.exit(1); };

let A;
try { A = require("./agents.js"); } catch (e) { fail(e.message); }
const C = A.CONFIG;
if (typeof C.product !== "string" || C.product.length < 10) fail('config.json: "product" must say what the repo is');
for (const k of ["required_checks", "scan_tools", "bench_hide"]) if (C[k] != null && !(Array.isArray(C[k]) && C[k].every((x) => typeof x === "string"))) fail(`config.json: "${k}" must be a list of strings`);
for (const t of C.scan_tools || []) if (!/^Bash\([^()]+\)$/.test(t)) fail(`config.json: scan tool ${t} must be Bash(<command>)`);

let agents;
try { agents = A.all(); for (const a of agents) for (const m of a.modes) A.prompt(a.name, m), A.args(a.name, m); } catch (e) { fail(e.message); }
if (!agents.length) fail("no agent files");
const names = new Set(agents.map((a) => a.name));
if (names.size !== agents.length) fail("two agent files share a name");

const casesFile = path.join(KIT, "bench", "cases.json");
let n = 0;
if (fs.existsSync(casesFile)) {
  const { cases } = JSON.parse(fs.readFileSync(casesFile, "utf8"));
  const patch = (id) => path.join(KIT, "bench", "cases", `${id}.patch`);
  const bench = new Set(agents.filter((a) => a.modes.includes("bench")).map((a) => a.name));
  for (const c of cases || []) {
    if (!/^[a-z0-9-]+$/.test(c.id || "")) fail(`bench case id ${c.id} must be lowercase letters, digits and dashes`);
    if (!fs.existsSync(patch(c.id))) fail(`bench case ${c.id} has no patch`);
    for (const a of c.agents || []) if (!bench.has(a)) fail(`bench case ${c.id} expects ${a}, which is not a reviewer that runs in bench mode`);
    try { execFileSync("git", ["apply", "--check", patch(c.id)], { stdio: "pipe" }); } catch (e) { fail(`bench case ${c.id} no longer applies to the code: update its patch\n${e.stderr}`); }
  }
  if ((cases || []).length > 1) try { execFileSync("git", ["apply", "--check", ...cases.map((c) => patch(c.id))], { stdio: "pipe" }); } catch (e) { fail(`the bench cases do not apply together\n${e.stderr}`); }
  n = (cases || []).length;
}
console.log(`claude-agents OK: ${agents.length} reviewers, ${n} bench cases`);
