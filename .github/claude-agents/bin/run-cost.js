#!/usr/bin/env node
// Prints one Markdown line with what a Claude run cost, from the action's execution file (its list of messages; the last
// "result" message carries total_cost_usd, num_turns and duration_ms). Never fails the job: a missing file says so.
//   node .github/claude-agents/bin/run-cost.js <agent> <execution_file>
const fs = require("node:fs");
const [agent, file] = process.argv.slice(2);
function line() {
  if (!file || !fs.existsSync(file)) return `- ${agent}: no run report (the run did not start or did not finish)`;
  let msgs;
  try { msgs = JSON.parse(fs.readFileSync(file, "utf8")); } catch { return `- ${agent}: run report could not be read`; }
  const r = [...(Array.isArray(msgs) ? msgs : [])].reverse().find((m) => m && m.type === "result");
  if (!r) return `- ${agent}: no result in the run report`;
  const cost = typeof r.total_cost_usd === "number" ? `$${r.total_cost_usd.toFixed(2)}` : "cost unknown";
  const mins = typeof r.duration_ms === "number" ? `${(r.duration_ms / 60000).toFixed(1)} min` : "";
  return `- ${agent}: ${cost}, ${r.num_turns ?? "?"} turns${mins ? `, ${mins}` : ""}${r.subtype && r.subtype !== "success" ? ` (${r.subtype})` : ""}`;
}
console.log(line());
