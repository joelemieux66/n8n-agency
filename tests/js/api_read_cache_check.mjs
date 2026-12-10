// Behavioral checks for the browser read cache in frontend/js/api.js.
//
// Three properties, none visible from the Python side:
//
//   1. The error sync that runs on every Dashboard and Errors visit drops the
//      cached errors and insights reads only when it stored something (or failed).
//   2. Answers are kept in request order: a slow, older load that lands after a
//      forced Refresh neither replaces the Refresh result nor reaches its caller.
//   3. The subscriber table stays bounded when a view asks for many distinct
//      paths (one per Workflows search string).
//
// Exits non-zero (failing the pytest wrapper) on any violation.

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const here = dirname(fileURLToPath(import.meta.url));
const src = readFileSync(join(here, '..', '..', 'frontend', 'js', 'api.js'), 'utf8')
  .split('// ── WebSocket')[0]
  .replace(/export\s+(async\s+)?function/g, '$1function')
  .replace(/export\s+const/g, 'const');

const localStorage = { getItem: () => null, setItem: () => {} };
const document = { hidden: false, addEventListener: () => {} };

// Every fetch waits until the test answers it.
const pending = [];
const fetchImpl = (url, options) => new Promise((resolve, reject) => {
  pending.push({ url, options, resolve, reject });
});
const answer = (call, body, status = 200) => call.resolve({
  ok: status >= 200 && status < 300,
  status,
  headers: { get: () => null },
  json: async () => body,
  clone() { return this; },
});
const settle = () => new Promise(r => setTimeout(r, 0));

const factory = new Function(
  'fetch', 'localStorage', 'document', 'setInterval',
  src + '\n;return { get, post, cachedGet, _cache, _subs, MAX_SUBS };',
);
const { get, post, cachedGet, _cache, _subs, MAX_SUBS } = factory(fetchImpl, localStorage, document, () => 0);

const failures = [];
const check = (name, ok) => { if (!ok) failures.push(name); };

// Answer the one fetch a call starts.
async function load(promise, body) {
  await settle();
  answer(pending.pop(), body);
  return promise;
}

// 1. The error sync keeps cached reads unless something changed.
const ERRORS = '/api/errors?limit=100&range=24h';
const INSIGHTS = '/api/insights?range=24h';
const WORKFLOWS = '/api/n8n/workflows?limit=250';
await load(cachedGet(ERRORS), { errors: [1] });
await load(cachedGet(INSIGHTS), { n: 1 });
await load(cachedGet(WORKFLOWS), { workflows: [] });

await load(post('/api/errors/sync'), { synced: 0, skipped: 3 });
check('a sync that stored nothing keeps the errors read', (await cachedGet(ERRORS)).errors.length === 1);
check('a sync that stored nothing keeps the insights read', (await cachedGet(INSIGHTS)).n === 1);
check('a sync that stored nothing asks the server for nothing', pending.length === 0);

await load(post('/api/errors/sync'), { synced: 2, skipped: 1 });
check('a sync that stored errors drops the errors read', ![..._cache.keys()].some(k => k.includes('/api/errors')));
check('a sync that stored errors drops the insights read', ![..._cache.keys()].some(k => k.includes('/api/insights')));
check('a sync never drops unrelated reads', [..._cache.keys()].some(k => k.includes('/api/n8n/workflows')));

await load(cachedGet(ERRORS), { errors: [1, 2, 3] });
const failed = post('/api/errors/sync').catch(e => e);
await settle();
answer(pending.pop(), { detail: 'n8n unreachable' }, 502);
check('a failed sync still raises', (await failed) instanceof Error);
check('a failed sync drops the errors read', ![..._cache.keys()].some(k => k.includes('/api/errors')));

// 2. The newest request wins.
const FLEET = '/api/n8n/fleet/health';
const slow = cachedGet(FLEET);                    // first load, slow
await settle();
const refresh = cachedGet(FLEET, { force: true }); // the operator clicks Refresh
await settle();
check('a forced refresh starts its own request', pending.length === 2);
check('a forced refresh bypasses the server cache', pending[1].options.headers['Cache-Control'] === 'no-cache');
answer(pending[1], { v: 'refresh' });
check('the refresh caller gets the refresh answer', (await refresh).v === 'refresh');
answer(pending[0], { v: 'older' });
check('the older caller gets the newer answer', (await slow).v === 'refresh');
check('the older answer is not kept', (await cachedGet(FLEET)).v === 'refresh');
pending.length = 0;

// In order, each answer is kept as it lands.
const first = cachedGet('/api/status');
await settle();
const second = cachedGet('/api/status', { force: true });
await settle();
answer(pending[0], { v: 1 });
check('an answer with nothing newer is returned as is', (await first).v === 1);
answer(pending[1], { v: 2 });
check('the later answer replaces it', (await second).v === 2 && (await cachedGet('/api/status')).v === 2);
pending.length = 0;

// A plain get keeps nothing, so it has nothing newer to defer to.
const plain = get('/api/secrets');
await settle();
answer(pending.pop(), { v: 'plain' });
check('a plain get returns its own answer', (await plain).v === 'plain');
check('a plain get keeps nothing', ![..._cache.keys()].some(k => k.includes('/api/secrets')));

// 3. Subscribers stay bounded.
_subs.clear();
let alive = true;
const opts = { onUpdate: () => {}, live: () => alive };
for (let i = 0; i < MAX_SUBS * 3; i += 1) {
  await load(cachedGet(`/api/n8n/workflows?name_contains=q${i}&active_only=false&limit=250`, opts), { workflows: [] });
}
check('subscribers are capped', _subs.size === MAX_SUBS);
check('the newest subscriber is kept', [..._subs.keys()].pop().includes(`q${MAX_SUBS * 3 - 1}&`));
check('the oldest subscriber is gone', ![..._subs.keys()].some(k => k.includes('name_contains=q0&')));

alive = false;  // the view was left
await load(cachedGet('/api/n8n/executions?limit=50', { onUpdate: () => {}, live: () => true }), { executions: [] });
check('subscribers of a view that is gone are dropped', _subs.size === 1);

if (failures.length) {
  console.error('api read cache checks failed:\n  ' + failures.join('\n  '));
  process.exit(1);
}
console.log('ok');
