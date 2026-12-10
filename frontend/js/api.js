/**
 * API client + WebSocket connection for AgeniusDesk.
 */

const BASE = '';  // Same origin

// ── Workspace scope ─────────────────────────────────────────────────────────
//
// The scope is sent on every request. It starts as this browser's stored
// choice; app.js replaces it with the `?ws=` of the URL when the user can see
// that workspace, and keeps `ws` on every view URL. 'all' is fleet-wide, the
// behaviour before workspaces existed. It is a view scope, not a security
// boundary: any operator can switch.

const WORKSPACE_KEY = 'agd_workspace';
let _workspace = 'all';
try { _workspace = localStorage.getItem(WORKSPACE_KEY) || 'all'; } catch { /* private mode */ }

// Instance ids in the current scope, or null for fleet-wide. Set by the app
// after loading instances; live WebSocket events use it to drop out-of-scope rows.
let _scopeIds = null;

export const getWorkspace = () => _workspace;

export function setWorkspace(id) {
  _workspace = id || 'all';
  try { localStorage.setItem(WORKSPACE_KEY, _workspace); } catch { /* private mode */ }
}

export function setScopeIds(ids) { _scopeIds = ids === null ? null : new Set(ids); }

export function inScope(instanceId) {
  return _scopeIds === null || !instanceId || _scopeIds.has(instanceId);
}

// ── Installation administration on an open install ──────────────────────────
//
// Edge mode with the gate off: every caller is an operator, and the routes
// that need an installation administrator answer 403 without the
// AGD_ADMIN_TOKEN bearer. The token typed into the unlock dialog is held in
// `_adminToken` until the page is closed, reloaded or locked. It is sent as an
// Authorization header on this origin's /api/ requests and goes nowhere else:
// not into storage, a URL, the console or the WebSocket.

// The start of the 403 detail of a route that needs installation authority (backend/roles.py).
const ADMIN_REFUSALS = ['Installation administrator required', 'Installation identity required'];

let _adminToken = '';
let _admin = { open: false, tokenConfigured: false };  // from the auth block of /api/status
const _adminSubs = new Set();

function emitAdmin(reason) {
  for (const cb of [..._adminSubs]) {
    try { cb(reason); } catch { /* one listener never stops the others */ }
  }
}

// Whether `path` is an /api/ URL of this origin, read the way the browser resolves it.
function ownApi(path) {
  try {
    const url = new URL(path, location.origin);
    return url.origin === location.origin && url.pathname.startsWith('/api/');
  } catch {
    return false;
  }
}

// The header to add to a request for `path`, or null. A caller that sets its own Authorization keeps it.
function adminHeader(path, headers) {
  if (!_adminToken || !ownApi(path)) return null;
  if (headers && Object.keys(headers).some(k => k.toLowerCase() === 'authorization')) return null;
  return { Authorization: `Bearer ${_adminToken}` };
}

const isAdminRefusal = (detail) => typeof detail === 'string' && ADMIN_REFUSALS.some(p => detail.startsWith(p));

// A refused request: drop a token the server did not accept, or tell the app an unlock would help.
function noteRefusal(status, detail, sentToken) {
  const refused = status === 403 && isAdminRefusal(detail);
  if (sentToken && (refused || (status === 401 && detail === 'Authentication required'))) {
    _adminToken = '';
    invalidate();
    emitAdmin('rejected');
  } else if (refused && _admin.open) {
    emitAdmin('needed');
  }
}

/** Takes the `auth` block of /api/status (or /api/auth/state). */
export function setAdminContext(auth) {
  _admin = { open: !!(auth && auth.open_edge), tokenConfigured: !!(auth && auth.admin_token_configured) };
}

/** { open, tokenConfigured, unlocked }: booleans only, the token never leaves this module. */
export const adminAccess = () => ({ ..._admin, unlocked: !!_adminToken });

/** cb(reason): 'needed' | 'unlocked' | 'locked' | 'rejected'. Returns the unsubscribe function. */
export function onAdminAccess(cb) {
  _adminSubs.add(cb);
  return () => _adminSubs.delete(cb);
}

/** Checks the token with the server and holds it for this page. Throws when it is not the admin token. */
export async function unlockAdmin(token) {
  const value = String(token == null ? '' : token).trim();
  if (!value) throw new Error('Enter the admin token.');
  let state = {};
  try {
    const resp = await fetch(`${BASE}/api/auth/state`, { headers: { Authorization: `Bearer ${value}` }, cache: 'no-store' });
    if (resp.ok) state = await resp.json();
  } catch {
    throw new Error('Could not reach the server to check the token.');
  }
  if (!state.install_admin) throw new Error('That is not the admin token of this install.');
  _adminToken = value;
  invalidate();
  emitAdmin('unlocked');
}

export function lockAdmin() {
  if (!_adminToken) return;
  _adminToken = '';
  invalidate();
  emitAdmin('locked');
}

// ── HTTP ────────────────────────────────────────────────────────────────────

/**
 * fetch() for a view that needs the raw Response (a download, a stream, its own
 * error handling). Adds the admin bearer while unlocked; `init.headers` is a plain object.
 */
export async function apiFetch(path, init = {}) {
  const bearer = adminHeader(path, init.headers);
  const resp = await fetch(`${BASE}${path}`, bearer ? { ...init, headers: { ...init.headers, ...bearer } } : init);
  if (resp.status === 401 || resp.status === 403) {
    const body = await resp.clone().json().catch(() => ({}));
    noteRefusal(resp.status, body.detail, !!bearer);
  }
  return resp;
}

/**
 * A server-sent event stream with the EventSource members the views use:
 * `onmessage`, `onerror`, `close()`. EventSource cannot send a header, so while
 * the admin token is held the stream is read with fetch. It does not reconnect.
 */
export function eventStream(path) {
  if (!adminHeader(path, null)) return new EventSource(`${BASE}${path}`);
  const abort = new AbortController();
  let closed = false;
  const stream = { onmessage: null, onerror: null, close() { closed = true; abort.abort(); } };
  const fail = (e) => { if (!closed && stream.onerror) stream.onerror(e); };
  (async () => {
    try {
      const resp = await apiFetch(path, { headers: { Accept: 'text/event-stream' }, signal: abort.signal });
      if (!resp.ok || !resp.body) throw new Error(`HTTP ${resp.status}`);
      const reader = resp.body.getReader();
      const decoder = new TextDecoder();
      let buffer = '';
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true }).replace(/\r\n?/g, '\n');
        let cut;
        while ((cut = buffer.indexOf('\n\n')) !== -1) {
          const block = buffer.slice(0, cut);
          buffer = buffer.slice(cut + 2);
          const data = block.split('\n').filter(l => l.startsWith('data:'))
            .map(l => l.slice(5).replace(/^ /, '')).join('\n');
          if (data && !closed && stream.onmessage) stream.onmessage({ data });
        }
      }
      fail(new Error('stream ended'));
    } catch (e) {
      fail(e);
    }
  })();
  return stream;
}

export async function api(path, options = {}) {
  const bearer = adminHeader(path, options.headers);
  // Spread options first: a caller's `headers` adds to the defaults instead of replacing them.
  const resp = await fetch(`${BASE}${path}`, {
    ...options,
    headers: { 'Content-Type': 'application/json', 'X-AGD-Workspace': _workspace, ...options.headers, ...bearer },
  });
  // A workspace deleted in another tab would otherwise 400 every request and
  // leave the UI stuck. Fall back to fleet-wide once and retry.
  if (resp.status === 400 && _workspace !== 'all') {
    const body = await resp.clone().json().catch(() => ({}));
    if (String(body.detail || '').startsWith('Unknown workspace')) {
      setWorkspace('all');
      setScopeIds(null);
      return api(path, options);
    }
  }
  if (!resp.ok) {
    const body = await resp.json().catch(() => ({}));
    const detail = body.detail;
    // Accounts mode: a session-less call answers 401 login_required; go to the login page once.
    if (resp.status === 401 && detail === 'login_required' && !location.pathname.startsWith('/login')) {
      location.href = `/login?next=${encodeURIComponent(location.pathname + location.search + location.hash)}`;
      return new Promise(() => {});
    }
    // The organization requires a second factor: only the account page (auth routes) is reachable until enrolled.
    if (resp.status === 403 && detail === 'mfa_enrollment_required' && !location.pathname.startsWith('/settings')) {
      goSettings('account');
    }
    noteRefusal(resp.status, detail, !!bearer);
    const message = (detail && typeof detail === 'object')
      ? (detail.message || detail.detail || `HTTP ${resp.status}`)
      : (detail || `HTTP ${resp.status}`);
    const err = new Error(message);
    err.status = resp.status;
    err.detail = detail;
    if (detail && typeof detail === 'object') err.errorClass = detail.error_class || 'generic';
    throw err;
  }
  // Age of server-cached n8n data in this answer (backend/modules/n8n_proxy/cache.py).
  const serverAge = Number(resp.headers.get('X-AGD-Cache-Age'));
  if (Number.isFinite(serverAge) && serverAge > 0) _serverAge.set(path, serverAge);
  else _serverAge.delete(path);
  return resp.json();
}

// A refused page is replaced by the Settings tab, not followed by it: Back
// then leaves the refused page behind instead of bouncing forward again.
function goSettings(tab) {
  if (window.__nav) window.__nav('settings', { tab }, 'replace');
  else location.replace(`/settings/${tab}`);
}

// ── Read cache (stale-while-revalidate) ─────────────────────────────────────
//
// In memory only: a reload or sign-out starts empty, so nothing outlives the
// session or crosses accounts. Keys carry the workspace, so switching scope
// never shows another scope's rows.
//
// - get(path): network, but identical requests already in flight share one
//   fetch. Every caller gets its own parsed copy (views sort in place).
//   Answers are not kept.
// - cachedGet(path, { onUpdate, live }): a revisit gets the last answer at
//   once and the view refreshes in the background; onUpdate(data) runs only if
//   the answer changed and live() still holds. Opt-in per view loader.
// - post/put/patch/del drop the cached reads they can affect.
// - Answers are numbered in request order. An older answer that lands after a
//   newer one (a Refresh overtaking a slow load) is not kept, and its caller
//   gets the newer one.
// - While the tab is hidden nothing revalidates; on return, live views catch up.

const FRESH_MS = 10_000;          // reuse without asking the server
const MAX_STALE_MS = 5 * 60_000;  // older than this: load before painting
const _cache = new Map();         // key -> { text, at, age (server cache s), stale, seq }
const _inflight = new Map();      // key -> { p: Promise<text>, dead, seq }
const _subs = new Map();          // key -> { onUpdate, live }, newest last
const _serverAge = new Map();     // path -> seconds
const _refreshing = new Set();    // keys revalidating in the background

const keyOf = (path) => `${_workspace}|${path}`;
const pathOf = (key) => key.slice(key.indexOf('|') + 1);

const MAX_ENTRIES = 200;
const MAX_SUBS = 50;
let _seq = 0;                     // request order; per key the highest answer wins

// `store`: keep the answer for cachedGet. Plain get() only shares in-flight
// fetches; it does not keep answers (secrets, session, details stay out).
function fetchText(path, { force = false, store = false } = {}) {
  const key = keyOf(path);
  const running = _inflight.get(key);
  if (!force && running && !running.dead) {
    if (store) running.store = true;
    return running.p;
  }
  // A fetch that started before a write is marked dead by invalidate(): it
  // neither fills the cache nor is shared with callers that come after the write.
  const run = { p: null, dead: false, store, seq: ++_seq };
  const p = api(path, force ? { headers: { 'Cache-Control': 'no-cache' } } : {})
    .then(data => {
      const text = JSON.stringify(data);
      const kept = _cache.get(key);
      // A request that started later has already answered: its answer stands.
      if (!run.dead && kept && kept.seq > run.seq) return kept.text;
      // Keep it when a cachedGet asked, or refresh an answer already kept.
      if (!run.dead && (run.store || kept)) {
        _cache.delete(key);  // re-insert: Map order is age order
        _cache.set(key, { text, at: Date.now(), age: _serverAge.get(path) || 0, stale: false, seq: run.seq });
        if (_cache.size > MAX_ENTRIES) _cache.delete(_cache.keys().next().value);
      }
      return text;
    })
    .finally(() => { if (_inflight.get(key)?.p === p) _inflight.delete(key); });
  run.p = p;
  _inflight.set(key, run);
  return p;
}

export const get = (path) => fetchText(path).then(JSON.parse);

function revalidate(key) {
  if (_refreshing.has(key) || document.hidden) return;
  const before = _cache.get(key)?.text;
  _refreshing.add(key);
  notifyFreshness();
  fetchText(pathOf(key), { store: true })
    .then(text => {
      const sub = _subs.get(key);
      if (text !== before && sub && sub.live()) sub.onUpdate(JSON.parse(text));
    })
    .catch(() => { /* the stale answer stays on screen; the next visit retries */ })
    .finally(() => { _refreshing.delete(key); notifyFreshness(); });
}

// One subscriber per key. Subscribers whose view is gone are dropped, and the
// oldest go once there are more than MAX_SUBS (one key per search string adds up).
function subscribe(key, sub) {
  _subs.delete(key);
  for (const [k, s] of _subs) if (!s.live()) _subs.delete(k);
  _subs.set(key, sub);
  if (_subs.size > MAX_SUBS) _subs.delete(_subs.keys().next().value);
}

// True when a read of `path` is cached and still young enough for cachedGet to answer at once.
export function hasCached(path) {
  const hit = _cache.get(keyOf(path));
  return !!hit && Date.now() - hit.at < MAX_STALE_MS;
}

export async function cachedGet(path, { onUpdate = null, live = () => true, force = false } = {}) {
  const key = keyOf(path);
  if (onUpdate) subscribe(key, { onUpdate, live });
  if (force) return JSON.parse(await fetchText(path, { force: true, store: true }));
  const hit = _cache.get(key);
  const age = hit ? Date.now() - hit.at : Infinity;
  if (hit && age < MAX_STALE_MS) {
    if (hit.stale || age >= FRESH_MS) revalidate(key);
    return JSON.parse(hit.text);
  }
  return JSON.parse(await fetchText(path, { store: true }));
}

// What a write can change. Unlisted writes drop every cached read. A third
// entry reads the answer (null when the write failed) and says whether to drop.
const WRITE_SCOPES = [
  // Runs on every Dashboard and Errors visit; most runs store nothing.
  ['/api/errors/sync', ['/api/errors', '/api/insights'], res => !res || res.synced > 0],
  ['/api/errors', ['/api/errors', '/api/insights', '/api/n8n']],
  ['/api/insights', ['/api/insights']],
  ['/api/llm-cost', ['/api/llm-cost']],
  ['/api/queues', ['/api/queues']],
  ['/api/notes', ['/api/notes']],
];

export function invalidate(prefixes = null) {
  const hit = (key) => !prefixes || prefixes.some(p => pathOf(key).startsWith(p));
  for (const key of [..._cache.keys()]) if (hit(key)) _cache.delete(key);
  for (const [key, run] of _inflight) if (hit(key)) run.dead = true;
  notifyFreshness();
}

function afterWrite(path, res) {
  const rule = WRITE_SCOPES.find(([p]) => path.startsWith(p));
  if (rule && rule[2] && !rule[2](res)) return;
  invalidate(rule ? rule[1] : null);
}

function write(path, options) {
  return api(path, options).then(
    res => { afterWrite(path, res); return res; },
    err => { afterWrite(path, null); throw err; },
  );
}

export const post = (path, body) => write(path, { method: 'POST', body: JSON.stringify(body) });
export const put = (path, body) => write(path, { method: 'PUT', body: JSON.stringify(body) });
export const patch = (path, body) => write(path, { method: 'PATCH', body: JSON.stringify(body) });
export const del = (path) => write(path, { method: 'DELETE' });

// Live events that make cached reads out of date: mark them stale so the next
// read paints at once and refreshes.
const EVENT_SCOPES = {
  error: ['/api/errors', '/api/insights', '/api/n8n/executions', '/api/n8n/fleet'],
  n8n_event: ['/api/n8n/executions', '/api/n8n/workflows', '/api/n8n/fleet'],
  'otel:silent': ['/api/n8n/executions'],
  'queues:sample': ['/api/queues'],
  'llm_cost:update': ['/api/llm-cost'],
};

function markStale(prefixes) {
  for (const [key, entry] of _cache) {
    if (prefixes.some(p => pathOf(key).startsWith(p))) entry.stale = true;
  }
}

// A setInterval that skips its ticks while the tab is hidden. Clear it with clearInterval.
export function pollWhileVisible(fn, ms) {
  return setInterval(() => { if (!document.hidden) fn(); }, ms);
}

// POST /api/errors/sync for the active instance, at most once a minute per
// instance. Resolves to null when skipped. `force` is the Sync button.
const SYNC_EVERY_MS = 60000;
const _lastSync = new Map();  // active instance URL → time of the last sync

export async function syncErrors({ force = false } = {}) {
  const key = window.__n8nUrl || '';
  const last = _lastSync.get(key) || 0;
  if (!force && Date.now() - last < SYNC_EVERY_MS) return null;
  _lastSync.set(key, Date.now());
  try {
    return await post('/api/errors/sync');
  } catch (e) {
    _lastSync.set(key, last);
    throw e;
  }
}

document.addEventListener('visibilitychange', () => {
  if (document.hidden) return;
  for (const [key, sub] of _subs) {
    const hit = _cache.get(key);
    if (!sub.live()) { _subs.delete(key); continue; }
    if (hit && (hit.stale || Date.now() - hit.at >= FRESH_MS)) revalidate(key);
  }
});

// ── Freshness label ─────────────────────────────────────────────────────────
//
// mountFreshness(el, path) keeps a small "Updated 12s ago" / "Refreshing…"
// text in `el` while it is on the page. The age includes time the data spent
// in the server's n8n cache.

const _labels = new Set();  // { el, paths }

function ageText(seconds) {
  if (seconds < 5) return 'Updated just now';
  if (seconds < 90) return `Updated ${Math.round(seconds)}s ago`;
  return `Updated ${Math.round(seconds / 60)} min ago`;
}

function paintLabel(label) {
  const keys = label.paths.map(keyOf);
  if (keys.some(k => _refreshing.has(k))) { label.el.textContent = 'Refreshing…'; return; }
  const entries = keys.map(k => _cache.get(k)).filter(Boolean);
  if (!entries.length) { label.el.textContent = ''; return; }
  const oldest = Math.max(...entries.map(e => (Date.now() - e.at) / 1000 + (e.age || 0)));
  label.el.textContent = ageText(oldest);
}

function notifyFreshness() {
  for (const label of _labels) {
    if (!label.el.isConnected) _labels.delete(label);
    else paintLabel(label);
  }
}

export function mountFreshness(el, paths) {
  if (!el) return;
  const label = { el, paths: Array.isArray(paths) ? paths : [paths] };
  _labels.add(label);
  paintLabel(label);
}

setInterval(() => { if (!document.hidden && _labels.size) notifyFreshness(); }, 5000);

// ── WebSocket ───────────────────────────────────────────────────────────────

let ws = null;
let reconnectTimer = null;
const listeners = new Map();  // event -> Set<callback>

export function onEvent(event, callback) {
  if (!listeners.has(event)) listeners.set(event, new Set());
  listeners.get(event).add(callback);
  return () => listeners.get(event).delete(callback);
}

function dispatch(event, data) {
  const cbs = listeners.get(event);
  if (cbs) cbs.forEach(cb => cb(data));
}

export function connectWS() {
  if (ws && ws.readyState <= 1) return;

  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  ws = new WebSocket(`${proto}://${location.host}/ws`);

  ws.onopen = () => {
    dispatch('ws:connected', null);
    if (reconnectTimer) { clearTimeout(reconnectTimer); reconnectTimer = null; }
  };

  ws.onmessage = (evt) => {
    try {
      const msg = JSON.parse(evt.data);
      if (EVENT_SCOPES[msg.event]) markStale(EVENT_SCOPES[msg.event]);
      dispatch(msg.event, msg.data);
    } catch { /* ignore malformed */ }
  };

  ws.onclose = () => {
    dispatch('ws:disconnected', null);
    reconnectTimer = setTimeout(connectWS, 3000);
  };

  ws.onerror = () => ws.close();
}

export function disconnectWS() {
  if (reconnectTimer) clearTimeout(reconnectTimer);
  if (ws) ws.close();
}
