// Checks for frontend/js/lib/observe-strip.js (the Observe metrics strip as data).
//
// Every card names the source of its number, n8n or traces, and its title says
// where the number came from and why n8n was not used. A null number shows as
// "n/a", never 0. Exits non-zero on any violation.

import { fileURLToPath, pathToFileURL } from 'node:url';
import { dirname, join } from 'node:path';

const here = dirname(fileURLToPath(import.meta.url));
const lib = join(here, '..', '..', 'frontend', 'js', 'lib', 'observe-strip.js');
const { stripCards } = await import(pathToFileURL(lib).href);

let failures = 0;
function ok(cond, label) {
  if (!cond) { failures++; console.error(`FAIL ${label}`); }
}
function eq(actual, expected, label) {
  ok(JSON.stringify(actual) === JSON.stringify(expected),
    `${label}\n  expected ${JSON.stringify(expected)}\n  actual   ${JSON.stringify(actual)}`);
}
const byKey = (cards) => Object.fromEntries(cards.map((c) => [c.key, c]));

const KEYS = ['executions', 'error_rate', 'silent_failures', 'avg_ms', 'p50_ms', 'p95_ms', 'spend_usd'];
const tracesOnly = Object.fromEntries(
  ['executions', 'errors', 'error_rate', 'throughput_per_hr', 'avg_ms', 'p50_ms', 'p95_ms',
    'silent_failures', 'silent_rate', 'spend_usd'].map((k) => [k, 'traces']));

// ── 1. n8n has the totals and the histogram ─────────────────────────────────
const full = byKey(stripCards({
  window_hours: 24,
  executions: 40, errors: 4, error_rate: 0.1, throughput_per_hr: 1.67, avg_ms: 812.4,
  p50_ms: 420, p95_ms: 1000, silent_failures: 1, silent_rate: 0.3333, spend_usd: 0.1234,
  sources: { ...tracesOnly, executions: 'n8n', errors: 'n8n', error_rate: 'n8n', throughput_per_hr: 'n8n',
    avg_ms: 'n8n', p50_ms: 'n8n', p95_ms: 'n8n' },
  n8n: { insights: { available: true }, duration: { available: true, count: 100, since: '2026-11-18T08:26:40Z' } },
  traces: { executions: 3, errors: 1, error_rate: 0.3333, p50_ms: 500, p95_ms: 500, avg_ms: 500 },
}));
eq(Object.keys(full), KEYS, 'seven cards in order');
eq(KEYS.map((k) => full[k].source), ['n8n', 'n8n', 'traces', 'n8n', 'n8n', 'n8n', 'traces'], 'source per card');
eq([full.executions.value, full.executions.sub], ['40', '1.67/hr'], 'executions card');
eq([full.error_rate.value, full.error_rate.sub, full.error_rate.tone], ['10.0%', '4 failed', 'error'], 'error card');
eq([full.avg_ms.value, full.p50_ms.value, full.p95_ms.value], ['812.4 ms', '420 ms', '1000 ms'], 'run time cards');
eq(full.spend_usd.value, '$0.1234', 'spend card');
ok(full.executions.title.startsWith('From n8n Insights, last 24 h.'), 'totals say n8n Insights');
ok(full.executions.title.includes('traces for 3 executions'), 'totals say how many traces Observe holds');
ok(full.p95_ms.title.includes('n8n /metrics duration histogram') && full.p95_ms.title.includes('all 100 runs since n8n started')
  && full.p95_ms.title.includes('not the last 24 h'), 'histogram title says its basis');
ok(full.p95_ms.title.includes('From traces, last 24 h: 500 ms.'), 'histogram title keeps the span-derived value');
ok(full.p95_ms.sub.includes('since n8n start'), 'histogram basis is on the card, not only in the title');
ok(full.silent_failures.title.includes('n8n does not report this'), 'silent failures are traces only');
eq(full.silent_failures.tone, 'warning', 'silent tone');

// ── 2. n8n unavailable: span-derived, labelled, with the reason ─────────────
const fallback = byKey(stripCards({
  window_hours: 24,
  executions: 3, errors: 1, error_rate: 0.3333, throughput_per_hr: 0.13, avg_ms: 500,
  p50_ms: 500, p95_ms: 500, silent_failures: 0, silent_rate: 0, spend_usd: 2.5,
  sources: tracesOnly,
  n8n: {
    insights: { available: false, reason: 'The API key cannot read insights (HTTP 403).' },
    duration: { available: false, reason: 'metrics not enabled (N8N_METRICS=true on the main)' },
  },
  traces: {},
}));
ok(KEYS.every((k) => fallback[k].source === 'traces'), 'every card says traces');
eq(fallback.executions.title,
  'From Observe traces, last 24 h. n8n Insights not used: The API key cannot read insights (HTTP 403).',
  'totals carry the Insights reason');
eq(fallback.p50_ms.title,
  'From Observe traces, last 24 h. n8n /metrics not used: metrics not enabled (N8N_METRICS=true on the main).',
  'latency carries the /metrics reason');
eq([fallback.p50_ms.sub, fallback.p95_ms.sub], ['median run', 'slow tail'], 'span latency keeps its plain sub-label');
eq(fallback.spend_usd.value, '$2.50', 'spend above one dollar has two decimals');

// ── 3. Null stays null ──────────────────────────────────────────────────────
const empty = byKey(stripCards({
  window_hours: 24, executions: 0, errors: 0, error_rate: null, throughput_per_hr: 0, avg_ms: null,
  p50_ms: null, p95_ms: null, silent_failures: 0, silent_rate: null, spend_usd: 0,
}));
eq([empty.error_rate.value, empty.avg_ms.value, empty.p50_ms.value, empty.p95_ms.value],
  ['n/a', 'n/a', 'n/a', 'n/a'], 'a null number is n/a');
eq([empty.executions.value, empty.silent_failures.value], ['0', '0'], 'a true zero stays 0');
eq(empty.error_rate.tone, '', 'no tone without a rate');
ok(KEYS.every((k) => empty[k].source === 'traces'), 'an old response without sources reads as traces');

if (failures) process.exit(1);
console.log('observe strip: ok');
