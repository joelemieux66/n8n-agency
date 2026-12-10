/**
 * Path routing: maps between a view (+ its state-like options) and a URL.
 *
 * Pure functions only: no DOM, no history, no fetch. app.js owns the history
 * calls; this module only decides what a URL means and what URL a view gets.
 *
 *   /dashboard              dashboard (main)       /dashboard/<id>   a custom dashboard
 *   /workflows              workflows              /workflows/<id>   select a workflow
 *   /workflows?filter=all   workflows, all (not just active)
 *   /observe?workflow=<id>&name=<name>             traces filtered to one workflow
 *   /agents/<tab>?agent=<id>                       agents hub tab, preselected agent
 *   /llm-cost/<tab>                                LLM cost tab
 *   /notes?path=<path>                             a note
 *   /settings/<tab>                                a settings tab
 *   /community/<module_id>                         a community module view
 *   /<view>                                        any other view
 *
 * Every view URL also carries the workspace as `?ws=<id>`; fleet-wide is
 * `ws=all`. `wsOf` reads it and `withWs` writes it. A URL without `ws` says
 * nothing about the workspace and the browser's stored one applies.
 *
 * One-shot actions (agents `run`, containers `quickdeploy` / `openDeploy`) are
 * never written to the URL: a refresh or a back step must not re-run them.
 */

// Lookup table with no prototype: `/constructor` or `/__proto__` finds nothing.
const table = (entries) => Object.freeze(Object.assign(Object.create(null), entries));

// Names that open a Settings tab (name → tab). None has a sidebar entry.
export const SETTINGS_SHORTCUTS = table({
  'plugins': 'modules',
});

const enc = (s) => encodeURIComponent(String(s));

function withQuery(path, params) {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && v !== '') q.set(k, String(v));
  }
  const s = q.toString();
  return s ? `${path}?${s}` : path;
}

/** The workspace id a query string names, or null when it names none. */
export function wsOf(search) {
  const ws = (new URLSearchParams(search || '').get('ws') || '').trim();
  return ws || null;
}

/** `url` (path + query) with `ws` set to the workspace, last in the query. An empty id removes it. */
export function withWs(url, ws) {
  const [path, query] = String(url).split('?');
  const q = new URLSearchParams(query || '');
  q.delete('ws');
  if (ws) q.set('ws', String(ws));
  const s = q.toString();
  return s ? `${path}?${s}` : path;
}

/** Canonical URL (path + query) for a view and its options, without the workspace. */
export function toUrl(view, opts) {
  const o = opts || {};
  if (SETTINGS_SHORTCUTS[view]) return `/settings/${enc(SETTINGS_SHORTCUTS[view])}`;
  if (typeof view === 'string' && view.startsWith('community:')) {
    return `/community/${enc(view.slice('community:'.length))}`;
  }
  switch (view) {
    case 'dashboard':
      return o.dashboardId && o.dashboardId !== 'main' ? `/dashboard/${enc(o.dashboardId)}` : '/dashboard';
    case 'workflows':
      if (o.selectId) return `/workflows/${enc(o.selectId)}`;
      return withQuery('/workflows', { filter: o.filter === 'all' ? 'all' : '' });
    case 'observe':
      return withQuery('/observe', { workflow: o.workflowId, name: o.workflowId ? o.workflowName : '' });
    case 'agents':
      return withQuery(o.tab ? `/agents/${enc(o.tab)}` : '/agents', { agent: o.agentId });
    case 'llm-cost':
      return o.tab ? `/llm-cost/${enc(o.tab)}` : '/llm-cost';
    case 'notes':
      return withQuery('/notes', { path: o.path });
    case 'settings':
      return o.tab ? `/settings/${enc(o.tab)}` : '/settings';
    default:
      return `/${enc(view)}`;
  }
}

/**
 * What a URL means: { view, opts }. `opts` is null when the URL carries none.
 * Unknown first segments come back as { view: <segment> }; the caller checks
 * whether such a view exists.
 */
export function parse(pathname, search) {
  const q = new URLSearchParams(search || '');
  let segs;
  try {
    segs = String(pathname || '/').split('/').filter(Boolean).map(decodeURIComponent);
  } catch {
    return { view: 'dashboard', opts: null };
  }
  if (!segs.length || (segs.length === 1 && segs[0] === 'index.html')) return { view: 'dashboard', opts: null };
  const [head, sub] = segs;
  if (SETTINGS_SHORTCUTS[head]) return { view: 'settings', opts: { tab: SETTINGS_SHORTCUTS[head] } };
  const opts = {};
  switch (head) {
    case 'community':
      return sub ? { view: `community:${sub}`, opts: null } : { view: 'dashboard', opts: null };
    case 'dashboard':
      if (sub) opts.dashboardId = sub;
      break;
    case 'workflows':
      if (sub) opts.selectId = sub;
      else if (q.get('filter') === 'all') opts.filter = 'all';
      break;
    case 'observe':
      if (q.get('workflow')) {
        opts.workflowId = q.get('workflow');
        opts.workflowName = q.get('name') || '';
      }
      break;
    case 'agents':
      if (sub) opts.tab = sub;
      if (q.get('agent')) opts.agentId = q.get('agent');
      break;
    case 'llm-cost':
    case 'settings':
      if (sub) opts.tab = sub;
      break;
    case 'notes':
      if (q.get('path')) opts.path = q.get('path');
      break;
    default:
      break;
  }
  return { view: head, opts: Object.keys(opts).length ? opts : null };
}

// Option names an old hash link may carry as a query (`#workflows?selectId=abc`).
const HASH_OPTS = new Set(['dashboardId', 'selectId', 'filter', 'workflowId', 'workflowName', 'tab', 'agentId', 'path']);

/**
 * Old hash deep link (`#workflows`, `#settings`, `#plugins`) → path, or null
 * when the hash is not a view name. Plain `#` and in-page anchors stay null.
 * A query on the hash (`#workflows?selectId=abc`, `#errors?executionId=7`)
 * becomes view options where the router knows the name (`/workflows/abc`)
 * and stays a query parameter otherwise (`/errors?executionId=7`).
 */
export function fromHash(hash, isView) {
  const raw = String(hash || '').replace(/^#/, '').trim();
  const cut = raw.indexOf('?');
  const name = cut < 0 ? raw : raw.slice(0, cut);
  if (!name || !/^[a-z][a-z0-9:-]*$/i.test(name)) return null;
  if (!(SETTINGS_SHORTCUTS[name] || (isView && isView(name)))) return null;
  if (cut < 0) return toUrl(name, null);
  const opts = {};
  const rest = [];
  new URLSearchParams(raw.slice(cut + 1)).forEach((v, k) => {
    if (HASH_OPTS.has(k)) opts[k] = v; else rest.push([k, v]);
  });
  const [path, query] = toUrl(name, opts).split('?');
  const q = new URLSearchParams(query || '');
  for (const [k, v] of rest) if (!q.has(k)) q.append(k, v);
  const s = q.toString();
  return s ? `${path}?${s}` : path;
}

/** Same-origin path that the app may route without a page load. */
export function isAppPath(href) {
  return typeof href === 'string' && href.startsWith('/') && !href.startsWith('//') && !href.startsWith('/\\')
    && !/^\/(api|ws|login|invite|modules|js|css|fonts|brand|themes|vendor)(\/|$|\?)/.test(href);
}
