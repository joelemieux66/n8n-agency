// "Sign in to n8n" (frontend/js/lib/n8n-signin.js), #69 review 9.
//
// An instance address stored as a $NAME reference reaches the browser unresolved in
// the instance list. The button must ask the server for the address, pass the answer
// through safeUrl() and new URL(), and open nothing for anything that is not http(s).
// Exits non-zero (failing the pytest wrapper) on any violation.

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { loadHtmlLib } from './html_lib.mjs';

const here = dirname(fileURLToPath(import.meta.url));
const read = (...p) => readFileSync(join(here, '..', '..', 'frontend', 'js', ...p), 'utf8');
const src = read('lib', 'n8n-signin.js').replace(/^import .*$/gm, '').replace(/export\s+(async\s+)?function/g, '$1function');

let failures = 0;
const check = (ok, msg) => { if (!ok) { failures++; console.error(`FAIL ${msg}`); } };

const { safeUrl } = loadHtmlLib();
let safeUrlCalls = 0;
const countedSafeUrl = (v) => { safeUrlCalls++; return safeUrl(v); };
const { browserHref, openSignIn } = new Function('safeUrl', `${src}\n;return { browserHref, openSignIn };`)(countedSafeUrl);

// A window stub that records what was opened and what happened to the pre-opened tab.
function fakeWindow({ blocked = false } = {}) {
  const log = { opens: [], tab: null };
  return {
    log,
    open(url, target, features) {
      log.opens.push({ url, target, features: features || '' });
      if (url !== 'about:blank') return null; // noopener windows give no handle
      if (blocked) return null;
      log.tab = { opener: {}, closed: false, replaced: null, location: { replace(h) { log.tab.replaced = h; } }, close() { log.tab.closed = true; } };
      return log.tab;
    },
  };
}
const getter = (answer) => {
  const calls = [];
  const get = async (path) => { calls.push(path); if (answer instanceof Error) throw answer; return answer; };
  return { get, calls };
};
const rejects = async (p) => { try { await p; return null; } catch (e) { return e; } };

// ── browserHref ───────────────────────────────────────────────────────────────
check(browserHref('https://n8n.example.com') === 'https://n8n.example.com/', 'an https address passes');
check(browserHref('http://n8n-dev:5678/base') === 'http://n8n-dev:5678/base', 'an http address with a path passes');
for (const bad of ['$N8N_PROD_URL', '', null, undefined, 'javascript:alert(1)', 'data:text/html,x', 'n8n.example.com', '//n8n.example.com', '#']) {
  let threw = null;
  try { browserHref(bad); } catch (e) { threw = e; }
  check(threw && threw.message === 'Invalid instance URL', `browserHref refuses ${JSON.stringify(bad)}`);
}
check(safeUrlCalls > 0, 'browserHref goes through safeUrl');

// ── a plain http(s) address opens at once, without a request ──────────────────
{
  const win = fakeWindow();
  const { get, calls } = getter({ url: 'https://elsewhere.example' });
  await openSignIn('inst 1', 'https://n8n.example.com', { get, win });
  check(calls.length === 0, 'a listed http(s) address needs no request');
  check(win.log.opens.length === 1 && win.log.opens[0].url === 'https://n8n.example.com/', 'the listed address is opened');
  check(/noopener/.test(win.log.opens[0].features) && /noreferrer/.test(win.log.opens[0].features), 'opened with noopener,noreferrer');
}

// ── a $NAME reference is resolved by the server ───────────────────────────────
{
  const win = fakeWindow();
  const { get, calls } = getter({ url: 'https://n8n.example.com/base' });
  const before = safeUrlCalls;
  await openSignIn('inst/1 x', '$N8N_PROD_URL', { get, win });
  check(calls.length === 1 && calls[0] === '/api/n8n/instances/inst%2F1%20x/login', `the login route is asked with the encoded id (${calls[0]})`);
  check(safeUrlCalls > before, 'the server answer goes through safeUrl');
  check(win.log.opens.length === 1 && win.log.opens[0].url === 'about:blank', 'the tab is opened inside the click, blank');
  check(win.log.tab.opener === null, 'the new tab loses its opener before it navigates');
  check(win.log.tab.replaced === 'https://n8n.example.com/base' && !win.log.tab.closed, 'the tab is pointed at the resolved address');
  check(!win.log.opens.some((o) => String(o.url).includes('$')), 'the reference itself is never opened');
}

// ── popup blocked: fall back to a direct open of the resolved address ─────────
{
  const win = fakeWindow({ blocked: true });
  const { get } = getter({ url: 'https://n8n.example.com' });
  await openSignIn('i1', '$REF', { get, win });
  check(win.log.opens.length === 2 && win.log.opens[1].url === 'https://n8n.example.com/' && /noopener/.test(win.log.opens[1].features),
    'without a tab handle the resolved address is opened directly');
}

// ── the server answers with something that is not an http(s) address ──────────
for (const answer of [{ url: 'javascript:alert(1)' }, { url: '$STILL_A_REF' }, { url: '' }, {}, null, { url: 'sk-live-0123456789' }]) {
  const win = fakeWindow();
  const { get } = getter(answer);
  const err = await rejects(openSignIn('i1', '$REF', { get, win }));
  check(err && err.message === 'Invalid instance URL', `refused: ${JSON.stringify(answer)}`);
  check(win.log.tab.closed && win.log.tab.replaced === null, `the blank tab is closed and never navigated: ${JSON.stringify(answer)}`);
  check(win.log.opens.length === 1, `nothing else is opened: ${JSON.stringify(answer)}`);
}

// ── the request fails (404 for a caller who cannot see the instance) ──────────
{
  const win = fakeWindow();
  const { get } = getter(new Error('The instance address does not resolve to an http(s) URL'));
  const err = await rejects(openSignIn('i1', '$REF', { get, win }));
  check(err && /does not resolve/.test(err.message), 'the server message reaches the caller');
  check(win.log.tab.closed, 'the blank tab is closed when the request fails');
}

// ── both callers use the helper, with the instance id ─────────────────────────
const settings = read('views', 'settings.js');
const dashboard = read('views', 'dashboard.js');
check(/window\.__instLogin\('\$\{jsStr\(inst\.id\)\}','\$\{jsStr\(inst\.login_url \|\| inst\.url\)\}'\)/.test(settings), 'Settings passes the instance id and the listed address');
check(/window\.__instLogin = async \(id, address\) =>[\s\S]{0,120}openSignIn\(id, address, \{ get, win: window \}\)/.test(settings), 'Settings opens through openSignIn');
check(/openSignIn\(inst\.id, inst\.login_url \|\| inst\.url, \{ get, win: window \}\)/.test(dashboard), 'the Overview welcome card opens through openSignIn');
check(!/new URL\(address\)/.test(settings), 'Settings no longer hands the listed value to new URL() itself');

if (failures) { console.error(`${failures} failure(s)`); process.exit(1); }
console.log('n8n sign-in check ok');
