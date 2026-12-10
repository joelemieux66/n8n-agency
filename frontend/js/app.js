/**
 * AgeniusDesk — Main application entry point.
 */

import { get, post, connectWS, onEvent, getWorkspace, setWorkspace, setScopeIds, setAdminContext } from './api.js';
import { loadTheme, setActiveTheme, getCurrentTheme } from './themes.js';
import * as adminUnlock from './components/admin-unlock.js';
import * as modal from './components/modal.js';
import * as toast from './components/toast.js';
import { esc, attr, jsStr } from './lib/html.js';
import { secretField, invalidateRefsCache } from './components/secretfield.js';

import * as wizard from './wizard.js';
import * as onboarding from './onboarding/index.js';
import * as dashboardView from './views/dashboard.js';
import * as workflowsView from './views/workflows.js';
import * as promoteView from './views/promote.js';
import * as templatesView from './views/templates.js';
import * as errorsView from './views/errors.js';
import * as activityView from './views/activity.js';
import * as llmCostView from './views/llm-cost.js';
import * as importView from './views/import.js';
import * as backupView from './views/backup.js';
import * as fleetHealthView from './views/fleet-health.js';
import * as codelabView from './views/codelab.js';
import * as assistantView from './views/assistant.js';
import * as settingsView from './views/settings.js';
import * as adminView from './views/admin.js';
import * as secretsView from './views/secrets.js';
import * as notesView from './views/notes.js';
import * as insightsView from './views/insights.js';
import * as knowledgeView from './views/knowledge.js';
import * as agentsHubView from './views/agents-hub.js';
import * as containersView from './views/containers.js';
import * as observabilityView from './views/observability.js';
import * as reliabilityView from './views/reliability.js';
import * as queuesView from './views/queues.js';

import { loadCommunityModules } from './community-modules.js';
import * as router from './router.js';

// No prototype: a path such as `/constructor` must not look like a view.
const views = Object.assign(Object.create(null), {
  dashboard: dashboardView,
  workflows: workflowsView,
  promote: promoteView,
  templates: templatesView,
  errors: errorsView,
  activity: activityView,
  'llm-cost': llmCostView,
  import: importView,
  backup: backupView,
  fleet: fleetHealthView,
  // The sidebar Code Lab is the n8n half; the agent half lives in Agents > Build.
  codelab: { render: (c) => codelabView.render(c, { surface: 'n8n' }) },
  assistant: assistantView,
  settings: settingsView,
  admin: adminView,
  secrets: secretsView,
  notes: notesView,
  insights: insightsView,
  knowledge: knowledgeView,
  agents: agentsHubView,
  containers: containersView,
  observe: observabilityView,
  reliability: reliabilityView,
  queues: queuesView,
});

// Community modules are loaded async on boot; their views merge into the
// `views` object below. Keys are namespaced as `community:{module_id}` so
// they can't collide with built-ins.
const communityReady = loadCommunityModules().then(communityViews => {
  Object.assign(views, communityViews);
  // Modules hidden in Settings stay hidden after a reload.
  applyModuleVisibility();
}).catch(() => { /* community views are optional */ });

let currentView = 'dashboard';

// ── Navigation ──────────────────────────────────────────────────────────────
//
// Path routing (History API). Every view has a URL (frontend/js/router.js):
// navigate() pushes it, back/forward re-renders from it, a refresh or a pasted
// link boots into it (the server answers any non-API path with index.html).
//
// `how`: 'push' (a user step, the default), 'replace' (a redirect or a
// correction, no new history entry) or 'none' (the URL already says it:
// back/forward, re-render after a workspace or instance switch).
//
// Every view URL carries the workspace as `?ws=<id>` (`ws=all` is fleet-wide),
// so a pasted link opens in the sender's workspace. The active instance is not
// on the URL: per session cookie (`agd_instance`) when signed in, one stored
// value in edge mode.

let _booted = false;    // the initial route has been rendered
let _renderedUrl = '';  // URL of the route on screen

const currentUrl = () => location.pathname + location.search;

function setUrl(url, how) {
  if (how === 'none' || url === currentUrl()) return;
  history[how === 'replace' ? 'replaceState' : 'pushState'](null, '', url);
}

// URL of a view in the current workspace.
const viewUrl = (viewName, opts) => router.withWs(router.toUrl(viewName, opts), getWorkspace());

// Workspace ids the user can switch to. Null until the list has loaded.
let _wsIds = null;

// A `ws` on the URL becomes the current workspace when the user can see it.
// Any other value is ignored: the workspace stays and the URL is rewritten to
// it. True when the workspace changed.
function adoptUrlWorkspace() {
  const ws = router.wsOf(location.search);
  if (!ws || ws === getWorkspace()) return false;
  if (ws !== 'all' && !(_wsIds && _wsIds.has(ws))) return false;
  setWorkspace(ws);
  return true;
}

async function navigate(viewName, opts, how = 'push') {
  // Shortcut names for a Settings tab are routes too (`/settings/<tab>`).
  if (router.SETTINGS_SHORTCUTS[viewName]) {
    return navigate('settings', { ...(opts || {}), tab: router.SETTINGS_SHORTCUTS[viewName] }, how);
  }
  const view = views[viewName];
  if (!view) return;
  const url = viewUrl(viewName, opts);
  // Before the first render the boot code owns the screen: only record the
  // target, init() renders whatever the URL says (e.g. a 403 redirect to Settings).
  if (!_booted) { setUrl(url, 'replace'); return; }
  setUrl(url, how);
  _renderedUrl = url;
  if (currentView && currentView !== viewName) window.__priorView = currentView;
  currentView = viewName;
  window.__currentView = viewName;
  // Stash opts for the target view to read on mount. Always reset (so stale
  // opts from a previous navigate call never leak into a sidebar click).
  window.__viewOpts = opts || null;
  highlightNav(viewName);
  if (viewName === 'dashboard' && window.__setActiveDashboard) window.__setActiveDashboard(opts?.dashboardId || 'main');
  // First-visit marker for onboarding milestones.
  try { localStorage.setItem(`agd_seen:${viewName}`, '1'); } catch { /* ignore */ }
  document.dispatchEvent(new CustomEvent('agd:view-changed', { detail: { view: viewName } }));
  await view.render(document.getElementById('app-content'));
  if (viewName === 'settings') {
    routeSettingsTabs();
    if (opts?.tab && window.__settingsTab) window.__settingsTab(opts.tab);
  }
  document.dispatchEvent(new CustomEvent('agd:view-rendered', { detail: { view: viewName } }));
}

// settings.js re-assigns window.__settingsTab on every render. Wrap it so a
// tab switch (tab button, __goSettings, any caller) moves the URL to
// /settings/<tab> without re-rendering the view.
function routeSettingsTabs() {
  const inner = window.__settingsTab;
  if (!inner || inner.__routed) return;
  const routed = (tab) => {
    inner(tab);
    if (currentView !== 'settings') return;
    const url = viewUrl('settings', { tab });
    setUrl(url, 'push');
    _renderedUrl = url;
  };
  routed.__routed = true;
  routed.__inner = inner;
  window.__settingsTab = routed;
}

function highlightNav(viewName) {
  document.querySelectorAll('.nav-btn[data-view]').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.view === viewName);
  });
  // The active item may sit in a collapsed group.
  revealActiveNavItem();
}

// Render whatever the address bar says. Unknown or switched-off views fall
// back to the dashboard and the URL is corrected in place.
async function routeFromLocation() {
  // Back, forward or a link can name another workspace: switch before rendering.
  const switched = adoptUrlWorkspace();
  if (switched) await Promise.all([loadWorkspaces(), loadInstances()]);
  const route = router.parse(location.pathname, location.search);
  if (route.view.startsWith('community:') && !views[route.view]) await communityReady;
  const url = currentUrl();
  // Same view, only the Settings tab differs: switch the tab, keep the view.
  if (!switched && _booted && route.view === 'settings' && currentView === 'settings' && window.__settingsTab?.__inner) {
    if (url === _renderedUrl) return;
    _renderedUrl = url;
    window.__settingsTab.__inner(route.opts?.tab || 'instances');
    return;
  }
  if (!switched && _booted && url === _renderedUrl) return;  // e.g. an in-page `#anchor` step
  if (!views[route.view] && !router.SETTINGS_SHORTCUTS[route.view]) {
    return navigate('dashboard', null, 'replace');
  }
  // Canonical spelling (`/` → `/dashboard`, the current workspace as `ws`)
  // without a new entry. Query parameters the router does not use (`?wizard`,
  // tracking) stay.
  const canon = new URL(router.toUrl(route.view, route.opts), location.origin);
  new URLSearchParams(location.search).forEach((v, k) => { if (!canon.searchParams.has(k)) canon.searchParams.append(k, v); });
  const canonical = router.withWs(canon.pathname + canon.search, getWorkspace());
  if (canonical !== url) setUrl(canonical, 'replace');
  return navigate(route.view, route.opts, 'none');
}

// Old `#view` links (bookmarks, other tabs, `href="#secrets"`): move them to
// the path form, replacing the hash entry rather than adding one.
function legacyHashUrl() {
  return router.fromHash(location.hash, (name) => !!views[name]);
}

window.addEventListener('popstate', () => {
  const legacy = legacyHashUrl();
  if (legacy) setUrl(legacy, 'replace');
  routeFromLocation();
});
window.addEventListener('hashchange', () => {
  const legacy = legacyHashUrl();
  if (!legacy) return;
  setUrl(legacy, 'replace');
  routeFromLocation();
});

// First-visit coachmark tours.
document.addEventListener('agd:view-rendered', e => onboarding.maybeRunTour(e.detail.view));
window.__replayTour = onboarding.replayTour;
window.__resetTips = onboarding.resetAllTips;
window.__setTipsEnabled = onboarding.setTipsEnabled;
window.__tipsEnabled = onboarding.tipsEnabled;

window.__nav = navigate;
window.__currentView = currentView;

// Navigate to settings and open a specific tab. Returns a promise so
// shortcut-button click handlers can restore their own .active highlight
// after navigate() has flipped it to the Settings button.
window.__goSettings = (tab) => navigate('settings', tab ? { tab } : null);

// ── Nav: sidebar clicks and in-app links ────────────────────────────────────
//
// Contract with the sidebar markup (index.html, community-modules.js):
//   - any element `.nav-btn[data-view="<view>"]` is a nav entry; a click on it
//     navigates to that view, delegated from `document`, so entries added or
//     re-rendered later need no listener of their own;
//   - `<view>` is a key of `views` above or `community:<module_id>`;
//   - the entry whose data-view matches the route gets `.active`;
//   - an element that handles its own click calls stopPropagation()
//     (the Dashboard and Knowledge parents do);
//   - Ctrl/Cmd/Shift/middle click and the right-click menu open the view's
//     URL in a new tab.
// In view content, `<a href="/workflows/abc">` (a same-origin app path) is
// routed in place; anything else (target, download, /api, /login) loads normally.

function viewUrlFor(btn) {
  const viewName = btn?.dataset?.view;
  if (!viewName) return null;
  return viewUrl(viewName, null);
}

document.addEventListener('click', (e) => {
  const btn = e.target.closest?.('.nav-btn[data-view]');
  if (btn) {
    if (e.button !== 0) return;
    const url = viewUrlFor(btn);
    if (e.metaKey || e.ctrlKey || e.shiftKey) { e.preventDefault(); if (url) window.open(url, '_blank'); return; }
    navigate(btn.dataset.view);
    return;
  }
  const a = e.target.closest?.('a[href]');
  if (!a || e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
  if (a.target && a.target !== '_self') return;
  if (a.hasAttribute('download')) return;
  const href = a.getAttribute('href');
  if (!router.isAppPath(href)) return;
  const u = new URL(href, location.origin);
  const route = router.parse(u.pathname, u.search);
  if (!views[route.view] && !router.SETTINGS_SHORTCUTS[route.view]) return;
  // A link into another workspace loads the page, and the boot applies its `ws`.
  const linkWs = router.wsOf(u.search);
  if (linkWs && linkWs !== getWorkspace()) return;
  e.preventDefault();
  navigate(route.view, route.opts);
});

// Middle click on a nav entry: new tab, like a link.
document.addEventListener('auxclick', (e) => {
  if (e.button !== 1) return;
  const url = viewUrlFor(e.target.closest?.('.nav-btn[data-view]'));
  if (url) { e.preventDefault(); window.open(url, '_blank'); }
});

// Right-click "Open in new tab" context menu for nav entries.
(function () {
  let _menu = null;
  function _removeMenu() { if (_menu) { _menu.remove(); _menu = null; } }
  document.addEventListener('click', _removeMenu);
  document.addEventListener('keydown', e => { if (e.key === 'Escape') _removeMenu(); });

  document.addEventListener('contextmenu', e => {
    const btn = e.target.closest?.('.nav-btn[data-view]');
    const url = viewUrlFor(btn);
    if (!url) return;
    e.preventDefault();
    _removeMenu();
    _menu = document.createElement('div');
    _menu.style.cssText = `position:fixed;z-index:9999;left:${e.clientX}px;top:${e.clientY}px;background:var(--bg-elevated);border:1px solid var(--border);border-radius:6px;padding:4px 0;box-shadow:0 4px 16px rgba(0,0,0,.4);min-width:160px`;
    _menu.innerHTML = `
      <div class="nav-ctx-item" style="padding:7px 14px;font-size:13px;cursor:pointer;display:flex;align-items:center;gap:8px;color:var(--text-primary)">
        <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M18 13v6a2 2 0 01-2 2H5a2 2 0 01-2-2V8a2 2 0 012-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/></svg>
        Open in new tab
      </div>`;
    _menu.querySelector('.nav-ctx-item').addEventListener('click', () => {
      window.open(url, '_blank');
      _removeMenu();
    });
    document.body.appendChild(_menu);
    // Keep menu on screen.
    const r = _menu.getBoundingClientRect();
    if (r.right > window.innerWidth) _menu.style.left = `${e.clientX - r.width}px`;
    if (r.bottom > window.innerHeight) _menu.style.top = `${e.clientY - r.height}px`;
  });
})();

// Sub-tabs that live inside a view keep the URL in step (`/agents/<tab>`,
// `/llm-cost/<tab>`). Settings tabs go through routeSettingsTabs() instead.
// `replace`, not `push`: these views fall back to a tab remembered in
// localStorage, so a back step to their bare URL would show the wrong tab.
const VIEW_TABS = Object.assign(Object.create(null), {
  agents: ['.agents-hub-tabs .tab-btn[data-tab]', 'tab'],
  'llm-cost': ['.lc-tabs .tab-btn[data-lc-tab]', 'lcTab'],
});
document.addEventListener('click', (e) => {
  const spec = VIEW_TABS[currentView];
  if (!spec) return;
  const btn = e.target.closest?.(spec[0]);
  if (!btn || !document.getElementById('app-content')?.contains(btn)) return;
  const url = viewUrl(currentView, { tab: btn.dataset[spec[1]] });
  setUrl(url, 'replace');
  _renderedUrl = url;
});

// ── Nav: collapsible groups ──────────────────────────────────────────────────
//
// Each labelled group has a <button class="nav-group-toggle" aria-expanded>.
// State persists per group in localStorage `nav-collapsed`; a group with
// data-default-collapsed starts closed until the operator opens it once.

function setGroupCollapsed(groupEl, collapsed) {
  groupEl.classList.toggle('collapsed', collapsed);
  const toggle = groupEl.querySelector(':scope > .nav-group-toggle');
  if (toggle) toggle.setAttribute('aria-expanded', String(!collapsed));
}

function initNavCollapse() {
  let stored = {};
  try { stored = JSON.parse(localStorage.getItem('nav-collapsed') || '{}') || {}; } catch { stored = {}; }
  document.querySelectorAll('.nav-group[data-group]').forEach(groupEl => {
    const toggle = groupEl.querySelector(':scope > .nav-group-toggle');
    if (!toggle) return;
    const id = groupEl.dataset.group;
    const collapsed = id in stored ? !!stored[id] : groupEl.dataset.defaultCollapsed === 'true';
    setGroupCollapsed(groupEl, collapsed);
    toggle.addEventListener('click', () => {
      const next = !groupEl.classList.contains('collapsed');
      setGroupCollapsed(groupEl, next);
      stored[id] = next;
      try { localStorage.setItem('nav-collapsed', JSON.stringify(stored)); } catch { /* ignore */ }
    });
  });
}

// Opening a page that sits in a collapsed group (deep link, shortcut, another
// view's button) opens that group so the active item is visible. Not persisted.
function revealActiveNavItem() {
  const active = document.querySelector('#sidebar .nav-btn.active');
  const groupEl = active?.closest('.nav-group.collapsed');
  if (groupEl) setGroupCollapsed(groupEl, false);
}
document.addEventListener('agd:view-changed', () => requestAnimationFrame(revealActiveNavItem));

// Feature switches and module visibility hide items with an inline display:none.
// A group whose items are all hidden hides too, header included.
function syncEmptyNavGroups() {
  document.querySelectorAll('#sidebar .nav-group').forEach(groupEl => {
    const items = groupEl.querySelectorAll('.nav-btn[data-view], .nav-item-group');
    const anyVisible = [...items].some(el => el.style.display !== 'none' && !el.closest('[style*="display: none"]'));
    groupEl.hidden = items.length > 0 && !anyVisible;
    // A collapsed header shows how many pages it holds (CSS reads data-count).
    const toggle = groupEl.querySelector(':scope > .nav-group-toggle');
    if (toggle) {
      const visible = [...groupEl.querySelectorAll('.nav-btn[data-view]')].filter(el => !el.closest('[style*="display: none"]')).length;
      toggle.dataset.count = String(visible);
      toggle.setAttribute('aria-label', `${toggle.textContent.trim()}, ${visible} pages`);
    }
  });
}

function observeNavVisibility() {
  const nav = document.querySelector('#sidebar .sidebar-nav');
  if (!nav) return;
  let queued = false;
  new MutationObserver(() => {
    if (queued) return;
    queued = true;
    requestAnimationFrame(() => { queued = false; syncEmptyNavGroups(); });
  }).observe(nav, { subtree: true, childList: true, attributes: true, attributeFilter: ['style'] });
  syncEmptyNavGroups();
}

// ── Feature switches (Settings › Features) ───────────────────────────────────

// Hidden views are removed from `views` so navigate() and deep links no-op;
// the originals are kept so a later switch-on restores them without a reload.
const _hiddenViews = {};
window.__features = { enabled: {}, views: {}, settings_tabs: {}, widgets: {}, profile: null };

export function featureOn(id) {
  if (!id) return true;
  const on = window.__features?.enabled?.[id];
  return on === undefined ? true : !!on;
}
window.__featureOn = featureOn;

export function applyFeatures(map) {
  if (map) window.__features = map;
  const f = window.__features;
  document.querySelectorAll('.nav-btn[data-view]').forEach(btn => {
    const feature = f.views[btn.dataset.view];
    if (!feature) return;
    const on = featureOn(feature);
    const group = btn.closest('.nav-item-group');
    (group || btn).style.display = on ? '' : 'none';
  });
  Object.entries(f.views).forEach(([view, feature]) => {
    if (!featureOn(feature)) {
      if (views[view]) { _hiddenViews[view] = views[view]; delete views[view]; }
    } else if (_hiddenViews[view]) {
      views[view] = _hiddenViews[view]; delete _hiddenViews[view];
    }
  });
  if (_booted && currentView && !views[currentView]) navigate('dashboard', null, 'replace');
}
window.__applyFeatures = applyFeatures;

window.__reloadFeatures = async () => {
  try { const status = await get('/api/status'); applyFeatures(status.features); } catch {}
};

// ── Nav: community module visibility toggles ─────────────────────────────────

export function applyModuleVisibility() {
  const hidden = JSON.parse(localStorage.getItem('nav-modules-hidden') || '[]');
  document.querySelectorAll('.nav-btn[data-module-nav]').forEach(btn => {
    btn.style.display = hidden.includes(btn.dataset.moduleNav) ? 'none' : '';
  });
}

export function setModuleNavVisible(moduleId, visible) {
  const hidden = new Set(JSON.parse(localStorage.getItem('nav-modules-hidden') || '[]'));
  visible ? hidden.delete(moduleId) : hidden.add(moduleId);
  localStorage.setItem('nav-modules-hidden', JSON.stringify([...hidden]));
  applyModuleVisibility();
}

window.__setModuleNavVisible = setModuleNavVisible;

// ── Nav: Dashboard children ──────────────────────────────────────────────────
//
// Overview navigates; the chevron beside it shows the saved dashboards.

// True when a dashboard other than Main is saved.
function hasSavedDashboards(dbs) {
  return dbs.some(d => d.id !== 'main');
}

// Tree state: the stored choice, else open when a saved dashboard exists.
function dashTreeOpen(stored, dbs) {
  return stored === null ? hasSavedDashboards(dbs) : stored === 'true';
}

function initDashboardNav() {
  const group = document.querySelector('.nav-item-group[data-item-group="dashboard"]');
  if (!group) return;
  const children = document.getElementById('dashboard-children');
  const toggle = document.getElementById('dashboard-children-toggle');
  if (!children) return;

  function renderDashChildren() {
    const dbs = dashboardView.getDashboards();
    // The rail shows the toggle only when there is a saved dashboard to reach.
    group.classList.toggle('has-saved', hasSavedDashboards(dbs));
    children.innerHTML = dbs.map(d => `
      <button class="nav-btn nav-child" type="button" data-dashboard-id="${attr(d.id)}"><span class="nav-label">${esc(d.name)}</span></button>
    `).join('') + `
      <button class="nav-btn nav-child nav-child-add" type="button" id="dash-add-child-btn">
        <svg class="i" viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12h14"/><path d="M12 5v14"/></svg>
        <span class="nav-label">Add dashboard</span>
      </button>
    `;

    children.querySelectorAll('.nav-btn[data-dashboard-id]').forEach(btn => {
      btn.addEventListener('click', () => {
        const dashId = btn.dataset.dashboardId;
        navigate('dashboard', { dashboardId: dashId });
        setActiveDashChild(dashId);
      });
    });

    children.querySelector('#dash-add-child-btn')?.addEventListener('click', () => {
      const name = prompt('Dashboard name:');
      if (!name?.trim()) return;
      const dbs2 = dashboardView.getDashboards();
      const id = 'dash-' + Date.now();
      dbs2.push({ id, name: name.trim(), layout: ['stats', 'timeline', 'errors', 'health', 'instances'] });
      localStorage.setItem('agd-dashboards', JSON.stringify(dbs2));
      renderDashChildren();
      navigate('dashboard', { dashboardId: id });
      setActiveDashChild(id);
    });
  }

  function setActiveDashChild(dashId) {
    children.querySelectorAll('.nav-btn[data-dashboard-id]').forEach(b => {
      b.classList.toggle('active', b.dataset.dashboardId === dashId);
    });
  }

  // The rail hides the tree, so the toggle reads as closed there.
  const inRail = () => isRail() && window.matchMedia('(min-width: 769px)').matches;

  function syncToggle() {
    if (!toggle) return;
    const shown = group.classList.contains('open') && !inRail();
    toggle.setAttribute('aria-expanded', String(shown));
    toggle.setAttribute('aria-label', shown ? 'Hide dashboards' : 'Show dashboards');
  }

  function setOpen(open) {
    group.classList.toggle('open', open);
    syncToggle();
  }

  renderDashChildren();
  window.__refreshDashboardNav = renderDashChildren;
  window.__setActiveDashboard = setActiveDashChild;

  setOpen(dashTreeOpen(localStorage.getItem('dashboard-children-open'), dashboardView.getDashboards()));
  toggle?.addEventListener('click', () => {
    // Rail: expand the sidebar and show the tree.
    const rail = inRail();
    if (rail) setRail(false);
    const open = rail || !group.classList.contains('open');
    setOpen(open);
    localStorage.setItem('dashboard-children-open', String(open));
  });
  // setRail() and a width change both fire resize.
  window.addEventListener('resize', syncToggle);
}

// Boot all nav enhancements
initNavCollapse();
initDashboardNav();
observeNavVisibility();
// Rail, drawer, popovers and tooltip bind once the module loads (DOM is parsed).
queueMicrotask(() => { initSidebarToggle(); initSidebarPopovers(); initSidebarTooltip(); });

// Skip link: focus the page content without changing the URL.
document.getElementById('skip-link')?.addEventListener('click', (e) => {
  e.preventDefault();
  document.getElementById('app-content')?.focus();
});

// ── WebSocket status ────────────────────────────────────────────────────────

const statusDot = document.getElementById('connection-status');
const connLabel = document.getElementById('conn-label');

// Account button name: who is signed in, then the connection state.
let accountName = '';
let connState = 'Disconnected';

function syncAccountLabel() {
  const who = accountName ? `${accountName}: account and preferences` : 'Account and preferences';
  document.querySelector('#sb-account > summary')?.setAttribute('aria-label', `${who}. ${connState}`);
}

function setConnState(online) {
  connState = online ? 'Connected' : 'Reconnecting…';
  statusDot.className = `status-dot ${online ? 'online' : 'offline'}`;
  statusDot.title = connState;
  if (connLabel) connLabel.textContent = connState;
  syncAccountLabel();
}

onEvent('ws:connected', () => setConnState(true));
onEvent('ws:disconnected', () => setConnState(false));

onEvent('error', () => {
  const badge = document.getElementById('error-badge');
  if (badge) {
    badge.textContent = (parseInt(badge.textContent) || 0) + 1;
    badge.classList.remove('hidden');
  }
});

onEvent('message', (data) => {
  const level = ['info', 'success', 'warning', 'error'].includes(data?.level) ? data.level : 'info';
  const head = data?.title?.trim();
  const tail = data?.body?.trim();
  const text = head && tail ? `${head}: ${tail}` : (head || tail || 'New message');
  const fn = toast[level] || toast.info;
  fn(text);
});

// Observe flagged a run n8n reported "success" as silently broken: alert globally.
onEvent('otel:silent', (data) => {
  const nodes = (data && data.nodes) || [];
  const first = nodes[0] || {};
  const wf = (data && data.workflow_name) || 'a workflow';
  const more = nodes.length > 1 ? ` (+${nodes.length - 1} more)` : '';
  const what = first.node ? (first.error_type ? `${first.node} (${first.error_type})` : first.node) : 'a node';
  toast.toast(`Silent failure: ${wf} ran green but ${what} failed${more}`, 'warning', 8000);
  const badge = document.getElementById('error-badge');
  if (badge) {
    badge.textContent = (parseInt(badge.textContent) || 0) + 1;
    badge.classList.remove('hidden');
  }
});

// ── Add-instance modal (subsequent adds — first-run uses the wizard) ────────

window.__hasInstances = false;

// SecretField for the API key in the setup modal. Created lazily on first show.
let setupKeyField = null;

function closeSetupModal() {
  modal.hide('setup-modal');
}

window.__closeSetupModal = closeSetupModal;

document.addEventListener('keydown', (event) => {
  if (event.key !== 'Escape') return;
  const setupModal = document.getElementById('setup-modal');
  if (setupModal && !setupModal.classList.contains('hidden')) {
    closeSetupModal();
  }
});

function ensureSetupKeyField(initialValue = '') {
  const container = document.getElementById('setup-key-field');
  if (!container) return null;
  if (setupKeyField) setupKeyField.destroy();
  setupKeyField = secretField({
    container,
    label: 'n8n API Key',
    prefix: 'N8N_KEY',
    context: document.getElementById('setup-name')?.value.trim() || '',
    initialValue,
    placeholder: 'Paste your API key',
  });
  const nameEl = document.getElementById('setup-name');
  if (nameEl) {
    nameEl.addEventListener('input', () => {
      setupKeyField && setupKeyField.setContext(nameEl.value.trim());
    });
  }
  return setupKeyField;
}

document.getElementById('setup-form')?.addEventListener('submit', async (e) => {
  e.preventDefault();
  const name = document.getElementById('setup-name').value.trim();
  const url = document.getElementById('setup-url').value.trim();
  let key = setupKeyField ? setupKeyField.getValue() : '';
  const errEl = document.getElementById('setup-error');
  const submitBtn = document.getElementById('setup-submit');

  errEl.classList.add('hidden');

  if (!name || !url || !key) {
    errEl.textContent = 'Fill in all fields';
    errEl.classList.remove('hidden');
    return;
  }

  submitBtn.disabled = true;
  submitBtn.textContent = 'Connecting…';

  try {
    // Promote raw key to secrets store first so instance stores a $VAR ref.
    if (!key.startsWith('$')) {
      try {
        const r = await post('/api/admin/secrets/promote', {
          value: key,
          prefix: 'N8N_KEY',
          context: name,
        });
        if (r && r.ref) {
          key = r.ref;
          invalidateRefsCache();
        }
      } catch (err) {
        // Fall back to inline storage if promote fails.
        toast.error(`Could not save to secrets store: ${err.message}. Storing inline.`);
      }
    }
    await post('/api/n8n/instances', { name, url, api_key: key });
    closeSetupModal();
    toast.success(`Connected to ${name}`);
    window.__hasInstances = true;
    await loadInstances();
    navigate('dashboard');
  } catch (err) {
    errEl.textContent = err.message;
    errEl.classList.remove('hidden');
  } finally {
    submitBtn.disabled = false;
    submitBtn.textContent = 'Connect';
  }
});

// ── Workspace switcher (sidebar) ────────────────────────────────────────────
//
// A workspace scopes what the dashboard shows. It is not a security boundary:
// every operator can switch, which is why this is a plain select and not a
// permission check.

window.__refreshWorkspaces = loadWorkspaces;

async function loadWorkspaces() {
  const el = document.getElementById('workspace-selector');
  try {
    const data = await get('/api/workspaces');
    const workspaces = data.workspaces || [];
    _wsIds = new Set(workspaces.map(ws => ws.id));
    if (!el) return;
    // One workspace and nothing to switch between: stay out of the way.
    if (workspaces.length <= 1 && getWorkspace() === 'all') { el.hidden = true; return; }
    el.hidden = false;
    const current = getWorkspace();
    el.innerHTML = `
      <div class="instance-label">Workspace</div>
      <select id="workspace-select" class="workspace-select">
        <option value="all"${current === 'all' ? ' selected' : ''}>All workspaces</option>
        ${workspaces.map(ws => `
          <option value="${attr(ws.id)}"${current === ws.id ? ' selected' : ''}>
            ${esc(ws.name)} (${ws.instance_count})
          </option>
        `).join('')}
      </select>
    `;
    document.getElementById('workspace-select').addEventListener('change', (e) => {
      window.__switchWorkspace(e.target.value);
    });
  } catch { if (el) el.hidden = true; }
}

window.__switchWorkspace = async (id) => {
  setWorkspace(id);
  // The URL follows as a new history entry: Back returns to the workspace before.
  setUrl(router.withWs(currentUrl(), getWorkspace()), _booted ? 'push' : 'replace');
  await loadWorkspaces();
  await loadInstances();
  rerender();
};

// ── Instance selector (sidebar) ─────────────────────────────────────────────

window.__refreshInstances = loadInstances;

async function loadInstances() {
  const el = document.getElementById('instance-selector');
  if (!el) return;

  try {
    const data = await get('/api/n8n/instances');
    const instances = data.instances || [];
    window.__hasInstances = instances.length > 0;
    // Live WebSocket events for instances outside the scope are dropped
    // (`all` under an organization is that organization's instances).
    setScopeIds(data.fleet_wide === true ? null : instances.map(i => i.id));

    if (!instances.length) {
      el.innerHTML = `
        <button class="instance-add" type="button" onclick="window.__addInstance()" aria-label="Connect an n8n instance">
          <svg class="i" viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12h14"/><path d="M12 5v14"/></svg>
          <span class="nav-label">Connect an instance</span>
        </button>`;
      return;
    }

    // The active instance is not tied to the workspace, which can leave it out. Then no row is current.
    const active = instances.find(i => i.active) || null;
    // A fleet's switcher lists the first SWITCH_SHOWN (and the active one) and searches the rest.
    const SWITCH_SEARCH_AT = 12;
    const SWITCH_SHOWN = 30;
    el.innerHTML = `
      <details class="sb-switch" id="instance-switch">
        <summary class="sb-switch-btn" aria-label="${active ? `Instance: ${attr(active.name)}` : 'No instance in this workspace selected'}. Switch instance">
          <span class="instance-dot" style="background:${active ? attr(active.color || 'var(--accent)') : 'var(--text-dim)'}"></span>
          <span class="sb-switch-text">
            <span class="sb-kicker">Instance</span>
            <span class="sb-switch-name">${active ? esc(active.name) : 'None in this workspace'}</span>
          </span>
          <svg class="i sb-switch-chev" viewBox="0 0 24 24" aria-hidden="true"><path d="m7 15 5 5 5-5"/><path d="m7 9 5-5 5 5"/></svg>
        </summary>
        <div class="sb-switch-menu" data-shown="${SWITCH_SHOWN}">
          ${instances.length > SWITCH_SEARCH_AT ? `<input type="search" class="sb-switch-search" placeholder="Search ${instances.length} instances" aria-label="Search instances" oninput="window.__filterInstances(this)">` : ''}
          ${instances.map((inst, n) => `
            <div class="instance-line ${inst.active ? 'active' : ''}" data-search="${attr(String(inst.name || '').toLowerCase())}"${!inst.active && n >= SWITCH_SHOWN && instances.length > SWITCH_SEARCH_AT ? ' hidden' : ''}>
              <button class="instance-item ${inst.active ? 'active' : ''}" type="button" ${inst.active ? 'aria-current="true"' : ''} onclick="window.__switchInstance('${jsStr(inst.id)}')">
                <span class="instance-dot" style="background:${attr(inst.color || 'var(--accent)')}"></span>
                <span class="instance-item-name">${esc(inst.name)}</span>
                ${inst.active ? '<svg class="i sb-check" viewBox="0 0 24 24" aria-hidden="true"><path d="M20 6 9 17l-5-5"/></svg>' : ''}
              </button>
              ${instanceOpenUrl(inst) ? `<a class="instance-open" href="${attr(instanceOpenUrl(inst))}" target="_blank" rel="noopener noreferrer" title="Open ${attr(inst.name)} in n8n" aria-label="Open ${attr(inst.name)} in n8n">
                <svg class="i" viewBox="0 0 24 24" aria-hidden="true"><path d="M15 3h6v6"/><path d="M10 14 21 3"/><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/></svg>
              </a>` : ''}
            </div>
          `).join('')}
          ${instances.length > SWITCH_SHOWN ? `<div class="sb-switch-more">${instances.length - SWITCH_SHOWN} more: search to find one</div>` : ''}
          <button class="instance-add" type="button" onclick="window.__addInstance()">
            <svg class="i" viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12h14"/><path d="M12 5v14"/></svg>
            <span>Add instance</span>
          </button>
        </div>
      </details>
    `;

    // Prefer login_url — `url` can be a compose-internal hostname unreachable
    // from the browser. window.__n8nUrl is used in href/window.open, so it
    // must always be browser-reachable.
    if (active) window.__n8nUrl = (active.login_url || active.url).replace(/\/$/, '');
  } catch { el.innerHTML = ''; }
}

window.__filterInstances = (input) => {
  const q = input.value.trim().toLowerCase();
  const menu = input.closest('.sb-switch-menu');
  const SWITCH_SHOWN = Number(menu.dataset.shown) || 30;
  let shown = 0;
  let matched = 0;
  menu.querySelectorAll('.instance-line').forEach((line) => {
    const hit = !q || line.dataset.search.includes(q);
    if (hit) matched += 1;
    const show = hit && (shown < SWITCH_SHOWN || (!q && line.classList.contains('active')));
    if (show) shown += 1;
    line.hidden = !show;
  });
  const more = menu.querySelector('.sb-switch-more');
  if (more) {
    more.hidden = matched <= shown && matched > 0;
    more.textContent = matched ? `${matched - shown} more: refine the search` : 'No instance matches';
  }
};

// Browser-reachable address of an instance: the login URL when set, else the API URL. Empty unless http(s).
function instanceOpenUrl(inst) {
  const u = String(inst.login_url || inst.url || '').replace(/\/$/, '');
  return /^https?:\/\//i.test(u) ? u : '';
}

window.__switchInstance = async (id) => {
  try {
    await post(`/api/n8n/instances/${id}/activate`);
    await loadInstances();
    toast.success('Switched');
    rerender();
  } catch (e) { toast.error(e.message); }
};

window.__addInstance = () => {
  document.getElementById('setup-name').value = '';
  document.getElementById('setup-url').value = '';
  ensureSetupKeyField('');
  _initSetupUrlHint();
  modal.show('setup-modal');
};

// Cached docker-env result so we only fetch once per page load.
let _inDocker = null;

async function _initSetupUrlHint() {
  if (_inDocker === null) {
    try {
      const data = await get('/api/health/docker-env');
      _inDocker = data.in_docker === true;
    } catch {
      _inDocker = false;
    }
  }
  const urlInput = document.getElementById('setup-url');
  const hint = document.getElementById('setup-url-hint');
  if (!urlInput || !hint) return;
  function _toggleHint() {
    const val = urlInput.value;
    const isLocal = val.includes('localhost') || val.includes('127.0.0.1');
    hint.style.display = (_inDocker && isLocal) ? 'block' : 'none';
  }
  // Remove any prior listener to avoid stacking on repeated modal opens.
  if (urlInput.__hintHandler) urlInput.removeEventListener('input', urlInput.__hintHandler);
  urlInput.__hintHandler = _toggleHint;
  urlInput.addEventListener('input', _toggleHint);
  _toggleHint();
}

// ── Sidebar: rail (desktop) and drawer (phone width) ────────────────────────
//
// Desktop: the header button collapses the sidebar to an icon rail
// (html.sb-rail, persisted in localStorage `agd-sidebar-rail`; `[` toggles it).
// Phone width: the hamburger opens a drawer; the header button, Escape, a nav
// click or a click outside close it.

const PHONE_MQ = window.matchMedia('(max-width: 768px)');

function isRail() { return document.documentElement.classList.contains('sb-rail'); }

function setRail(on, persist = true) {
  document.documentElement.classList.toggle('sb-rail', on);
  if (persist) { try { localStorage.setItem('agd-sidebar-rail', on ? '1' : '0'); } catch { /* ignore */ } }
  syncSidebarControls();
  if (on) document.querySelectorAll('#sidebar details[open]').forEach(d => { d.open = false; });
  // Views that size themselves from --sidebar-width (matrix rain) listen for resize.
  window.dispatchEvent(new Event('resize'));
}

function syncSidebarControls() {
  const btn = document.getElementById('sidebar-collapse');
  if (!btn) return;
  if (PHONE_MQ.matches) {
    btn.setAttribute('aria-label', 'Close navigation');
    btn.setAttribute('aria-expanded', 'true');
  } else {
    btn.setAttribute('aria-label', isRail() ? 'Expand sidebar' : 'Collapse sidebar');
    btn.setAttribute('aria-expanded', String(!isRail()));
  }
}

function initSidebarToggle() {
  const toggle = document.getElementById('sidebar-toggle');
  const sidebar = document.getElementById('sidebar');
  const collapse = document.getElementById('sidebar-collapse');
  if (!sidebar) return;

  const openDrawer = () => {
    sidebar.classList.add('open');
    toggle?.setAttribute('aria-expanded', 'true');
    // Open the active item's group first; fall back to the header button if it still cannot take focus.
    revealActiveNavItem();
    const target = sidebar.querySelector('.nav-btn.active');
    target?.focus();
    if (!target || document.activeElement !== target) collapse?.focus();
  };
  const closeDrawer = (refocus = true) => {
    if (!sidebar.classList.contains('open')) return;
    sidebar.classList.remove('open');
    toggle?.setAttribute('aria-expanded', 'false');
    if (refocus) toggle?.focus();
  };

  toggle?.addEventListener('click', () => {
    sidebar.classList.contains('open') ? closeDrawer() : openDrawer();
  });
  collapse?.addEventListener('click', () => {
    if (PHONE_MQ.matches) closeDrawer();
    else setRail(!isRail());
  });
  sidebar.addEventListener('click', (e) => {
    if (e.target.closest('.nav-btn') && sidebar.classList.contains('open')) closeDrawer(false);
  });
  document.addEventListener('click', (e) => {
    if (!sidebar.classList.contains('open')) return;
    if (e.target.closest('#sidebar, #sidebar-toggle')) return;
    closeDrawer(false);
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && sidebar.classList.contains('open')) { closeDrawer(); return; }
    // `[` toggles the rail, as in the n8n editor. Not while typing.
    if (e.key !== '[' || e.metaKey || e.ctrlKey || e.altKey || PHONE_MQ.matches) return;
    const t = e.target;
    if (t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName) || t.closest?.('.monaco-editor'))) return;
    setRail(!isRail());
  });
  PHONE_MQ.addEventListener?.('change', () => { closeDrawer(false); syncSidebarControls(); });
  syncSidebarControls();
}

// In the rail, footer and switcher controls expand the sidebar before opening.
function initSidebarPopovers() {
  const sidebar = document.getElementById('sidebar');
  if (!sidebar) return;
  sidebar.addEventListener('click', (e) => {
    const summary = e.target.closest('details > summary');
    if (!summary || !isRail() || PHONE_MQ.matches) return;
    e.preventDefault();
    setRail(false);
    summary.parentElement.open = true;
  });
  // One popover at a time; outside click and Escape close it.
  sidebar.addEventListener('toggle', (e) => {
    if (!e.target.open) return;
    sidebar.querySelectorAll('details[open]').forEach(d => { if (d !== e.target) d.open = false; });
  }, true);
  document.addEventListener('click', (e) => {
    document.querySelectorAll('#sidebar details[open]').forEach(d => { if (!d.contains(e.target)) d.open = false; });
  });
  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape') return;
    const open = document.querySelector('#sidebar details[open]');
    if (!open) return;
    open.open = false;
    open.querySelector('summary')?.focus();
  });
}

// ── Sidebar: tooltip ────────────────────────────────────────────────────────
//
// Rail: shows the item label (plus its hint) at once on hover or focus.
// Expanded: shows the item's data-hint after a short delay on hover only.

function initSidebarTooltip() {
  const sidebar = document.getElementById('sidebar');
  if (!sidebar) return;
  const tip = document.createElement('div');
  tip.className = 'sb-tip';
  tip.setAttribute('role', 'tooltip');
  tip.id = 'sb-tip';
  tip.hidden = true;
  document.body.appendChild(tip);
  let timer = null;
  let current = null;

  const targetOf = (el) => el?.closest?.('#sidebar .nav-btn, #sidebar .nav-sub-toggle, #sidebar summary, #sidebar #instance-selector > .instance-add');
  const textOf = (el) => {
    const label = el.querySelector('.nav-label, .sb-switch-name, .sb-account-name')?.textContent.trim()
      || el.getAttribute('aria-label') || '';
    return { label, hint: el.dataset.hint || '' };
  };
  const hide = () => {
    clearTimeout(timer);
    tip.hidden = true;
    current?.removeAttribute('aria-describedby');
    current = null;
  };
  const show = (el) => {
    const rail = isRail() && !PHONE_MQ.matches;
    const { label, hint } = textOf(el);
    if (!rail && !hint) return;
    if (el.closest('details[open]') && el.tagName === 'SUMMARY') return;
    tip.innerHTML = rail
      ? `<span class="sb-tip-label">${esc(label)}</span>${hint ? `<span class="sb-tip-hint">${esc(hint)}</span>` : ''}`
      : `<span class="sb-tip-hint">${esc(hint)}</span>`;
    tip.hidden = false;
    const r = el.getBoundingClientRect();
    const sb = sidebar.getBoundingClientRect();
    const top = Math.max(8, Math.min(window.innerHeight - tip.offsetHeight - 8, r.top + r.height / 2 - tip.offsetHeight / 2));
    tip.style.left = `${sb.right + 8}px`;
    tip.style.top = `${top}px`;
    current = el;
    if (rail) el.setAttribute('aria-describedby', 'sb-tip');
  };
  const schedule = (el, delay) => {
    clearTimeout(timer);
    if (current && current !== el) hide();
    timer = setTimeout(() => show(el), delay);
  };

  sidebar.addEventListener('mouseover', (e) => {
    const el = targetOf(e.target);
    if (!el || el === current) return;
    if (PHONE_MQ.matches || !window.matchMedia('(hover: hover)').matches) return;
    schedule(el, isRail() ? 80 : 700);
  });
  sidebar.addEventListener('mouseout', (e) => {
    const el = targetOf(e.target);
    if (el && !el.contains(e.relatedTarget)) hide();
  });
  sidebar.addEventListener('focusin', (e) => {
    const el = targetOf(e.target);
    if (el && isRail() && el.matches(':focus-visible')) schedule(el, 0);
  });
  sidebar.addEventListener('focusout', hide);
  sidebar.addEventListener('click', hide);
  sidebar.querySelector('.sidebar-nav')?.addEventListener('scroll', hide, { passive: true });
}

// ── Theme dropdown ──────────────────────────────────────────────────────────

async function loadThemeDropdown() {
  const select = document.getElementById('theme-select');
  if (!select) return;
  try {
    const data = await get('/api/themes');
    const themes = data.themes || [];
    const active = getCurrentTheme();
    select.innerHTML = themes.map(t =>
      `<option value="${attr(t.id)}" ${t.id === active ? 'selected' : ''}>${esc(t.name)}</option>`
    ).join('');
    select.onchange = async () => {
      try { await setActiveTheme(select.value); } catch { /* ignore */ }
    };
  } catch { select.innerHTML = '<option>Default</option>'; }
}

// ── Init ────────────────────────────────────────────────────────────────────

window.__n8nUrl = '';
// Sidebar account menu: who is signed in (accounts mode), org switch, sign out.
// The footer button shows the name; edge mode shows "Operator" and no sign-out.
function renderAuthUser(auth) {
  const box = document.getElementById('auth-user');
  const nameEl = document.getElementById('sb-account-name');
  const avatar = document.getElementById('sb-avatar');
  if (!box) return;
  if (!auth || auth.mode === 'edge' || !auth.user) { box.hidden = true; return; }
  const u = auth.user;
  const orgs = auth.orgs || [];
  const switcher = auth.cloud || orgs.length > 1;
  const name = u.display_name || u.email || '';
  if (nameEl) nameEl.textContent = name;
  if (avatar && name) avatar.textContent = name.trim().charAt(0);
  accountName = name;
  syncAccountLabel();
  box.hidden = false;
  box.innerHTML = `
    <div class="sb-user">
      <span>${esc(name)}</span>
      <span class="sb-user-meta" title="${attr(u.email || '')}">${esc([u.org_role, u.org_name].filter(Boolean).join(', '))}</span>
    </div>
    ${switcher ? `<label class="sb-field">
      <span class="sb-field-label">Organization</span>
      <select id="auth-org">
        ${orgs.map(o => `<option value="${attr(o.id)}" ${o.id === u.org_id ? 'selected' : ''}>${esc(o.name)}</option>`).join('')}
        ${auth.cloud ? '<option value="__new">New organization…</option>' : ''}
      </select>
    </label>` : ''}`;
  // Sign out goes last in the menu, below the preferences.
  document.getElementById('auth-signout')?.remove();
  const signout = document.createElement('button');
  signout.className = 'sb-menu-btn sb-signout';
  signout.id = 'auth-signout';
  signout.type = 'button';
  signout.innerHTML = '<svg class="i" viewBox="0 0 24 24" aria-hidden="true"><path d="m16 17 5-5-5-5"/><path d="M21 12H9"/><path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/></svg>Sign out';
  box.parentElement.appendChild(signout);
  signout.onclick = async () => {
    let r = {};
    try { r = await post('/api/auth/logout', {}); } catch { /* cookie cleared anyway */ }
    location.href = r.redirect || '/login';
  };
  box.querySelector('#auth-org')?.addEventListener('change', async (ev) => {
    const value = ev.target.value;
    try {
      if (value === '__new') {
        const name = prompt('Name of the new organization');
        if (!name) { ev.target.value = u.org_id; return; }
        await post('/api/orgs', { name });
      } else {
        await post('/api/auth/org', { org_id: value });
      }
      location.reload();
    } catch (e) {
      ev.target.value = u.org_id;
      const d = e.detail;
      if (d && typeof d === 'object' && d.need === 'sso' && d.start) {
        if (confirm(`${d.org} requires single sign-on. Continue with ${d.idp_display_name}?`)) location.href = d.start;
        return;
      }
      toast.error(e.message);
    }
  });
}

async function init() {
  try {
    const status = await get('/api/status');
    window.__n8nUrl = (status.n8n_url || '').replace(/\/$/, '');
    window.__appVersion = status.version || '';
    // Agent surface gate: AGD_AGENTS_ENABLED (or the langgraph extra) decides
    // whether the LangGraph fleet and Code Lab's Agent Builder are offered.
    window.__agentsEnabled = status.agents_enabled !== false;
    if (status.features) applyFeatures(status.features);
    window.__auth = status.auth || { mode: 'edge', user: null };
    renderAuthUser(window.__auth);
    // Open install: offer the admin token unlock, and render again once authority changes.
    setAdminContext(window.__auth);
    adminUnlock.init({ onChange: () => (wizard.isOpen() ? wizard.refresh() : rerender()) });

    if (status.theme) await loadTheme(status.theme);
    await Promise.all([loadWorkspaces(), loadInstances(), loadThemeDropdown()]);
    // A link's `ws` wins over the stored workspace; the lists reload in it.
    if (adoptUrlWorkspace()) await Promise.all([loadWorkspaces(), loadInstances()]);

    if (!status.configured || new URLSearchParams(location.search).has('wizard')) {
      wizard.open();
    }
    // Debug hook: preview the wizard anytime from DevTools with __openWizard()
    window.__openWizard = wizard.open;

    connectWS();
  } catch (e) {
    // MFA enrollment pending: /api/status itself is
    // refused, so the app cannot boot fully. Show the Settings page api.js
    // sent us to (Account / Organization) instead of the setup wizard.
    if (e && e.status === 403 && location.pathname.startsWith('/settings')) {
      await loadAuthState();
      await bootRoute();
      return;
    }
    // Navigation must work even if boot failed (the wizard links into views).
    _booted = true;
    wizard.open();
    return;
  }
  await bootRoute();
}

// Boot without /api/status: the open auth state says whether this is accounts
// mode, which Settings needs to show the Account and Organization tabs.
async function loadAuthState() {
  try {
    const state = await get('/api/auth/state');
    window.__auth = { mode: state.mode, cloud: state.mode === 'cloud', user: state.user || null, orgs: [] };
    setAdminContext(state);
  } catch { /* Settings renders without the account tabs */ }
}

// First render, outside init()'s try: a route that fails is not a failed boot
// and does not open the setup wizard. If no view got on screen, show the dashboard.
async function bootRoute() {
  try {
    await routeInitial();
  } catch (e) {
    _booted = true;
    console.error('Initial route failed:', e);
    if (!_renderedUrl) {
      try { await navigate('dashboard', null, 'replace'); } catch (e2) { console.error('Dashboard failed:', e2); }
    }
  }
}

// First render: an old `#view` link becomes its path, then the URL decides.
async function routeInitial() {
  const legacy = legacyHashUrl();
  if (legacy && (location.pathname === '/' || location.pathname === '/index.html')) {
    // Keep `?wizard` and friends; only the view moves from the hash to the path.
    const u = new URL(legacy, location.origin);
    new URLSearchParams(location.search).forEach((v, k) => { if (!u.searchParams.has(k)) u.searchParams.set(k, v); });
    history.replaceState(null, '', u.pathname + u.search);
  }
  _booted = true;
  await routeFromLocation();
}

// Re-render the current route in place (workspace or instance switched).
function rerender() {
  _renderedUrl = '';
  return routeFromLocation();
}

init();
