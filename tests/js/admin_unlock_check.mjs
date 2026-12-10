// The admin token unlock on an open install: frontend/js/api.js and
// frontend/js/components/admin-unlock.js against a fake browser.
//
//   1. The token is checked with the server before it is kept, and a wrong one is not kept.
//   2. While unlocked it travels as an Authorization header on this origin's /api/
//      requests only: not to another origin, not to a non-API path, not in a URL,
//      not into localStorage, sessionStorage, a cookie, the console or the WebSocket.
//   3. A refusal that says the token is wrong drops it. Lock drops it.
//   4. A refused admin route on an open install asks the app to offer the unlock.
//   5. An event stream is read with fetch and the header while unlocked, EventSource otherwise.
//   6. The dialog, the sidebar control and the notice say what is locked and the two
//      ways forward, and offer no token field when the server has no admin token.
//
// Exits non-zero (failing the pytest wrapper) on any violation.

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { makeDom, loadAdminUnlock, settle, checker } from './wizard_harness.mjs';

const here = dirname(fileURLToPath(import.meta.url));
const js = join(here, '..', '..', 'frontend', 'js');
const apiRaw = readFileSync(join(js, 'api.js'), 'utf8');
const componentRaw = readFileSync(join(js, 'components', 'admin-unlock.js'), 'utf8');
const apiSrc = apiRaw
  .replace(/export\s+(async\s+)?function/g, '$1function')
  .replace(/export\s+const/g, 'const');

const { check, report } = checker();
const TOKEN = 'tok-9f2c-not-a-real-credential';
const REFUSED = 'Installation administrator required. The bearer sent is not the configured AGD_ADMIN_TOKEN';
const NEEDED = 'Installation administrator required. This install is open (edge mode, AGD_REQUIRE_AUTH off): send the AGD_ADMIN_TOKEN bearer, or set AGD_AUTH_MODE=local and sign in';

// One browser tab running api.js. `respond(url, init)` answers fetch with { status, body } or a stream.
function tab(respond) {
  const seen = { fetch: [], stored: [], cookies: [], console: [], sockets: [], sources: [] };
  const storage = () => ({
    getItem: () => null,
    setItem: (k, v) => seen.stored.push(`${k}=${v}`),
    removeItem() {},
  });
  const fetch = async (url, init = {}) => {
    seen.fetch.push({ url: String(url), init });
    const r = respond(String(url), init) || { status: 200, body: {} };
    const status = r.status || 200;
    return {
      ok: status >= 200 && status < 300, status, body: r.stream || null,
      headers: { get: () => null }, json: async () => r.body || {}, clone() { return this; },
    };
  };
  const location = { origin: 'https://agency.test', host: 'agency.test', protocol: 'https:', pathname: '/', search: '', hash: '' };
  const document = {
    hidden: false, addEventListener() {},
    set cookie(v) { seen.cookies.push(v); }, get cookie() { return ''; },
  };
  const log = (...a) => seen.console.push(a.map(String).join(' '));
  const console = { log, info: log, warn: log, error: log, debug: log };
  class EventSource { constructor(url) { this.url = url; seen.sources.push(url); } close() {} }
  class WebSocket { constructor(...args) { seen.sockets.push(args); this.readyState = 0; } close() {} }
  const api = new Function(
    'fetch', 'localStorage', 'sessionStorage', 'document', 'location', 'window', 'console',
    'setInterval', 'setTimeout', 'clearTimeout', 'EventSource', 'WebSocket',
    `${apiSrc}\n;return { api, get, post, apiFetch, eventStream, connectWS, setAdminContext, adminAccess,
      onAdminAccess, unlockAdmin, lockAdmin };`,
  )(fetch, storage(), storage(), document, location, {}, console, () => 0, () => 0, () => {}, EventSource, WebSocket);
  const events = [];
  api.onAdminAccess((reason) => events.push(reason));
  return { api, seen, events };
}

const auth = (init) => {
  const h = init.headers || {};
  return Object.entries(h).find(([k]) => k.toLowerCase() === 'authorization')?.[1] || null;
};
// The server side of the unlock: /api/auth/state says whether the bearer is the admin token.
const server = (extra = () => null) => (url, init) => {
  if (url === '/api/auth/state') return { body: { install_admin: auth(init) === `Bearer ${TOKEN}` } };
  return extra(url, init);
};
const last = (t) => t.seen.fetch[t.seen.fetch.length - 1];

// ── 1. Checked before it is kept ─────────────────────────────────────────────
{
  const t = tab(server());
  t.api.setAdminContext({ open_edge: true, admin_token_configured: true });
  await t.api.get('/api/n8n/instances');
  check('locked: no Authorization header', auth(last(t).init) === null);

  let err = null;
  try { await t.api.unlockAdmin('a-wrong-guess'); } catch (e) { err = e; }
  check('a wrong token is refused', err instanceof Error && /not the admin token/.test(err.message));
  check('a wrong token is not echoed in the message', !!err && !err.message.includes('a-wrong-guess'));
  check('a wrong token is not kept', t.api.adminAccess().unlocked === false);
  await t.api.get('/api/containers/status');
  check('a wrong token is not sent afterwards', auth(last(t).init) === null);

  err = null;
  try { await t.api.unlockAdmin('   '); } catch (e) { err = e; }
  check('an empty token is refused without asking the server', err instanceof Error
    && t.seen.fetch.filter((c) => c.url === '/api/auth/state').length === 1);

  await t.api.unlockAdmin(`  ${TOKEN}  `);
  const verify = t.seen.fetch.filter((c) => c.url === '/api/auth/state').pop();
  check('the check sends the token as a header', auth(verify.init) === `Bearer ${TOKEN}`);
  check('unlocked after the server confirmed', t.api.adminAccess().unlocked === true);
  check('the app hears the unlock', t.events.join() === 'unlocked');
  check('adminAccess never carries the token', !JSON.stringify(t.api.adminAccess()).includes(TOKEN));
}

// ── 2. Where the token goes, and where it does not ───────────────────────────
{
  const t = tab(server());
  t.api.setAdminContext({ open_edge: true, admin_token_configured: true });
  await t.api.unlockAdmin(TOKEN);

  await t.api.get('/api/containers/status');
  check('unlocked: api() sends the bearer', auth(last(t).init) === `Bearer ${TOKEN}`);
  await t.api.post('/api/admin/secrets', { name: 'A', value: 'b' });
  check('unlocked: a write sends the bearer', auth(last(t).init) === `Bearer ${TOKEN}`);
  await t.api.apiFetch('/api/vault/status');
  check('unlocked: apiFetch sends the bearer', auth(last(t).init) === `Bearer ${TOKEN}`);
  await t.api.apiFetch('/api/n8n/instances/x', { method: 'PUT', headers: { 'Content-Type': 'application/json' } });
  check('unlocked: apiFetch keeps the caller headers',
    auth(last(t).init) === `Bearer ${TOKEN}` && last(t).init.headers['Content-Type'] === 'application/json');
  await t.api.apiFetch('/api/x', { headers: { authorization: 'Bearer something-else' } });
  check('a caller that sets its own Authorization keeps it', auth(last(t).init) === 'Bearer something-else');

  for (const path of ['/themes/n8n-dark.json', '/js/app.js', '/apix/y', '/api', '/api/../themes/x.json',
    '//other.example/api/x', 'https://other.example/api/x', 'http://agency.test/api/x',
    '/\\other.example/api/x', 'https://agency.test.other.example/api/x']) {
    await t.api.apiFetch(path);
    check(`no bearer for ${path}`, auth(last(t).init) === null);
  }

  t.api.connectWS();
  check('the WebSocket opens without the token',
    t.seen.sockets.length === 1 && t.seen.sockets[0].length === 1 && t.seen.sockets[0][0] === 'wss://agency.test/ws');
  check('no URL carries the token', t.seen.fetch.every((c) => !c.url.includes(TOKEN)));
  check('no request body carries the token', t.seen.fetch.every((c) => !String(c.init.body || '').includes(TOKEN)));
  check('nothing was written to storage', t.seen.stored.every((v) => !v.includes(TOKEN)));
  check('no cookie was set', t.seen.cookies.length === 0);
  check('nothing was logged', t.seen.console.every((v) => !v.includes(TOKEN)));
}

// ── 3. Dropped when refused, and on Lock ─────────────────────────────────────
{
  let answer = { status: 200, body: {} };
  const t = tab(server((url) => (url.startsWith('/api/admin') ? answer : null)));
  t.api.setAdminContext({ open_edge: true, admin_token_configured: true });
  await t.api.unlockAdmin(TOKEN);

  answer = { status: 403, body: { detail: 'Requires the operator role' } };
  await t.api.get('/api/admin/env').catch(() => {});
  check('another 403 keeps the token', t.api.adminAccess().unlocked === true);

  answer = { status: 403, body: { detail: REFUSED } };
  const err = await t.api.get('/api/admin/env').catch((e) => e);
  check('the refusal still reaches the caller', err instanceof Error && err.status === 403);
  check('a refused token is dropped', t.api.adminAccess().unlocked === false);
  check('the app hears the refusal', t.events.join() === 'unlocked,rejected');
  answer = { status: 200, body: {} };
  await t.api.get('/api/admin/env');
  check('a dropped token is not sent again', auth(last(t).init) === null);

  await t.api.unlockAdmin(TOKEN);
  answer = { status: 401, body: { detail: 'Authentication required' } };
  await t.api.apiFetch('/api/admin/env');
  check('a 401 from the gate drops the token (apiFetch)', t.api.adminAccess().unlocked === false);

  await t.api.unlockAdmin(TOKEN);
  t.events.length = 0;
  t.api.lockAdmin();
  check('Lock drops the token', t.api.adminAccess().unlocked === false && t.events.join() === 'locked');
  answer = { status: 200, body: {} };
  await t.api.get('/api/admin/env');
  check('nothing is sent after Lock', auth(last(t).init) === null);
}

// ── 4. A refused admin route asks for the unlock, on an open install only ────
{
  const t = tab(() => ({ status: 403, body: { detail: NEEDED } }));
  t.api.setAdminContext({ open_edge: true, admin_token_configured: true });
  await t.api.get('/api/containers/status').catch(() => {});
  check('open install: the app is asked to offer the unlock', t.events.join() === 'needed');
  await t.api.apiFetch('/api/vault/status');
  check('open install: a raw fetch asks too', t.events.join() === 'needed,needed');

  const gated = tab(() => ({ status: 403, body: { detail: 'Installation administrator required' } }));
  gated.api.setAdminContext({ open_edge: false });
  await gated.api.get('/api/containers/status').catch(() => {});
  check('a gated install is not offered the unlock', gated.events.length === 0);
}

// ── 5. Event streams ─────────────────────────────────────────────────────────
{
  const chunks = ['data: {"event":"step","message":"pull"}\n\ndata: {"event"', ':"done"}\n\n', 'data: null\n\n'];
  const stream = () => {
    let i = 0;
    return { getReader: () => ({ read: async () => (i < chunks.length
      ? { value: new TextEncoder().encode(chunks[i++]), done: false } : { value: undefined, done: true }) }) };
  };
  const t = tab(server((url) => (url.includes('/progress') ? { status: 200, stream: stream() } : null)));
  t.api.setAdminContext({ open_edge: true, admin_token_configured: true });

  t.api.eventStream('/api/containers/deploy/d1/progress');
  check('locked: the stream is an EventSource', t.seen.sources.join() === '/api/containers/deploy/d1/progress');

  await t.api.unlockAdmin(TOKEN);
  const got = [];
  let ended = 0;
  const src = t.api.eventStream('/api/containers/deploy/d2/progress');
  src.onmessage = (e) => got.push(JSON.parse(e.data));
  src.onerror = () => { ended += 1; };
  for (let i = 0; i < 10; i++) await settle();
  check('unlocked: no EventSource is opened', t.seen.sources.length === 1);
  check('unlocked: the stream request carries the bearer', auth(last(t).init) === `Bearer ${TOKEN}`);
  check('unlocked: the stream URL carries no token', !last(t).url.includes(TOKEN));
  check('unlocked: events arrive in order, across chunk borders',
    JSON.stringify(got) === JSON.stringify([{ event: 'step', message: 'pull' }, { event: 'done' }, null]));
  check('unlocked: the end of the stream is reported once', ended === 1);

  const closed = t.api.eventStream('/api/containers/deploy/d3/progress');
  let late = 0;
  closed.onmessage = () => { late += 1; };
  closed.onerror = () => { late += 1; };
  closed.close();
  for (let i = 0; i < 10; i++) await settle();
  check('a closed stream stays silent', late === 0);
}

// ── 6. The dialog, the sidebar control and the notice ────────────────────────
function page(access, api = {}) {
  const dom = makeDom();
  dom.fixed['admin-access'] = dom.element();
  dom.fixed['admin-access'].hidden = true;
  const toasts = [];
  const toast = { success: (m) => toasts.push(['success', m]), info: (m) => toasts.push(['info', m]), error: (m) => toasts.push(['error', m]) };
  const ui = loadAdminUnlock({ document: dom.document, access: () => access, api, toast });
  const find = (id) => dom.document.body.children.find((k) => k.id === id) || null;
  return { dom, ui, toasts, find, box: dom.fixed['admin-access'], roots: dom.document.body.children };
}

{
  const p = page({ open: false, tokenConfigured: false, unlocked: false });
  p.ui.renderControl();
  check('gated install: the sidebar control stays hidden', p.box.hidden === true && p.box.innerHTML === '');
}

{
  const access = { open: true, tokenConfigured: true, unlocked: false };
  let subscriber = null;
  const given = [];
  let accept = false;
  const locks = [];
  const p = page(access, {
    onAdminAccess: (cb) => { subscriber = cb; return () => {}; },
    unlockAdmin: async (value) => {
      given.push(value);
      if (!accept) throw new Error('That is not the admin token of this install.');
      access.unlocked = true;
    },
    lockAdmin: () => { locks.push(1); access.unlocked = false; },
  });
  let changes = 0;
  p.ui.init({ onChange: () => { changes += 1; } });
  check('open install: the control is shown', p.box.hidden === false);
  check('open install: the control offers the unlock',
    p.box.innerHTML.includes('Unlock installation administration') && p.box.innerHTML.includes('Locked.'));

  subscriber('needed');
  const notice = p.find('admin-notice');
  check('a refused route shows the notice', !!notice);
  check('the notice names both ways forward',
    !!notice && notice.innerHTML.includes('AGD_ADMIN_TOKEN') && notice.innerHTML.includes('AGD_AUTH_MODE=local'));
  check('the notice offers the unlock', !!notice && notice.innerHTML.includes('id="admin-notice-unlock"'));
  subscriber('needed');
  check('one notice at a time', p.roots.filter((k) => k.id === 'admin-notice').length === 1);

  // The dialog: one password field, nothing kept in the page after it closes.
  const opened = p.ui.openDialog();
  const dialog = p.roots.find((k) => k.className === 'modal');
  const input = dialog.querySelector('#admin-unlock-token');
  check('the dialog has one password field', dialog.querySelectorAll('input').length === 1 && input.type === 'password');
  check('the field is not offered to autofill', input.tag.attrs.autocomplete === 'off');
  check('the dialog says where the token is kept', dialog.innerHTML.includes("this page's memory only"));
  check('a second request joins the open dialog', p.ui.openDialog() === opened);

  input.value = 'a-wrong-guess';
  await dialog.querySelector('#admin-unlock-form').fire('submit');
  check('the field value goes to unlockAdmin', given.join() === 'a-wrong-guess');
  check('a wrong token: the dialog stays and says so',
    p.roots.includes(dialog) && dialog.querySelector('#admin-unlock-error').textContent.includes('not the admin token'));
  check('a wrong token: the field is cleared', input.value === '');

  accept = true;
  input.value = TOKEN;
  await dialog.querySelector('#admin-unlock-form').fire('submit');
  check('an accepted token closes the dialog', (await opened) === true && !p.roots.includes(dialog));
  check('an accepted token: the field is cleared', input.value === '');
  check('the token is not left in the page', p.roots.every((k) => !k.innerHTML.includes(TOKEN)) && !p.box.innerHTML.includes(TOKEN));

  subscriber('unlocked');
  check('unlocked: the notice goes away', p.find('admin-notice') === null);
  check('unlocked: the control offers Lock', p.box.innerHTML.includes('id="admin-lock-btn"') && p.box.innerHTML.includes('Unlocked'));
  check('unlocked: the app renders again', changes === 1);
  check('unlocked: a toast says so', p.toasts.some(([kind, m]) => kind === 'success' && m.includes('unlocked')));

  await p.box.querySelector('#admin-lock-btn').fire('click');
  check('Lock calls lockAdmin', locks.length === 1);
  subscriber('locked');
  check('locked: the control offers the unlock again', p.box.innerHTML.includes('id="admin-unlock-btn"') && changes === 2);

  subscriber('rejected');
  check('a refused token is reported', p.toasts.some(([kind, m]) => kind === 'error' && m.includes('refused')));

  // Dismissed by hand: the notice stays away until the next unlock.
  subscriber('needed');
  await p.find('admin-notice').querySelector('#admin-notice-dismiss').fire('click');
  subscriber('needed');
  check('a dismissed notice does not come back', p.find('admin-notice') === null);

  // Cancel resolves false and removes the dialog.
  const again = p.ui.openDialog();
  const second = p.roots.find((k) => k.className === 'modal');
  second.querySelector('#admin-unlock-token').value = 'typed-then-cancelled';
  await second.querySelector('#admin-unlock-cancel').fire('click');
  check('Cancel closes the dialog and clears the field',
    (await again) === false && !p.roots.includes(second) && second.querySelector('#admin-unlock-token').value === '');
}

{
  // No admin token on the server: nothing to type, the page says what to set.
  const access = { open: true, tokenConfigured: false, unlocked: false };
  let subscriber = null;
  const p = page(access, { onAdminAccess: (cb) => { subscriber = cb; return () => {}; } });
  p.ui.init();
  check('no token configured: the control offers no unlock', !p.box.innerHTML.includes('<button'));
  check('no token configured: the control names both settings',
    p.box.innerHTML.includes('AGD_ADMIN_TOKEN') && p.box.innerHTML.includes('AGD_AUTH_MODE=local'));
  subscriber('needed');
  const notice = p.find('admin-notice');
  check('no token configured: the notice offers no unlock', !!notice && !notice.innerHTML.includes('admin-notice-unlock'));
  check('no token configured: the notice says the token is not set',
    !!notice && notice.innerHTML.includes('has no admin token') && notice.innerHTML.includes('Set AGD_ADMIN_TOKEN')
    && notice.innerHTML.includes('AGD_AUTH_MODE=local'));
  const { ways } = p.ui.waysForward();
  check('two ways forward', ways.length === 2);
}

{
  // While the setup wizard is open it explains the lock itself; no second notice on top.
  const access = { open: true, tokenConfigured: true, unlocked: false };
  let subscriber = null;
  const p = page(access, { onAdminAccess: (cb) => { subscriber = cb; return () => {}; } });
  p.dom.fixed['wizard-modal'].classList.remove('hidden');
  p.ui.init();
  subscriber('needed');
  check('wizard open: no notice over it', p.find('admin-notice') === null);
}

// ── Source rules ─────────────────────────────────────────────────────────────
{
  const strip = (src) => src.split('\n').filter((l) => !/^\s*(\/\/|\*|\/\*)/.test(l)).join('\n');
  const code = strip(apiRaw);
  const section = code.slice(code.indexOf('let _adminToken'), code.indexOf('async function api('));
  check('api.js: the token section never touches storage', !/localStorage|sessionStorage|document\.cookie/.test(section));
  check('api.js: the token section never logs', !/console\./.test(section));
  check('api.js: the WebSocket section does not read the token', !code.slice(code.indexOf('let ws = null')).includes('_adminToken'));
  check('api.js: the token is not exported',
    !/export\s+(let|const|var)\s+_adminToken|export\s*\{[^}]*_adminToken/.test(apiRaw) && /\nlet _adminToken = '';/.test(apiRaw));
  const ui = strip(componentRaw);
  check('admin-unlock.js: no storage, cookie or console',
    !/localStorage|sessionStorage|document\.cookie|console\./.test(ui));
  check('admin-unlock.js: the field is a password input', /<input type="password" id="admin-unlock-token"/.test(ui));
}

report();
