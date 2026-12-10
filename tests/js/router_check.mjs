// Behavioral checks for frontend/js/router.js (path routing, pure functions).
//
// Every URL the app writes must parse back to the same view and options, old
// `#view` links must map to their path, and one-shot actions must never reach
// the URL (a refresh would re-run them). Exits non-zero on any violation.

import { fileURLToPath, pathToFileURL } from 'node:url';
import { dirname, join } from 'node:path';

const here = dirname(fileURLToPath(import.meta.url));
const router = await import(pathToFileURL(join(here, '..', '..', 'frontend', 'js', 'router.js')).href);
const { toUrl, parse, fromHash, isAppPath } = router;

let failures = 0;
function eq(actual, expected, label) {
  const a = JSON.stringify(actual);
  const e = JSON.stringify(expected);
  if (a !== e) { failures++; console.error(`FAIL ${label}\n  expected ${e}\n  actual   ${a}`); }
}
function parseUrl(url) {
  const u = new URL(url, 'http://x');
  return parse(u.pathname, u.search);
}

// URL for a view, and the round trip back.
const cases = [
  ['dashboard', null, '/dashboard', { view: 'dashboard', opts: null }],
  ['dashboard', { dashboardId: 'main' }, '/dashboard', { view: 'dashboard', opts: null }],
  ['dashboard', { dashboardId: 'dash-1' }, '/dashboard/dash-1', { view: 'dashboard', opts: { dashboardId: 'dash-1' } }],
  ['fleet', null, '/fleet', { view: 'fleet', opts: null }],
  ['errors', null, '/errors', { view: 'errors', opts: null }],
  ['workflows', null, '/workflows', { view: 'workflows', opts: null }],
  ['workflows', { filter: 'active' }, '/workflows', { view: 'workflows', opts: null }],
  ['workflows', { filter: 'all' }, '/workflows?filter=all', { view: 'workflows', opts: { filter: 'all' } }],
  ['workflows', { selectId: 'a b/c' }, '/workflows/a%20b%2Fc', { view: 'workflows', opts: { selectId: 'a b/c' } }],
  ['observe', { workflowId: 'w1', workflowName: 'My flow' }, '/observe?workflow=w1&name=My+flow',
    { view: 'observe', opts: { workflowId: 'w1', workflowName: 'My flow' } }],
  ['agents', { tab: 'fleet', agentId: 'triage' }, '/agents/fleet?agent=triage', { view: 'agents', opts: { tab: 'fleet', agentId: 'triage' } }],
  ['llm-cost', { tab: 'spend' }, '/llm-cost/spend', { view: 'llm-cost', opts: { tab: 'spend' } }],
  ['notes', { path: 'skills/n8n.md' }, '/notes?path=skills%2Fn8n.md', { view: 'notes', opts: { path: 'skills/n8n.md' } }],
  ['settings', null, '/settings', { view: 'settings', opts: null }],
  ['settings', { tab: 'account' }, '/settings/account', { view: 'settings', opts: { tab: 'account' } }],
  ['community:demo-mod', null, '/community/demo-mod', { view: 'community:demo-mod', opts: null }],
  ['knowledge', null, '/knowledge', { view: 'knowledge', opts: null }],
];
for (const [view, opts, url, back] of cases) {
  eq(toUrl(view, opts), url, `toUrl(${view}, ${JSON.stringify(opts)})`);
  eq(parseUrl(url), back, `parse(${url})`);
}

// The one shortcut lands on its Settings tab.
eq(toUrl('plugins', null), '/settings/modules', 'shortcut plugins');
eq(parseUrl('/plugins'), { view: 'settings', opts: { tab: 'modules' } }, 'parse shortcut path');
eq(Object.keys(router.SETTINGS_SHORTCUTS), ['plugins'], 'no other shortcut');

// Removed aliases and sidebar shortcuts (#39) are plain unknown names: the
// app sends an unknown view to the dashboard.
for (const name of ['observability', 'langgraph', 'instances', 'ai-settings', 'mcp-servers',
  'knowledge-connectors', 'knowledge-instructions', 'second-brain']) {
  eq(parseUrl(`/${name}`), { view: name, opts: null }, `removed name /${name} is not rewritten`);
  eq(toUrl(name, null), `/${name}`, `removed name ${name} has no canonical URL`);
  eq(fromHash(`#${name}`, () => false), null, `removed name #${name} is not a hash link`);
}
eq(parseUrl('/'), { view: 'dashboard', opts: null }, 'parse root');
eq(parseUrl('/index.html'), { view: 'dashboard', opts: null }, 'parse index.html');
eq(parseUrl('/fleet/'), { view: 'fleet', opts: null }, 'trailing slash');
eq(parseUrl('/%E0%A4%A'), { view: 'dashboard', opts: null }, 'bad encoding');

// Names every object inherits are not routes: the view stays a plain string
// and no alias or shortcut matches.
for (const name of ['constructor', 'toString', 'valueOf', '__proto__', 'hasOwnProperty']) {
  eq(parseUrl(`/${name}`), { view: name, opts: null }, `parse inherited name /${name}`);
  eq(typeof parseUrl(`/${name}`).view, 'string', `string view for /${name}`);
  eq(toUrl(name, null), `/${name}`, `toUrl inherited name ${name}`);
  eq(fromHash(`#${name}`, () => false), null, `hash inherited name #${name}`);
  eq(router.SETTINGS_SHORTCUTS[name], undefined, `no shortcut named ${name}`);
}
eq(parseUrl('/__proto__/x'), { view: '__proto__', opts: null }, 'parse /__proto__/x');
eq(typeof parseUrl('/__proto__/x').view, 'string', 'string view for /__proto__/x');

// One-shot actions never reach the URL.
eq(toUrl('agents', { tab: 'fleet', agentId: 'a', run: true }), '/agents/fleet?agent=a', 'run dropped');
eq(toUrl('containers', { quickdeploy: 'n8n' }), '/containers', 'quickdeploy dropped');
eq(toUrl('containers', { openDeploy: true }), '/containers', 'openDeploy dropped');

// Old hash links.
const isView = (n) => ['dashboard', 'workflows', 'settings', 'secrets', 'fleet', 'community:demo'].includes(n);
eq(fromHash('#workflows', isView), '/workflows', 'hash view');
eq(fromHash('#settings', isView), '/settings', 'hash settings');
eq(fromHash('#plugins', isView), '/settings/modules', 'hash shortcut');
eq(fromHash('#community:demo', isView), '/community/demo', 'hash community');
eq(fromHash('#', isView), null, 'bare hash');
eq(fromHash('', isView), null, 'no hash');
eq(fromHash('#some-anchor', isView), null, 'in-page anchor');
eq(fromHash('#a b', isView), null, 'junk hash');

// Old hash links with a query (alert links written before path routing).
eq(fromHash('#workflows?selectId=abc123', isView), '/workflows/abc123', 'hash workflow link');
eq(parseUrl(fromHash('#workflows?selectId=a%20b%2Fc', isView)), { view: 'workflows', opts: { selectId: 'a b/c' } }, 'hash workflow link round trip');
eq(fromHash('#workflows?filter=all', isView), '/workflows?filter=all', 'hash workflow filter');
eq(fromHash('#settings?tab=account', isView), '/settings/account', 'hash settings tab');
eq(fromHash('#secrets?executionId=42', isView), '/secrets?executionId=42', 'hash query the router does not use');
eq(fromHash('#workflows?selectId=abc&utm=x', isView), '/workflows/abc?utm=x', 'hash option plus other query');
eq(fromHash('#workflows?', isView), '/workflows', 'hash with empty query');
eq(fromHash('#nope?selectId=abc', isView), null, 'hash query on an unknown view');
eq(fromHash('#?selectId=abc', isView), null, 'hash query with no view');
eq(fromHash('#constructor?selectId=abc', () => false), null, 'hash query on an inherited name');

// Which hrefs the app may route in place.
eq(isAppPath('/workflows/1'), true, 'app path');
eq(isAppPath('/secrets'), true, 'app path 2');
for (const h of ['//evil.example', '/\\evil.example', '/api/status', '/login?next=/', '/js/app.js', '/modules/x/static/a',
  '/vendor/marked/marked.esm.js', 'https://n8n.example', '#secrets', 'workflows', '']) {
  eq(isAppPath(h), false, `not app path: ${h}`);
}
eq(isAppPath('/fleet?ws=all'), true, 'app path with ws (the /ws prefix is a path, not a query)');

// The workspace in the URL: `ws` is read from the query and written last.
const { wsOf, withWs } = router;
eq(wsOf('?ws=ws_acme'), 'ws_acme', 'wsOf');
eq(wsOf('?filter=all&ws=all'), 'all', 'wsOf all');
eq(wsOf('?ws=a%20b'), 'a b', 'wsOf decodes');
for (const none of ['', '?', '?filter=all', '?ws=', '?ws=%20', '?workspace=ws_acme', undefined, null]) {
  eq(wsOf(none), null, `wsOf none: ${none}`);
}
eq(withWs('/fleet', 'ws_acme'), '/fleet?ws=ws_acme', 'withWs plain');
eq(withWs('/fleet', 'all'), '/fleet?ws=all', 'withWs all');
eq(withWs('/workflows?filter=all', 'ws_acme'), '/workflows?filter=all&ws=ws_acme', 'withWs after the view options');
eq(withWs('/fleet?ws=old&x=1', 'ws_acme'), '/fleet?x=1&ws=ws_acme', 'withWs replaces');
eq(withWs('/fleet?ws=a&ws=b', 'all'), '/fleet?ws=all', 'withWs replaces every copy');
eq(withWs('/fleet?ws=old&x=1', ''), '/fleet?x=1', 'withWs empty removes');
eq(withWs('/fleet?ws=old', null), '/fleet', 'withWs null removes');
eq(withWs('/fleet', 'a b&c=d'), '/fleet?ws=a+b%26c%3Dd', 'withWs encodes');
eq(wsOf(new URL(withWs('/fleet', 'a b&c=d'), 'http://x').search), 'a b&c=d', 'ws round trip');
// `ws` never changes what a URL means.
for (const [view, opts, url, back] of cases) {
  eq(parseUrl(withWs(url, 'ws_acme')), back, `parse ignores ws: ${url}`);
  eq(wsOf(new URL(withWs(toUrl(view, opts), 'ws_acme'), 'http://x').search), 'ws_acme', `ws survives toUrl: ${url}`);
}

if (failures) { console.error(`${failures} failure(s)`); process.exit(1); }
console.log('router: all checks passed');
