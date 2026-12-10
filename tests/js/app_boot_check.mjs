// Boot and redirect checks for frontend/js/app.js, api.js and login.js.
//
// app.js and api.js run here against a fake browser (location, history, fetch)
// with every view stubbed. The router is the real one. What is checked:
//
//   1. A path named like an inherited object property (/constructor, /__proto__)
//      boots a configured install into the dashboard, never the setup wizard.
//   2. A route that throws, or a view that fails to render, is not a failed boot.
//   3. An MFA-pending boot (403 on /api/status) lands on Settings > Account with
//      the auth mode known, and replaces the refused entry instead of adding one.
//      The sidebar is wired at module load, so its toggle works there too.
//   4. A 403 redirect after boot replaces the refused page, so Back moves on.
//   5. Old hash links with a query reach their path, also through the login page.
//   6. The workspace travels as `?ws=`: read from the URL on load when the user
//      can see it, kept on every view URL, restored by Back, and ignored when
//      unknown (the stored workspace stays and no request carries the value).
//
// Exits non-zero (failing the pytest wrapper) on any violation.

import { readFileSync } from 'node:fs';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { dirname, join } from 'node:path';

const here = dirname(fileURLToPath(import.meta.url));
const js = join(here, '..', '..', 'frontend', 'js');
const realRouter = await import(pathToFileURL(join(js, 'router.js')).href);

const strip = (src) => src
  .replace(/^import .*$/gm, '')
  .replace(/export\s+(async\s+)?function/g, '$1function')
  .replace(/export\s+const/g, 'const');

const apiSrc = strip(readFileSync(join(js, 'api.js'), 'utf8').split('// ── WebSocket')[0]);
const appRaw = readFileSync(join(js, 'app.js'), 'utf8');
if (!/\ninit\(\);\s*$/.test(appRaw)) throw new Error('app.js no longer ends with init();');
const appSrc = strip(appRaw).replace(/\ninit\(\);\s*$/, '\nreturn init();');

// Names app.js imports: `* as x` is a module, `{ a, b }` are functions.
const imports = [];
for (const line of appRaw.match(/^import .*$/gm) || []) {
  const ns = line.match(/^import \* as (\w+) from/);
  if (ns) { imports.push({ name: ns[1], module: true }); continue; }
  const named = line.match(/^import \{([^}]*)\} from/);
  if (!named) throw new Error(`unrecognised import: ${line}`);
  for (const n of named[1].split(',').map((s) => s.trim()).filter(Boolean)) imports.push({ name: n, module: false });
}

const failures = [];
const check = (name, ok, detail) => { if (!ok) failures.push(detail === undefined ? name : `${name}: ${JSON.stringify(detail)}`); };
// A navigation nobody awaits (a popstate handler) reports here instead of ending the run.
process.on('unhandledRejection', (e) => failures.push(`unhandled rejection: ${e?.message || e}`));

// One browser tab: a history stack, a location that reads from it, and the app.
// `respond(path)` answers fetch with { status, body }; `opts.router` swaps the
// router, `opts.failRender` names a view whose render throws, `opts.viewCalls`
// maps a view to an API path its render requests, `opts.stored` seeds
// localStorage, `opts.elements` names ids that exist in the page.
async function boot(startUrl, respond, opts = {}) {
  const entries = [startUrl];
  let index = 0;
  const listeners = {};
  const at = () => new URL(entries[index], 'http://test');
  const location = {
    origin: 'http://test',
    get pathname() { return at().pathname; },
    get search() { return at().search; },
    get hash() { return at().hash; },
    assign(url) { entries.splice(index + 1); entries.push(url); index++; },
    replace(url) { entries[index] = url; },
  };
  const history = {
    pushState(_s, _t, url) { entries.splice(index + 1); entries.push(url); index++; },
    replaceState(_s, _t, url) { entries[index] = url; },
  };
  // An element that counts its listeners by event type.
  const node = () => {
    const heard = {};
    return {
      heard, addEventListener(type) { heard[type] = (heard[type] || 0) + 1; },
      setAttribute() {}, appendChild() {}, querySelector: () => null,
    };
  };
  const window = {
    addEventListener: (type, fn) => { (listeners[type] ||= []).push(fn); }, open() {},
    matchMedia: () => ({ matches: false }),
  };
  const document = {
    addEventListener() {}, dispatchEvent() {}, createElement: () => node(),
    querySelector: () => null, querySelectorAll: () => [], getElementById: () => null,
    body: node(),
  };
  const store = new Map(Object.entries(opts.stored || {}));
  const localStorage = { getItem: (k) => (store.has(k) ? store.get(k) : null), setItem: (k, v) => store.set(k, String(v)) };
  const requests = [];  // every API call with the workspace header it carried
  const fetch = async (path, options = {}) => {
    const ws = options.headers?.['X-AGD-Workspace'];
    requests.push({ path, ws });
    const r = respond(path, ws) || { status: 200, body: {} };
    const status = r.status || 200;
    return { ok: status < 300, status, headers: { get: () => null }, json: async () => r.body || {}, clone() { return this; } };
  };
  // The read cache half of api.js listens for tab visibility and runs a label timer.
  const api = new Function('fetch', 'localStorage', 'location', 'window', 'document', 'setInterval',
    `${apiSrc}\n;return { get, post, getWorkspace, setWorkspace, setScopeIds };`)(
    fetch, localStorage, location, window, { hidden: false, addEventListener: () => {} }, () => 0);

  const state = { wizard: 0, rendered: [], tabs: [], errors: [] };
  const render = async () => {
    const view = window.__currentView;
    state.rendered.push({ view, opts: window.__viewOpts });
    if (view === opts.failRender) throw new Error(`render of ${view} failed`);
    if (view === 'settings') window.__settingsTab = (tab) => state.tabs.push(tab);
    if (opts.viewCalls?.[view]) await api.get(opts.viewCalls[view]);
  };
  const noop = () => {};
  const anyModule = () => new Proxy({ render, getDashboards: () => [] }, { get: (t, k) => (k in t ? t[k] : noop) });
  const known = {
    get: api.get, post: api.post, router: opts.router || realRouter,
    wizard: { open: () => { state.wizard++; } },
    getWorkspace: api.getWorkspace, setWorkspace: api.setWorkspace, setScopeIds: api.setScopeIds,
    loadCommunityModules: async () => ({}), getCurrentTheme: () => 'default',
    loadTheme: async () => {}, esc: (s) => String(s), attr: (s) => String(s), jsStr: (s) => String(s),
  };
  const args = imports.map(({ name, module }) => (name in known ? known[name] : (module ? anyModule() : noop)));
  const console = { error: (...a) => state.errors.push(a.map(String).join(' ')), log() {}, warn() {} };
  class CustomEvent { constructor(type, init) { this.type = type; this.detail = init?.detail; } }
  // The sidebar wiring is the one module-load step that needs real elements.
  const sidebar = { sidebar: node(), 'sidebar-toggle': node() };
  const present = { ...(opts.sidebar ? sidebar : {}), ...Object.fromEntries((opts.elements || []).map((id) => [id, node()])) };
  if (Object.keys(present).length) document.getElementById = (id) => present[id] || null;

  await new Function(...imports.map((i) => i.name), 'window', 'document', 'location', 'history', 'localStorage',
    'console', 'CustomEvent', appSrc)(...args, window, document, location, history, localStorage, console, CustomEvent);

  return {
    window, state, entries, requests,
    workspace: api.getWorkspace,
    stored: () => store.get('agd_workspace'),
    toggleHeard: sidebar['sidebar-toggle'].heard,
    get url() { return location.pathname + location.search; },
    last: () => state.rendered[state.rendered.length - 1],
    async back() { index--; for (const fn of listeners.popstate || []) await fn(); await new Promise((r) => setTimeout(r, 0)); },
  };
}

const configured = (path) => (path === '/api/status' ? { body: { configured: true, auth: { mode: 'edge', user: null } } } : null);

// 1. Inherited property names in the path.
for (const path of ['/constructor', '/toString', '/valueOf', '/__proto__', '/hasOwnProperty', '/__proto__/x']) {
  const b = await boot(path, configured);
  check(`${path}: no wizard`, b.state.wizard === 0);
  check(`${path}: dashboard on screen`, b.last()?.view === 'dashboard', b.state.rendered);
  check(`${path}: URL corrected in place`, b.url === '/dashboard?ws=all' && b.entries.length === 1, b.entries);
  check(`${path}: nothing thrown`, b.state.errors.length === 0, b.state.errors);
}

// 2. A route that throws, and a view that fails to render.
{
  const broken = { ...realRouter, parse: () => { throw new TypeError('route.view.startsWith is not a function'); } };
  const b = await boot('/fleet', configured, { router: broken });
  check('route throws: no wizard', b.state.wizard === 0);
  check('route throws: logged', b.state.errors.length === 1, b.state.errors);
  check('route throws: dashboard on screen', b.last()?.view === 'dashboard' && b.url === '/dashboard?ws=all', b.entries);
}
{
  const b = await boot('/fleet', configured, { failRender: 'fleet' });
  check('render fails: no wizard', b.state.wizard === 0);
  check('render fails: URL kept', b.url === '/fleet?ws=all' && b.entries.length === 1, b.entries);
  check('render fails: no second view', b.state.rendered.length === 1, b.state.rendered);
}

// The wizard still opens when it should.
{
  const b = await boot('/fleet', (p) => (p === '/api/status' ? { body: { configured: false } } : null));
  check('fresh install: wizard opens once', b.state.wizard === 1, b.state.wizard);
  check('fresh install: view behind the wizard', b.last()?.view === 'fleet');
}
{
  const b = await boot('/fleet', (p) => (p === '/api/status' ? { status: 500, body: { detail: 'down' } } : null));
  check('status unreachable: wizard opens', b.state.wizard === 1, b.state.wizard);
  await b.window.__nav('errors');
  check('status unreachable: navigation still works', b.last()?.view === 'errors' && b.url === '/errors?ws=all', b.entries);
}

// 3. MFA-pending boot.
const mfa = { status: 403, body: { detail: 'mfa_enrollment_required' } };
const mfaPending = (path) => {
  if (path === '/api/auth/state') return { body: { mode: 'local', authenticated: true, user: { user_id: 'u1', org_id: 'default' } } };
  return path.startsWith('/api/auth/') ? null : mfa;
};
for (const start of ['/fleet', '/', '/settings/account']) {
  const b = await boot(start, mfaPending, { sidebar: true });
  check(`mfa boot ${start}: no wizard`, b.state.wizard === 0);
  check(`mfa boot ${start}: on the account tab`, b.url === '/settings/account?ws=all' && b.last()?.view === 'settings', b.entries);
  check(`mfa boot ${start}: tab opened`, b.state.tabs.join() === 'account', b.state.tabs);
  check(`mfa boot ${start}: refused entry replaced`, b.entries.length === 1, b.entries);
  check(`mfa boot ${start}: auth mode known`, b.window.__auth?.mode === 'local' && b.window.__auth.user?.org_id === 'default', b.window.__auth);
  check(`mfa boot ${start}: sidebar toggle wired once`, b.toggleHeard.click === 1, b.toggleHeard);
}

// 4. A 403 after boot replaces the refused page.
for (const [detail, tab] of [['mfa_enrollment_required', 'account']]) {
  const respond = (path) => configured(path) || (path === '/api/fleet/health' ? { status: 403, body: { detail } } : null);
  const b = await boot('/dashboard', respond, { viewCalls: { fleet: '/api/fleet/health' } });
  await b.window.__nav('errors');
  await b.window.__nav('fleet').catch(() => {});
  await new Promise((r) => setTimeout(r, 0));
  check(`${detail}: refused page replaced`, b.entries.join() === `/dashboard?ws=all,/errors?ws=all,/settings/${tab}?ws=all`, b.entries);
  check(`${detail}: settings on screen`, b.last()?.view === 'settings' && b.state.tabs.join() === tab, b.state.tabs);
  await b.back();
  check(`${detail}: Back reaches the page before`, b.url === '/errors?ws=all' && b.last()?.view === 'errors', b.url);
}
// Without the app (window.__nav unset) the browser entry is replaced too.
{
  const calls = [];
  const location = { pathname: '/fleet', search: '', hash: '', assign: (u) => calls.push(['assign', u]), replace: (u) => calls.push(['replace', u]) };
  const fetch = async () => ({ ok: false, status: 403, headers: { get: () => null }, json: async () => mfa.body, clone() { return this; } });
  const api = new Function('fetch', 'localStorage', 'location', 'window', 'document', 'setInterval', `${apiSrc}\n;return { get };`)(
    fetch, { getItem: () => null }, location, {}, { hidden: false, addEventListener: () => {} }, () => 0);
  await api.get('/api/errors').catch(() => {});
  check('no app: location.replace', JSON.stringify(calls) === '[["replace","/settings/account"]]', calls);
}

// 5. Old hash links with a query.
for (const [start, url, view, opts] of [
  ['/#workflows?selectId=abc123', '/workflows/abc123?ws=all', 'workflows', { selectId: 'abc123' }],
  ['/#errors?executionId=42', '/errors?executionId=42&ws=all', 'errors', null],
  ['/#reliability?alert=7', '/reliability?alert=7&ws=all', 'reliability', null],
  ['/#settings', '/settings?ws=all', 'settings', null],
  ['/?wizard#workflows?selectId=abc', '/workflows/abc?wizard=&ws=all', 'workflows', { selectId: 'abc' }],
]) {
  const b = await boot(start, configured);
  check(`${start}: lands on ${url}`, b.url === url && b.entries.length === 1, b.entries);
  check(`${start}: view and options`, b.last()?.view === view && JSON.stringify(b.last().opts) === JSON.stringify(opts), b.last());
}

// 6. The workspace in the URL.
{
  const lists = { all: ['ws_acme', 'ws_beta'] };
  // The server answers 400 for a workspace it does not know, as backend/workspaces.py does.
  const multi = (path, ws) => {
    if (ws && ws !== 'all' && !lists.all.includes(ws)) return { status: 400, body: { detail: `Unknown workspace '${ws}'` } };
    if (path === '/api/workspaces') return { body: { workspaces: lists.all.map((id) => ({ id, name: id, instance_count: 1 })) } };
    if (path === '/api/n8n/instances') return { body: { instances: [], fleet_wide: ws === 'all' } };
    return configured(path);
  };
  const page = { elements: ['workspace-selector', 'workspace-select', 'instance-selector'] };
  const sent = (b, from = 0) => [...new Set(b.requests.slice(from).map((r) => r.ws))].join();

  // Read on load: the link's workspace wins over the stored one.
  {
    const b = await boot('/fleet?ws=ws_acme', multi, { ...page, stored: { agd_workspace: 'ws_beta' } });
    check('ws on load: becomes the workspace', b.workspace() === 'ws_acme' && b.stored() === 'ws_acme', [b.workspace(), b.stored()]);
    check('ws on load: URL kept, one entry', b.url === '/fleet?ws=ws_acme' && b.entries.length === 1, b.entries);
    check('ws on load: view on screen once', b.last()?.view === 'fleet' && b.state.rendered.length === 1, b.state.rendered);
    const reloaded = b.requests.filter((r) => r.path === '/api/n8n/instances').map((r) => r.ws).join();
    check('ws on load: instances reload in it', reloaded === 'ws_beta,ws_acme', reloaded);
    check('ws on load: no wizard, nothing thrown', b.state.wizard === 0 && b.state.errors.length === 0, b.state.errors);

    // Kept across navigation, with and without other query parameters.
    await b.window.__nav('errors');
    check('ws kept: plain view', b.url === '/errors?ws=ws_acme', b.url);
    await b.window.__nav('workflows', { filter: 'all' });
    check('ws kept: after the view options', b.url === '/workflows?filter=all&ws=ws_acme', b.url);
    await b.window.__nav('settings', { tab: 'account' });
    check('ws kept: settings tab', b.url === '/settings/account?ws=ws_acme', b.url);
    b.window.__settingsTab('themes');
    check('ws kept: settings tab switch', b.url === '/settings/themes?ws=ws_acme', b.url);
    await b.window.__nav('errors');
    check('ws kept: workspace unchanged', b.workspace() === 'ws_acme', b.workspace());

    // Switching the workspace moves the URL; Back returns to the one before.
    let mark = b.requests.length;
    const before = b.entries.length;
    await b.window.__switchWorkspace('ws_beta');
    await new Promise((r) => setTimeout(r, 0));
    check('switch: URL follows as a new entry', b.url === '/errors?ws=ws_beta' && b.entries.length === before + 1, b.entries);
    check('switch: requests carry the new workspace', sent(b, mark) === 'ws_beta', sent(b, mark));
    check('switch: view rendered again', b.last()?.view === 'errors');
    await b.window.__nav('fleet');
    check('switch: kept on the next view', b.url === '/fleet?ws=ws_beta', b.url);
    await b.back();
    mark = b.requests.length;
    const shown = b.state.rendered.length;
    await b.back();
    check('back: workspace restored from the URL', b.url === '/errors?ws=ws_acme' && b.workspace() === 'ws_acme', [b.url, b.workspace()]);
    check('back: lists reload in it', sent(b, mark) === 'ws_acme' && b.requests.length > mark, sent(b, mark));
    check('back: view rendered again', b.state.rendered.length === shown + 1 && b.last()?.view === 'errors', b.state.rendered.length);
  }

  // `ws=all` is fleet-wide and is written like any other workspace.
  {
    const b = await boot('/fleet?ws=all', multi, { ...page, stored: { agd_workspace: 'ws_beta' } });
    check('ws=all on load: fleet-wide', b.workspace() === 'all' && b.url === '/fleet?ws=all', [b.workspace(), b.url]);
  }

  // No `ws`: the stored workspace applies and the URL gains it in place.
  {
    const b = await boot('/fleet', multi, { ...page, stored: { agd_workspace: 'ws_beta' } });
    check('no ws: stored workspace stays', b.workspace() === 'ws_beta', b.workspace());
    check('no ws: URL gains it in place', b.url === '/fleet?ws=ws_beta' && b.entries.length === 1, b.entries);
  }

  // Unknown, not visible or hostile values are ignored.
  for (const bad of ['ws_gone', 'ws_other_org', 'ALL', '"><img src=x onerror=1>', '../all', ' ']) {
    const start = `/errors?executionId=42&ws=${encodeURIComponent(bad)}`;
    for (const stored of ['ws_beta', null]) {
      const b = await boot(start, multi, { ...page, stored: stored ? { agd_workspace: stored } : {} });
      const want = stored || 'all';
      const label = `invalid ws ${JSON.stringify(bad)} (stored ${want})`;
      check(`${label}: workspace stays`, b.workspace() === want && (b.stored() || 'all') === want, [b.workspace(), b.stored()]);
      check(`${label}: no request carries it`, sent(b) === want, sent(b));
      check(`${label}: URL corrected in place`, b.url === `/errors?executionId=42&ws=${want}` && b.entries.length === 1, b.entries);
      check(`${label}: view on screen once`, b.last()?.view === 'errors' && b.state.rendered.length === 1, b.state.rendered);
      check(`${label}: no wizard, nothing thrown`, b.state.wizard === 0 && b.state.errors.length === 0, b.state.errors);
    }
  }

  // A workspace deleted after the list loaded: one fallback to fleet-wide, no loop.
  {
    const b = await boot('/fleet?ws=ws_acme', multi, page);
    await b.window.__nav('errors');
    lists.all = ['ws_beta'];
    const mark = b.requests.length;
    await b.window.__refreshWorkspaces();
    check('deleted ws: falls back to fleet-wide', b.workspace() === 'all', b.workspace());
    await b.window.__nav('fleet');
    check('deleted ws: URL follows', b.url === '/fleet?ws=all', b.url);
    await b.back();
    check('deleted ws: Back does not bring it back', b.workspace() === 'all' && b.url === '/errors?ws=all', [b.workspace(), b.url]);
    check('deleted ws: bounded requests', b.requests.length - mark < 12, b.requests.length - mark);
    lists.all = ['ws_acme', 'ws_beta'];
  }
  // The same, met by a Back step before the list was read again.
  {
    const b = await boot('/fleet?ws=ws_acme', multi, page);
    await b.window.__switchWorkspace('ws_beta');
    await new Promise((r) => setTimeout(r, 0));
    lists.all = ['ws_beta'];
    const mark = b.requests.length;
    const shown = b.state.rendered.length;
    await b.back();
    check('deleted ws, Back first: fleet-wide', b.workspace() === 'all' && b.url === '/fleet?ws=all', [b.workspace(), b.url]);
    check('deleted ws, Back first: one render', b.state.rendered.length === shown + 1, b.state.rendered.length - shown);
    check('deleted ws, Back first: bounded requests', b.requests.length - mark < 8, b.requests.length - mark);
    check('deleted ws, Back first: nothing thrown', b.state.errors.length === 0, b.state.errors);
    lists.all = ['ws_acme', 'ws_beta'];
  }
}

// The login page carries such a hash to the app after sign-in.
{
  const loginSrc = readFileSync(join(js, 'login.js'), 'utf8');
  const fns = ['withHash', 'safeNext'].map((n) => loginSrc.match(new RegExp(`^function ${n}\\([^]*?^}`, 'm'))?.[0]);
  if (fns.some((f) => !f)) throw new Error('login.js: withHash or safeNext not found');
  const next = (hash, value) => new Function('location', `${fns.join('\n')}\nreturn (v) => withHash(safeNext(v));`)({ hash })(value);
  check('login: plain hash carried', next('#workflows', null) === '/#workflows');
  check('login: hash with query carried', next('#workflows?selectId=abc', null) === '/#workflows?selectId=abc');
  check('login: hash added to next', next('#errors?executionId=42', '/fleet') === '/fleet#errors?executionId=42');
  check('login: next with its own hash kept', next('#workflows?selectId=abc', '/#settings') === '/#settings');
  check('login: junk hash dropped', next('#a b', null) === '/' && next('#x?y=\\evil', null) === '/' && next('#x?a#b', null) === '/');
  check('login: off-site next refused', next('#workflows', '//evil.example') === '/#workflows' && next('', '/\\evil.example') === '/');
  check('login: workspace of a shared link carried', next('', '/fleet?ws=ws_acme') === '/fleet?ws=ws_acme');
}

// Mailed bearer tokens go only in request bodies, including across an invitation sign-in.
{
  const source = readFileSync(join(js, 'login.js'), 'utf8').replace(/\ninit\(\);\s*$/, '\nreturn init();');
  // No stored theme: the page stays on the default and fetches no theme file.
  const login = new Function('document', 'location', 'history', 'sessionStorage', 'fetch', 'localStorage', source);
  const storage = new Map();
  async function openLogin(start, authenticated = false) {
    const elements = new Map(), requests = [];
    const url = new URL(start, 'https://example.test');
    const location = { pathname: url.pathname, search: url.search, hash: url.hash,
      replace(target) { this.next = target; } };
    const history = { replaceState(_state, _title, target) { location.clean = target; location.hash = ''; } };
    const sessionStorage = { getItem: k => storage.get(k), setItem: (k, v) => storage.set(k, v), removeItem: k => storage.delete(k) };
    const document = { getElementById(id) {
      if (!elements.has(id)) elements.set(id, { value: '', classList: { toggle() {} },
        addEventListener(type, handler) { this[type] = handler; }, focus() {} });
      return elements.get(id);
    } };
    const fetch = async (path, options) => {
      requests.push([path, options.body ? JSON.parse(options.body) : null]);
      const data = path === '/api/auth/state' ? { mode: 'cloud', authenticated, signup: true }
        : path === '/api/auth/invites/preview' ? { account_exists: true, email: 'user@example.test' } : {};
      return { ok: true, json: async () => data };
    };
    await login(document, location, history, sessionStorage, fetch, { getItem: () => null });
    return { location, requests, submit: () => elements.get('login-form').submit({ preventDefault() {} }) };
  }
  for (const [action, path] of [['reset', '/api/auth/password/reset'], ['enroll', '/api/auth/signup/complete']]) {
    const page = await openLogin('/login#' + action + '=sample');
    await page.submit();
    check(action + ' scrubs token from history', page.location.clean === '/login');
    check(action + ' posts proof in body', page.requests.some(([p, b]) => p === path && b?.token === 'sample'));
    check(action + ' keeps proof out of URL', page.requests.every(([p]) => !p.includes('sample')));
  }
  const before = await openLogin('/login#invite=sample');
  check('invite preview posts proof in body', before.requests.some(([p, b]) => p === '/api/auth/invites/preview' && b.token === 'sample'));
  const dest = new URL(before.location.next, 'https://example.test').searchParams.get('next');
  check('invite sign-in redirect excludes proof', dest === '/login?resumeInvite=1');
  const after = await openLogin(dest, true);
  await after.submit();
  check('invite resumes via tab and posts proof in body', after.requests.some(([p, b]) => p === '/api/auth/invites/accept' && b.token === 'sample'));
  check('invite handoff cleared', storage.size === 0);
}

if (failures.length) {
  console.error(`FAIL (${failures.length}):\n  - ${failures.join('\n  - ')}`);
  process.exit(1);
}
console.log('ok: app boot, 403 redirects and old hash links hold');
