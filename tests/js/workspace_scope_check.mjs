// Behavioral checks for the workspace scope in frontend/js/api.js.
//
// The scope rides on every request as a header the browser remembers. Two
// properties matter, and both are invisible from the Python side:
//
//   1. Every request carries the stored scope, so a view cannot accidentally
//      read fleet-wide data while the operator is inside a workspace.
//   2. A stored scope that no longer exists (deleted in another tab, or on
//      another machine) must not brick the dashboard. The client falls back to
//      fleet-wide once and retries, rather than 400-ing every request forever.
//
// Exits non-zero (failing the pytest wrapper) on any violation.

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const here = dirname(fileURLToPath(import.meta.url));
const apiPath = join(here, '..', '..', 'frontend', 'js', 'api.js');

// Load the module without a bundler: strip the export keywords so the functions
// land in the evaluated scope, and stop before the WebSocket half (it reaches
// for globals this harness has no reason to fake).
const src = readFileSync(apiPath, 'utf8')
  .split('// ── WebSocket')[0]
  .replace(/export\s+(async\s+)?function/g, '$1function')
  .replace(/export\s+const/g, 'const');

const store = new Map();
const localStorage = {
  getItem: (k) => (store.has(k) ? store.get(k) : null),
  setItem: (k, v) => store.set(k, String(v)),
};

const calls = [];
let nextResponses = [];

function response({ status = 200, body = {} }) {
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: { get: () => null },
    json: async () => body,
    clone() { return this; },
  };
}

const fetchImpl = async (url, options) => {
  calls.push({ url, headers: options.headers });
  return nextResponses.length > 1 ? response(nextResponses.shift()) : response(nextResponses[0]);
};

// The read cache half of api.js listens for tab visibility and runs a label timer.
const document = { hidden: false, addEventListener: () => {} };

const factory = new Function(
  'fetch', 'localStorage', 'document', 'setInterval',
  src + '\n;return { api, getWorkspace, setWorkspace, setScopeIds, inScope };',
);
const { api, getWorkspace, setWorkspace, setScopeIds, inScope } = factory(fetchImpl, localStorage, document, () => 0);

const failures = [];
const check = (name, ok) => { if (!ok) failures.push(name); };

// 1. Default scope is fleet-wide and still sends the header.
nextResponses = [{ body: { ok: true } }];
await api('/api/errors');
check('default scope is all', getWorkspace() === 'all');
check('header sent by default', calls[0].headers['X-AGD-Workspace'] === 'all');

// 2. A chosen scope rides on every request and survives in storage.
setWorkspace('ws_acme');
calls.length = 0;
nextResponses = [{ body: { ok: true } }];
await api('/api/errors');
check('chosen scope is sent', calls[0].headers['X-AGD-Workspace'] === 'ws_acme');
check('scope persisted', store.get('agd_workspace') === 'ws_acme');

// 3. A scope that no longer exists falls back to fleet-wide once, and retries.
calls.length = 0;
nextResponses = [
  { status: 400, body: { detail: "Unknown workspace 'ws_acme'" } },
  { body: { ok: true } },
];
const recovered = await api('/api/errors');
check('retried after the unknown scope', calls.length === 2);
check('retry was fleet-wide', calls[1].headers['X-AGD-Workspace'] === 'all');
check('stored scope was reset', getWorkspace() === 'all');
check('caller got the retry result', recovered.ok === true);

// 4. An unrelated 400 is still an error, not an infinite retry.
setWorkspace('ws_acme');
calls.length = 0;
nextResponses = [{ status: 400, body: { detail: 'Bad request' } }];
let threw = false;
try { await api('/api/errors'); } catch { threw = true; }
check('unrelated 400 still raises', threw);
check('unrelated 400 does not retry', calls.length === 1);
check('unrelated 400 keeps the scope', getWorkspace() === 'ws_acme');

// 5. Live-event filtering: null means fleet-wide, a set filters.
setScopeIds(null);
check('fleet-wide accepts any instance', inScope('n8n-b'));
setScopeIds(['n8n-a']);
check('in-scope instance accepted', inScope('n8n-a'));
check('out-of-scope instance dropped', !inScope('n8n-b'));
check('event without an instance is kept', inScope(''));

if (failures.length) {
  console.error('workspace scope checks failed:\n  ' + failures.join('\n  '));
  process.exit(1);
}
console.log('workspace scope checks passed');
