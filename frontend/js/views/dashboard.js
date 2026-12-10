/**
 * Dashboard view — widget-based monitoring overview.
 * Widgets are DnD-reorderable, add/remove via modal.
 * Named dashboards stored in localStorage.
 */

import { get, post, del, onEvent, cachedGet, pollWhileVisible, invalidate, syncErrors } from '../api.js';
import * as toast from '../components/toast.js';
import * as assistantDock from '../components/assistant-dock.js';
import { WorkflowDetailPanel } from '../components/workflow-detail-panel.js';
import * as getstarted from '../components/getstarted.js';
import { chart as queueChart, getWindow, setWindow, windowSelect, workersChart } from './queues.js';
import { getErrorLookback, setErrorLookback, lookbackShort, lookbackOptionsHtml } from '../error-prefs.js';
import { esc, attr, jsStr, safeUrl } from '../lib/html.js';
import { openSignIn } from '../lib/n8n-signin.js';
import { filterBar, wireFilter, searchText } from '../lib/listfilter.js';

// ── Widget registry ──────────────────────────────────────────────────────────

const WIDGETS = {
  stats:     { id: 'stats',     title: 'Stats',              size: 'full', render: mountStats },
  timeline:  { id: 'timeline',  title: 'Execution timeline', size: 'half', render: mountTimeline },
  errors:    { id: 'errors',    title: 'Recent errors',      size: 'half', render: mountErrors },
  health:    { id: 'health',    title: 'Workflow health',    size: 'full', render: mountHealth },
  instances: { id: 'instances', title: 'Instances',          size: 'full', render: mountInstances },
  workers:   { id: 'workers',   title: 'Workers',            size: 'full', render: mountWorkers },
  langgraph: { id: 'langgraph', title: 'LangGraph Agents',   size: 'full', render: mountLangGraph },
  assistant: { id: 'assistant', title: 'Assistant',          size: 'full', render: mountAssistant },
};

const DEFAULT_LAYOUT = ['stats', 'timeline', 'errors', 'workers', 'health', 'langgraph', 'instances'];
const STORAGE_KEY = 'agd-dashboards';

// ── Dashboard storage ────────────────────────────────────────────────────────

export function getDashboards() {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (raw) return JSON.parse(raw);
  } catch {}
  return [{ id: 'main', name: 'Main', layout: [...DEFAULT_LAYOUT] }];
}

// One-time: put the Workers widget on a Main dashboard saved before it existed.
function addWorkersWidgetOnce() {
  if (localStorage.getItem('agd-workers-widget-added')) return;
  localStorage.setItem('agd-workers-widget-added', '1');
  const raw = localStorage.getItem(STORAGE_KEY);
  if (!raw) return;
  try {
    const dbs = JSON.parse(raw);
    const main = dbs.find(d => d.id === 'main');
    if (!main || main.layout.includes('workers')) return;
    const at = main.layout.indexOf('errors');
    main.layout.splice(at < 0 ? main.layout.length : at + 1, 0, 'workers');
    localStorage.setItem(STORAGE_KEY, JSON.stringify(dbs));
  } catch {}
}

function saveDashboards(dbs) {
  localStorage.setItem(STORAGE_KEY, JSON.stringify(dbs));
  if (window.__refreshDashboardNav) window.__refreshDashboardNav();
}

function getDash(id) {
  const dbs = getDashboards();
  return dbs.find(d => d.id === id) || dbs[0];
}

function saveLayout(dashId, layout) {
  const dbs = getDashboards();
  const d = dbs.find(d => d.id === dashId);
  if (d) { d.layout = layout; saveDashboards(dbs); }
}

export function addDashboard(name) {
  const dbs = getDashboards();
  const id = 'dash-' + Date.now();
  dbs.push({ id, name, layout: [...DEFAULT_LAYOUT] });
  saveDashboards(dbs);
  return id;
}

export function deleteDashboard(id) {
  if (id === 'main') return;
  saveDashboards(getDashboards().filter(d => d.id !== id));
}

// ── Main render entry point ──────────────────────────────────────────────────

let unsub = null;
let _executions = [];
// Populated by loadDashboardData so the errors widget can surface an instance
// pill on every row — the raw error payload only carries instance_id, not a
// display name or color.
let _instanceMap = {};

export function cleanup() {
  if (unsub) { unsub(); unsub = null; }
  if (_workersTimer) { clearInterval(_workersTimer); _workersTimer = null; }
  document.getElementById('agd-step-panel')?.remove();
  document.getElementById('agd-drawer-scrim')?.remove();
  if (_wfDrawerEscHandler) { document.removeEventListener('keydown', _wfDrawerEscHandler); _wfDrawerEscHandler = null; }
}

export async function render(container) {
  if (unsub) unsub();

  addWorkersWidgetOnce();
  const dashId = window.__viewOpts?.dashboardId || 'main';
  const dash = getDash(dashId);

  // Notify nav which dashboard is active
  if (window.__setActiveDashboard) window.__setActiveDashboard(dashId);

  container.innerHTML = `
    <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:20px">
      <h2 style="margin:0;font-size:16px;font-weight:500">${esc(dash.name)}</h2>
      <div style="display:flex;gap:8px">
        <button id="dash-add-widget-btn" class="btn btn-sm btn-ghost">+ Widget</button>
        ${dash.id !== 'main' ? `<button id="dash-delete-btn" class="btn btn-sm btn-ghost" style="color:var(--error)">Delete</button>` : ''}
      </div>
    </div>
    <div id="getstarted-slot"></div>
    <div id="welcome-n8n-slot"></div>
    <div id="widget-grid"></div>
  `;

  // Setup checklist; hides itself once core setup is done or dismissed.
  getstarted.mount(container.querySelector('#getstarted-slot'));

  await loadModuleWidgets();
  const grid = container.querySelector('#widget-grid');
  renderWidgetGrid(grid, dash.layout, dashId);
  initWidgetDnD(grid, dashId);

  container.querySelector('#dash-add-widget-btn')?.addEventListener('click', () => {
    openAddWidgetModal(dashId);
  });
  container.querySelector('#dash-delete-btn')?.addEventListener('click', () => {
    if (!confirm(`Delete dashboard "${dash.name}"?`)) return;
    deleteDashboard(dashId);
    window.__nav('dashboard');
  });

  unsub = onEvent('error', (data) => {
    const dot = document.getElementById('error-pulse-dot');
    if (dot) { dot.classList.remove('hidden'); dot.classList.add('error-pulse'); }
    prependError(data);
  });

  loadDashboardData();
  loadInstances();
}

// Module-contributed cards. A community module declares
// contributes.dashboard_cards in its manifest; each becomes a pinnable widget
// (id `module:{moduleId}:{cardId}`) rendered host-side from the JSON its data
// endpoint returns. Registered into WIDGETS before the grid renders so a saved
// layout keeps them; a card for an uninstalled module drops out cleanly.
async function loadModuleWidgets() {
  let mods;
  try {
    mods = (await get('/api/modules')).modules || [];
  } catch {
    return; // module cards are additive; the core dashboard never depends on them
  }
  for (const m of mods) {
    if (m.status !== 'loaded' && m.status !== 'missing_secrets') continue;
    const mid = m.manifest?.id;
    const cards = m.manifest?.contributes?.dashboard_cards || [];
    for (const c of cards) {
      if (!mid || !c?.id || !c?.data) continue;
      const dataPath = `/api/${mid}/${String(c.data).replace(/^\/+/, '')}`;
      WIDGETS[`module:${mid}:${c.id}`] = {
        id: `module:${mid}:${c.id}`,
        title: c.title || c.id,
        size: c.size === 'full' ? 'full' : 'half',
        render: (el) => mountModuleCard(el, dataPath, `community:${mid}`),
      };
    }
  }
}

// Generic renderer for a module-contributed card. The module owns the shape:
// {title?, metrics:[{label,value,sub?}], rows?:[{label,value,sub?}], footer?, link?}.
function moduleCardHtml(data, navKey) {
  const metrics = (data.metrics || []).map(m => `
    <div style="text-align:center">
      <div style="font-size:20px;font-weight:500">${esc(m.value)}</div>
      <div style="font-size:11px;color:var(--text-secondary)">${esc(m.label)}</div>
      ${m.sub ? `<div style="font-size:10px;opacity:0.55">${esc(m.sub)}</div>` : ''}
    </div>`).join('');
  const rows = (data.rows || []).map(r => `
    <div style="display:flex;justify-content:space-between;gap:8px;font-size:12px;padding:4px 0;border-top:1px solid var(--border-dim)">
      <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(r.label)}</span>
      <span style="flex-shrink:0;font-weight:500">${esc(r.value)}${r.sub ? ` <span style="opacity:0.5;font-weight:400">${esc(r.sub)}</span>` : ''}</span>
    </div>`).join('');
  const link = data.link || navKey;
  return `
    ${metrics ? `<div style="display:grid;grid-template-columns:repeat(${Math.min((data.metrics || []).length, 3)},1fr);gap:10px;margin-bottom:${rows ? '10px' : '0'}">${metrics}</div>` : ''}
    ${rows || ''}
    <div style="display:flex;justify-content:space-between;align-items:center;margin-top:10px;font-size:11px;color:var(--text-dim)">
      <span>${esc(data.footer || '')}</span>
      ${link ? `<a href="#" class="module-card-open" data-nav="${attr(link)}" style="color:var(--accent-text)">open ↗</a>` : ''}
    </div>`;
}

function mountModuleCard(el, dataPath, navKey) {
  el.innerHTML = `<div class="spinner"></div>`;
  get(dataPath).then(data => {
    el.innerHTML = moduleCardHtml(data || {}, navKey);
    el.querySelector('.module-card-open')?.addEventListener('click', (e) => {
      e.preventDefault();
      const key = e.currentTarget.dataset.nav;
      if (key && window.__nav) window.__nav(key);
    });
  }).catch(e => {
    el.innerHTML = `<div style="font-size:12px;color:var(--text-dim);padding:8px 4px">Card unavailable: ${esc(e.message)}</div>`;
  });
}

// ── Widget grid rendering ────────────────────────────────────────────────────

function widgetOn(id) {
  const feature = window.__features?.widgets?.[id];
  return !feature || !window.__featureOn || window.__featureOn(feature);
}

function renderWidgetGrid(grid, layout, dashId) {
  grid.innerHTML = '';
  layout = layout.filter(widgetOn);

  let i = 0;
  while (i < layout.length) {
    const id = layout[i];
    const w = WIDGETS[id];
    if (!w) { i++; continue; }

    if (w.size === 'half' && layout[i + 1] && WIDGETS[layout[i + 1]]?.size === 'half') {
      const row = document.createElement('div');
      row.className = 'grid-2 widget-row';
      row.appendChild(makeWidgetEl(layout[i], dashId));
      row.appendChild(makeWidgetEl(layout[i + 1], dashId));
      grid.appendChild(row);
      i += 2;
    } else {
      grid.appendChild(makeWidgetEl(id, dashId));
      i++;
    }
  }

  // Mount widget body content after DOM is in place
  layout.forEach(id => {
    const w = WIDGETS[id];
    const body = document.getElementById(`widget-body-${id}`);
    if (w && body) w.render(body);
  });
}

function makeWidgetEl(id, dashId) {
  const w = WIDGETS[id];
  const el = document.createElement('div');
  el.className = 'widget';
  el.dataset.widgetId = id;
  // Default non-draggable. Grip header toggles this on mousedown so tile drag
  // only initiates from the header. Prevents inner widgets (e.g., timeline
  // drag-to-pan) from accidentally firing tile reorder on body interactions.
  el.draggable = false;
  el.innerHTML = `
    <div class="card" style="margin-bottom:20px">
      <div class="card-header widget-grip">
        <span class="widget-drag-handle" title="Drag to reorder" style="cursor:grab">
          <svg width="10" height="14" viewBox="0 0 10 14" fill="currentColor"><circle cx="3" cy="2" r="1.2"/><circle cx="7" cy="2" r="1.2"/><circle cx="3" cy="7" r="1.2"/><circle cx="7" cy="7" r="1.2"/><circle cx="3" cy="12" r="1.2"/><circle cx="7" cy="12" r="1.2"/></svg>
        </span>
        <span class="card-title">${esc(w.title)}</span>
        <button class="btn btn-sm btn-ghost widget-remove-btn" title="Remove widget" style="margin-left:auto;opacity:0;padding:2px 6px;font-size:15px;line-height:1;color:var(--text-dim)">&times;</button>
      </div>
      <div id="widget-body-${id}"></div>
    </div>
  `;

  const grip = el.querySelector('.widget-grip');
  grip.addEventListener('mousedown', () => { el.draggable = true; });
  el.addEventListener('dragend', () => { el.draggable = false; });
  document.addEventListener('mouseup', () => { el.draggable = false; });

  el.querySelector('.widget-remove-btn').addEventListener('click', (e) => {
    e.stopPropagation();
    const dash = getDash(dashId);
    const newLayout = dash.layout.filter(l => l !== id);
    saveLayout(dashId, newLayout);
    // Splice just this element out instead of full re-render (full re-render
    // races with async widget body mounts and collapses the grid).
    const row = el.parentElement;
    el.remove();
    if (row?.classList.contains('widget-row')) {
      const sibling = row.firstElementChild;
      if (sibling) row.parentElement?.insertBefore(sibling, row);
      row.remove();
    }
    const grid = document.getElementById('widget-grid');
    if (grid) initWidgetDnD(grid, dashId);
  });

  // Show remove button on hover
  el.addEventListener('mouseenter', () => {
    const btn = el.querySelector('.widget-remove-btn');
    if (btn) btn.style.opacity = '1';
  });
  el.addEventListener('mouseleave', () => {
    const btn = el.querySelector('.widget-remove-btn');
    if (btn) btn.style.opacity = '0';
  });

  return el;
}

// ── Widget DnD ───────────────────────────────────────────────────────────────

function initWidgetDnD(grid, dashId) {
  let dragId = null;

  grid.addEventListener('dragstart', e => {
    const w = e.target.closest('.widget[data-widget-id]');
    if (!w) return;
    dragId = w.dataset.widgetId;
    e.dataTransfer.effectAllowed = 'move';
    setTimeout(() => w.classList.add('widget--dragging'), 0);
  });

  grid.addEventListener('dragend', () => {
    grid.querySelectorAll('.widget--dragging, .widget--dragover').forEach(el => {
      el.classList.remove('widget--dragging', 'widget--dragover');
    });
    dragId = null;
  });

  grid.addEventListener('dragover', e => {
    e.preventDefault();
    const target = e.target.closest('.widget[data-widget-id]');
    grid.querySelectorAll('.widget--dragover').forEach(el => el.classList.remove('widget--dragover'));
    if (target && target.dataset.widgetId !== dragId) target.classList.add('widget--dragover');
  });

  grid.addEventListener('dragleave', e => {
    const target = e.target.closest('.widget[data-widget-id]');
    if (target) target.classList.remove('widget--dragover');
  });

  grid.addEventListener('drop', e => {
    e.preventDefault();
    grid.querySelectorAll('.widget--dragging, .widget--dragover').forEach(el => {
      el.classList.remove('widget--dragging', 'widget--dragover');
    });

    const target = e.target.closest('.widget[data-widget-id]');
    if (!target || !dragId || target.dataset.widgetId === dragId) return;

    const dash = getDash(dashId);
    const layout = [...dash.layout];
    const fromIdx = layout.indexOf(dragId);
    const toIdx = layout.indexOf(target.dataset.widgetId);
    if (fromIdx === -1 || toIdx === -1) { dragId = null; return; }

    layout.splice(fromIdx, 1);
    layout.splice(toIdx, 0, dragId);
    dragId = null;

    saveLayout(dashId, layout);
    renderWidgetGrid(grid, layout, dashId);
    initWidgetDnD(grid, dashId);
    loadDashboardData();
    loadInstances();
  });
}

// ── Add widget modal ─────────────────────────────────────────────────────────

function openAddWidgetModal(dashId) {
  document.getElementById('add-widget-modal')?.remove();

  const dash = getDash(dashId);
  const current = dash.layout;

  const modal = document.createElement('div');
  modal.id = 'add-widget-modal';
  modal.className = 'modal';
  modal.addEventListener('click', e => { if (e.target === modal) modal.remove(); });

  modal.innerHTML = `
    <div class="modal-content" style="max-width:400px">
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:16px">
        <h2 style="margin:0;font-size:15px">Manage widgets</h2>
        <button class="btn btn-sm btn-ghost" id="add-widget-close" style="font-size:18px;padding:2px 8px">&times;</button>
      </div>
      <div id="widget-checklist" style="display:flex;flex-direction:column;gap:6px">
        ${Object.values(WIDGETS).filter(w => widgetOn(w.id)).map(w => `
          <label style="display:flex;align-items:center;gap:10px;cursor:pointer;padding:9px 12px;background:var(--bg-input);border-radius:var(--radius);border:1px solid var(--border-dim)">
            <input type="checkbox" value="${w.id}" ${current.includes(w.id) ? 'checked' : ''} style="width:14px;height:14px;accent-color:var(--accent);flex-shrink:0">
            <span style="font-size:13px;font-weight:500">${esc(w.title)}</span>
            <span style="font-size:11px;color:var(--text-dim);margin-left:auto">${w.size}</span>
          </label>
        `).join('')}
      </div>
      <div style="display:flex;gap:8px;margin-top:16px">
        <button id="add-widget-apply" class="btn btn-primary" style="flex:1">Apply</button>
        <button id="add-widget-cancel" class="btn btn-ghost" style="flex:1">Cancel</button>
      </div>
    </div>
  `;

  document.body.appendChild(modal);

  modal.querySelector('#add-widget-close').addEventListener('click', () => modal.remove());
  modal.querySelector('#add-widget-cancel').addEventListener('click', () => modal.remove());
  modal.querySelector('#add-widget-apply').addEventListener('click', () => {
    const checked = Array.from(modal.querySelectorAll('#widget-checklist input:checked')).map(cb => cb.value);
    const retained = current.filter(id => checked.includes(id));
    const added = checked.filter(id => !current.includes(id));
    const newLayout = [...retained, ...added];
    saveLayout(dashId, newLayout);
    const grid = document.getElementById('widget-grid');
    if (grid) { renderWidgetGrid(grid, newLayout, dashId); initWidgetDnD(grid, dashId); }
    loadDashboardData();
    loadInstances();
    modal.remove();
  });
}

// ── Widget mount functions ───────────────────────────────────────────────────

function mountStats(el) {
  el.innerHTML = `<div class="grid-4" id="stats-grid" style="grid-template-columns:repeat(auto-fit,minmax(170px,1fr))"></div>`;
}

// LangGraph fleet summary: agent count, a live indicator, and the most recent
// runs. Self-contained (fetches its own data); links into the full LangGraph view.
async function mountLangGraph(el) {
  el.innerHTML = `
    <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:10px">
      <span class="card-subtitle" id="lgw-subtitle">Loading…</span>
      <button class="btn btn-sm btn-ghost" onclick="window.__nav('agents', { tab: 'fleet' })">Open fleet →</button>
    </div>
    <div id="lgw-body" class="health-grid"></div>`;
  const sub = el.querySelector('#lgw-subtitle');
  const body = el.querySelector('#lgw-body');
  // Live refresh: re-pull on agent run events (debounced) so the widget never
  // shows a stale "running". Self-cleans when the widget leaves the DOM.
  if (!el._lgUnsub) {
    el._lgUnsub = onEvent('langgraph:run', () => {
      if (!el.isConnected) { el._lgUnsub?.(); el._lgUnsub = null; return; }
      clearTimeout(el._lgT);
      el._lgT = setTimeout(() => mountLangGraph(el), 700);
    });
  }
  try {
    const [ag, rn] = await Promise.all([
      get('/api/langgraph/agents'),
      get('/api/langgraph/runs?limit=5'),
    ]);
    const agents = ag.agents || [];
    const liveId = rn && rn.live_run_id;
    const busy = !!liveId;
    // Which agent is the live run on (so we can light its tile, like a "running"
    // workflow). The live run may not be in a short page; match by id when present.
    const liveRun = (rn && rn.runs || []).find(r => r.id === liveId);
    const liveAgent = liveRun ? liveRun.agent_id : null;
    if (sub) sub.innerHTML = `${agents.length} agents${busy ? ' &middot; <span style="color:var(--info);font-weight:500">running</span>' : ''}`;

    // Mirror the Workflow Health tiles: the model tier is the trigger-equivalent
    // badge, and a status dot signals idle / running / pauses-for-approval.
    const modelTier = (m) => {
      const s = String(m || '');
      if (s.includes('haiku')) return { label: 'Haiku', color: 'var(--text-dim)' };
      if (s.includes('sonnet')) return { label: 'Sonnet', color: 'var(--text-dim)' };
      if (s.includes('opus')) return { label: 'Opus', color: 'var(--text-dim)' };
      return { label: s || 'model', color: 'var(--text-dim)' };
    };

    const tiles = agents.length ? agents.map(a => {
      const tier = modelTier(a.model);
      const running = a.id === liveAgent;
      const dotClass = running ? 'checking' : 'online';
      const statusText = running ? 'running' : (a.hitl ? 'approval' : 'idle');
      return `
        <div class="health-card" data-agent="${attr(a.id)}" title="${attr(a.tagline || a.description || a.name)}">
          <div class="health-card-name">${esc(a.name)}${a.hitl ? ' <span title="Pauses for your approval" aria-label="Pauses for your approval" style="color:var(--text-dim);font-size:11px">‖</span>' : ''}</div>
          <div class="health-card-meta">
            <span class="health-card-status"><span class="status-dot ${dotClass}"></span> ${statusText}</span>
            <span class="health-card-trigger" style="color:${tier.color}">${esc(tier.label)}</span>
          </div>
        </div>`;
    }).join('') : `<div class="empty-state"><p>No agents registered.</p></div>`;

    if (body) body.innerHTML = tiles;

    // Whole tile is clickable: open the fleet at that agent and its runs.
    body.querySelectorAll('.health-card[data-agent]').forEach(t => t.addEventListener('click', () => {
      window.__nav('agents', { tab: 'fleet', agentId: t.dataset.agent });
    }));
  } catch {
    if (sub) sub.textContent = 'LangGraph fleet';
    if (body) body.innerHTML = `<div style="color:var(--text-muted);font-size:12px;padding:8px 0">Could not load the LangGraph fleet.</div>`;
  }
}

function mountTimeline(el) {
  el.innerHTML = `
    <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:8px">
      <span class="time-relative" id="timeline-label"></span>
    </div>
    <div class="exec-timeline-wrap" id="exec-timeline-wrap">
      <div id="exec-timeline" class="exec-timeline"></div>
    </div>
    <div id="timeline-tooltip" class="tooltip" style="position:fixed;opacity:0;pointer-events:none;z-index:901;background:var(--bg-elevated);border:1px solid var(--border);box-shadow:0 4px 12px rgba(0,0,0,0.45);border-radius:5px;padding:6px 8px;min-width:112px;max-width:192px;font-size:11px"></div>
    <div style="display:flex;gap:14px;margin-top:10px">
      <span style="display:flex;align-items:center;gap:4px;font-size:11px;color:var(--text-dim)"><span class="exec-block exec-block--success" style="width:10px;height:10px;display:inline-block"></span> Success</span>
      <span style="display:flex;align-items:center;gap:4px;font-size:11px;color:var(--text-dim)"><span class="exec-block exec-block--error" style="width:10px;height:10px;display:inline-block"></span> Error</span>
      <span style="display:flex;align-items:center;gap:4px;font-size:11px;color:var(--text-dim)"><span class="exec-block exec-block--running" style="width:10px;height:10px;display:inline-block"></span> Running</span>
      <span style="display:flex;align-items:center;gap:4px;font-size:11px;color:var(--text-dim)"><span class="exec-block exec-block--silent" style="width:10px;height:10px;display:inline-block"></span> Silent error</span>
    </div>
  `;
}

function mountErrors(el) {
  el.innerHTML = `
    <div style="display:flex;align-items:center;gap:6px;margin-bottom:10px">
      <span id="error-pulse-dot" class="status-dot offline hidden" style="width:6px;height:6px"></span>
      <span id="error-count-badge" class="badge hidden">0</span>
      <div style="margin-left:auto;display:flex;gap:6px;align-items:center">
        <select id="dash-errors-range" title="How far back error reporting goes" style="width:auto;margin:0;padding:4px 8px;font-size:11px">
          ${lookbackOptionsHtml(getErrorLookback())}
        </select>
        <button id="sync-errors-btn" class="btn btn-sm btn-ghost" onclick="window.__syncErrors(this)">Sync from n8n</button>
        <button class="btn btn-sm btn-ghost" onclick="window.__nav('errors')">View all</button>
      </div>
    </div>
    <!-- Bounded so a noisy workflow cannot stretch the widget to fill the
         viewport. 40vh caps it to under half a laptop screen; inner scroll
         surfaces older rows without pushing every dashboard widget below. -->
    <div id="dashboard-errors" style="max-height:40vh;overflow-y:auto;padding-right:4px"></div>
  `;
  el.querySelector('#dash-errors-range')?.addEventListener('change', (e) => {
    setErrorLookback(e.target.value);
    loadDashboardData();
  });
}

function mountHealth(el) {
  el.innerHTML = `
    <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:10px">
      <span class="card-subtitle" id="health-subtitle"></span>
      <button class="btn btn-sm btn-ghost" onclick="window.__nav('workflows')">All workflows →</button>
    </div>
    <div id="health-grid" class="health-grid"></div>
  `;
}

function mountInstances(el) {
  el.innerHTML = `
    <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:10px">
      <span class="card-subtitle" id="instances-subtitle"></span>
      <button class="btn btn-sm btn-ghost" onclick="window.__nav('settings')">Manage →</button>
    </div>
    <div id="instances-filter"></div>
    <div id="instances-grid" style="display:grid;grid-template-columns:repeat(auto-fill,minmax(280px,1fr));gap:12px"></div>
  `;
}

// Workers: one tile per queue-mode instance with the pool, the queue and the last hour.
let _workersTimer = null;

function workersTile(c, series) {
  const n = v => (v && v.value !== null && v.value !== undefined ? Number(v.value).toLocaleString() : 'unknown');
  const counts = c.counts || {};
  const ready = c.workers_ready ?? 0;
  const want = c.workers_desired ?? 0;
  const cls = !want ? '' : ready >= want ? 'pill-success' : ready ? 'pill-warning' : 'pill-danger';
  const alerts = (c.alerts || []).length;
  const num = (label, v) => `<div><div style="font-size:11px;color:var(--text-muted)">${label}</div><div style="font-size:20px;line-height:1.2">${v}</div></div>`;
  return `<div style="border:1px solid ${alerts ? 'var(--error)' : 'var(--border-dim)'};border-radius:var(--radius);padding:12px;min-width:0">
    <div style="display:flex;justify-content:space-between;align-items:center;gap:8px">
      <span style="font-size:13px;font-weight:500;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(c.instance_name)}</span>
      ${want ? `<span class="pill ${cls}" style="font-size:10px;flex-shrink:0">workers ${ready}/${want} ready</span>` : ''}
    </div>
    <div style="font-size:11px;color:var(--text-muted);margin-top:2px">${esc(c.topology_summary || c.runtime || '')}${alerts ? ` · <span style="color:var(--error)">${alerts} alert${alerts > 1 ? 's' : ''}</span>` : ''}</div>
    <div style="display:flex;gap:22px;margin:10px 0 8px">${num('Waiting', n(counts.waiting))}${num('Active', n(counts.active))}${num('Failed', n(counts.failed))}</div>
    ${queueChart(series.points || [], series.since)}${workersChart(series.workers, series.since)}
  </div>`;
}

async function loadWorkersWidget() {
  const grid = document.getElementById('workers-widget-grid');
  if (!grid) return;
  try {
    const [all, insts] = await Promise.all([get('/api/queues/instances'), get('/api/n8n/instances')]);
    const active = (insts.instances || []).find(i => i.active);
    // The Overview is about the selected instance; the Workers page shows every queue-mode instance.
    const cards = (all.instances || []).filter(c => active && c.instance_id === active.id);
    const sub = document.getElementById('workers-widget-subtitle');
    // No worker pool (not queue mode): the widget leaves the page instead of showing an empty card.
    const shell = grid.closest('.widget');
    if (shell) shell.hidden = !cards.length;
    if (!cards.length) { grid.innerHTML = ''; return; }
    const hours = getWindow();
    const since = Date.now() / 1000 - hours * 3600;
    const series = await Promise.all(cards.map(c =>
      get(`/api/queues/instances/${encodeURIComponent(c.instance_id)}/series?hours=${hours}`).catch(() => ({ points: [], workers: [], since }))));
    if (!document.getElementById('workers-widget-grid')) return;
    grid.innerHTML = cards.map((c, i) => workersTile(c, series[i])).join('');
  } catch {
    grid.innerHTML = `<div style="font-size:12px;color:var(--text-muted)">Worker data is not available.</div>`;
  }
}

function mountWorkers(el) {
  el.innerHTML = `
    <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:10px">
      ${windowSelect('workers-widget-window')}
      <button class="btn btn-sm btn-ghost" onclick="window.__nav('queues')">Workers →</button>
    </div>
    <div id="workers-widget-grid" style="display:grid;grid-template-columns:1fr;gap:12px"></div>
  `;
  el.querySelector('#workers-widget-window').addEventListener('change', e => { setWindow(Number(e.target.value)); loadWorkersWidget(); });
  if (_workersTimer) clearInterval(_workersTimer);
  _workersTimer = pollWhileVisible(loadWorkersWidget, 5000);
  const shell = el.closest('.widget');
  if (shell) shell.hidden = true;
  loadWorkersWidget();
}

function mountAssistant(el) {
  assistantDock.mount(el);
}

// ── Data loading ─────────────────────────────────────────────────────────────

// A revisit paints the cached answers at once; when the background refresh
// brings a change, the stats redraw once (no second error sync).
let _dashRefresh = null;
function dashboardUpdated() {
  clearTimeout(_dashRefresh);
  _dashRefresh = setTimeout(() => {
    if (window.__currentView === 'dashboard' && document.getElementById('stats-grid')) loadDashboardData({ sync: false });
  }, 250);
}

async function loadDashboardData({ sync = true } = {}) {
  try {
    const lookback = getErrorLookback();
    const swr = { onUpdate: dashboardUpdated, live: () => window.__currentView === 'dashboard' };
    const [wfData, errData, execData, statusData, instData] = await Promise.all([
      cachedGet('/api/n8n/workflows?limit=250', swr),
      cachedGet(`/api/errors?limit=5&range=${encodeURIComponent(lookback)}`, swr),
      cachedGet('/api/n8n/executions?limit=50', swr),
      cachedGet('/api/status', swr),
      cachedGet('/api/n8n/instances', swr).catch(() => ({ instances: [] })),
    ]);

    _instanceMap = Object.fromEntries(
      (instData.instances || []).map(i => [i.id, { name: i.name || i.id, color: i.color || 'var(--text-dim)' }])
    );

    const workflows = wfData.workflows || [];
    const errors = errData.errors || [];
    const executions = execData.executions || [];
    const activeCount = workflows.filter(w => w.active).length;
    // Green runs Observe flagged as silently broken count on their own, not as success.
    const silentCount = executions.filter(e => e.silent).length;
    const successCount = executions.filter(e => e.status === 'success' && !e.silent).length;
    const errorCount = executions.filter(e => e.status === 'error').length;
    const totalExec = executions.length;
    const failRate = totalExec ? Math.round((errorCount / totalExec) * 100) : 0;
    const successRate = totalExec ? Math.round((successCount / totalExec) * 100) : 0;

    _executions = executions;
    const errCount = errData.count_range ?? errData.count_24h ?? 0;
    renderStats(workflows.length, activeCount, errCount, totalExec, successRate, failRate, statusData, silentCount, lookbackShort(lookback));
    renderLlmCostCard();
    renderTemplateDriftCard();
    renderTimeline(executions.slice(0, 30));
    renderHealthGrid(workflows, executions);
    renderErrors(errors, errCount);
  } catch (e) {
    const sg = document.getElementById('stats-grid');
    if (sg) sg.innerHTML = `<div class="empty-state" style="grid-column:1/-1"><p>Failed to load dashboard: ${esc(e.message)}</p></div>`;
  }
  // Auto-sync errors from n8n in the background; reload only the errors widget if new ones found
  if (!sync) return;
  syncErrors().then(async res => {
    if (res && res.synced > 0) {
      const errData = await get(`/api/errors?limit=5&range=${encodeURIComponent(getErrorLookback())}`);
      renderErrors(errData.errors || [], errData.count_range ?? errData.count_24h ?? 0);
    }
  }).catch(() => {});
}

async function loadInstances() {
  const el = document.getElementById('instances-grid');
  const sub = document.getElementById('instances-subtitle');
  if (!el) return;
  try {
    const data = await get('/api/n8n/instances');
    const instances = data.instances || [];
    if (sub) sub.textContent = `${instances.length} configured`;

    renderWelcomeSignIn(instances);

    if (!instances.length) {
      el.innerHTML = `
        <div style="grid-column:1/-1;padding:24px;text-align:center">
          <div style="color:var(--text-secondary);font-size:13px;margin-bottom:12px">No n8n instances connected yet.</div>
          <button class="btn btn-primary" onclick="window.__addInstance()">+ Add instance</button>
        </div>`;
      return;
    }

    // Active first; past a dozen, a search box and pages of 24.
    instances.sort((a, b) => (b.active ? 1 : 0) - (a.active ? 1 : 0));
    const bar = document.getElementById('instances-filter');
    if (bar) bar.innerHTML = filterBar('dash-inst', instances.length, { placeholder: 'Search instances' });
    el.innerHTML = instances.map(inst => {
      const color = inst.color || 'var(--accent)';
      const openUrl = inst.login_url || inst.url;
      const host = (() => { try { return new URL(openUrl).hostname; } catch { return openUrl; } })();
      return `
        <div class="dash-inst" data-id="${attr(inst.id)}" data-search="${attr(searchText(inst.name, host))}" style="display:flex;align-items:center;gap:12px;padding:14px 16px;background:var(--bg-input);border-radius:var(--radius);border:1px solid ${inst.active ? 'var(--border-bright)' : 'var(--border-dim)'}">
          <span style="width:10px;height:10px;border-radius:50%;background:${attr(color)};flex-shrink:0"></span>
          <div style="flex:1;min-width:0">
            <div style="display:flex;align-items:center;gap:6px;margin-bottom:2px">
              <span style="font-weight:500;font-size:13px">${esc(inst.name)}</span>
              ${inst.active ? `<span class="pill pill-success" style="font-size:9px">ACTIVE</span>` : ''}
            </div>
            <div style="font-size:11px;color:var(--text-dim);font-family:var(--font-mono);overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(host)}</div>
            <div id="dash-health-${attr(inst.id)}" style="margin-top:3px;min-height:14px"></div>
          </div>
          <div style="display:flex;gap:6px;flex-shrink:0">
            ${!inst.active ? `<button class="btn btn-sm btn-ghost" onclick="window.__dashSwitch('${jsStr(inst.id)}')">Switch</button>` : ''}
            <a href="${attr(safeUrl(openUrl))}" target="_blank" rel="noopener" class="btn btn-sm btn-ghost">Open ↗</a>
          </div>
        </div>
      `;
    }).join('');
    // Per-role readiness, filled in after the cards render: only for cards on screen, in batch reads.
    const probed = new Set();
    const probeShown = () => import('./settings.js').then(({ healthChips, fetchHealthBatched }) => {
      const ids = [...el.querySelectorAll('.dash-inst:not([hidden])')].map(c => c.dataset.id).filter(id => !probed.has(id));
      ids.forEach(id => probed.add(id));
      return fetchHealthBatched(ids, results => {
        for (const [id, h] of Object.entries(results)) {
          const node = document.getElementById(`dash-health-${id}`);
          if (node) node.innerHTML = healthChips(h);
        }
      });
    }).catch(() => {});
    const parent = el.parentElement;
    wireFilter(parent, 'dash-inst', '#instances-grid .dash-inst', { page: 24, onChange: () => probeShown() });
    if (!parent.querySelector('[data-lf="dash-inst"]')) probeShown();
  } catch (e) {
    if (el) el.innerHTML = `<div style="grid-column:1/-1" class="empty-state"><p>${esc(e.message)}</p></div>`;
  }
}

const WELCOME_KEY = 'agd_welcome_n8n_dismissed';
const WELCOME_EMPTY_KEY = 'agd_welcome_empty_dismissed';

function renderWelcomeSignIn(instances) {
  const slot = document.getElementById('welcome-n8n-slot');
  if (!slot) return;

  // Zero-instances state: show a one-click n8n deploy CTA.
  if (!instances.length) {
    if (localStorage.getItem(WELCOME_EMPTY_KEY) === '1') { slot.innerHTML = ''; return; }
    slot.innerHTML = `
      <div class="card" style="margin-bottom:20px;border-color:var(--accent)44">
        <div class="card-header">
          <span class="card-title">Welcome to n8n Agency</span>
          <button class="btn btn-sm btn-ghost" id="welcome-empty-dismiss" title="Dismiss">&times;</button>
        </div>
        <p style="font-size:12px;color:var(--text-secondary);margin:0 0 14px;line-height:1.5">
          No automation instances connected yet. Stand up n8n in Docker with one click — pre-configured admin account, ready in about a minute.
        </p>
        <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center">
          <button class="btn btn-primary" id="welcome-quickdeploy-n8n" style="display:inline-flex;align-items:center;gap:8px;font-weight:500">
            Set up n8n
          </button>
          <button class="btn btn-sm btn-ghost" id="welcome-browse-templates">Browse all templates →</button>
        </div>
        <p style="font-size:11px;color:var(--text-dim);margin:12px 0 0">
          Already have an n8n running somewhere? <a href="#" id="welcome-add-existing" style="color:var(--accent-text)">Add it manually →</a>
        </p>
      </div>
    `;
    document.getElementById('welcome-quickdeploy-n8n').addEventListener('click', () => {
      window.__nav('containers', { quickdeploy: 'n8n' });
    });
    document.getElementById('welcome-browse-templates').addEventListener('click', () => {
      window.__nav('containers', { openDeploy: true });
    });
    document.getElementById('welcome-add-existing').addEventListener('click', (e) => {
      e.preventDefault();
      if (window.__addInstance) window.__addInstance();
    });
    document.getElementById('welcome-empty-dismiss').addEventListener('click', () => {
      localStorage.setItem(WELCOME_EMPTY_KEY, '1');
      slot.innerHTML = '';
    });
    return;
  }

  const withLogin = instances.filter(i => i.has_login);
  if (!withLogin.length) { slot.innerHTML = ''; return; }

  const currentKey = withLogin.map(i => i.id).sort().join(',');
  if (localStorage.getItem(WELCOME_KEY) === currentKey) { slot.innerHTML = ''; return; }

  slot.innerHTML = `
    <div class="card" style="margin-bottom:20px;border-color:var(--accent)44">
      <div class="card-header">
        <span class="card-title">Welcome — sign in to n8n</span>
        <button class="btn btn-sm btn-ghost" id="welcome-dismiss" title="Dismiss">&times;</button>
      </div>
      <p style="font-size:12px;color:var(--text-secondary);margin:0 0 12px">
        Choose an instance and sign in with your n8n account.
      </p>
      <div id="welcome-buttons" style="display:flex;flex-wrap:wrap;gap:8px"></div>
    </div>
  `;

  const btnRow = document.getElementById('welcome-buttons');
  withLogin.forEach(inst => {
    const color = inst.color || 'var(--accent)';
    const btn = document.createElement('button');
    btn.className = 'btn btn-sm';
    btn.style.cssText = 'display:inline-flex;align-items:center;gap:8px';
    btn.innerHTML = `<span class="instance-dot" style="background:${attr(color)}"></span>`;
    btn.appendChild(document.createTextNode(`Sign in to ${inst.name}`));
    btn.addEventListener('click', () => {
      openSignIn(inst.id, inst.login_url || inst.url, { get, win: window })
        .catch(e => toast.error(e.message || 'Could not open n8n'));
    });
    btnRow.appendChild(btn);
  });

  document.getElementById('welcome-dismiss').addEventListener('click', () => {
    localStorage.setItem(WELCOME_KEY, currentKey);
    slot.innerHTML = '';
  });
}

window.__deleteExecution = window.__deleteExecution || (async (executionId, btn) => {
  const orig = btn.textContent;
  btn.disabled = true;
  btn.textContent = 'Deleting…';
  try {
    await del(`/api/errors/${encodeURIComponent(executionId)}`);
    btn.closest('.error-item')?.remove();
  } catch (e) {
    alert('Error: ' + e.message);
    btn.disabled = false;
    btn.textContent = orig;
  }
});

window.__syncErrors = async (btn) => {
  const orig = btn.textContent;
  btn.disabled = true;
  btn.textContent = 'Syncing…';
  try {
    const res = await syncErrors({ force: true });
    if (res.synced > 0) {
      toast.success(`Synced ${res.synced} error${res.synced === 1 ? '' : 's'} from n8n`);
      loadDashboardData();
    } else {
      toast.success('Already up to date');
    }
  } catch (e) { toast.error(e.message); }
  finally {
    btn.disabled = false;
    btn.textContent = orig;
  }
};

window.__dashSwitch = async (id) => {
  try {
    await post(`/api/n8n/instances/${id}/activate`);
    if (window.__refreshInstances) window.__refreshInstances();
    loadDashboardData();
    loadInstances();
    toast.success('Switched instance');
  } catch (e) { toast.error(e.message); }
};

// ── Stats ────────────────────────────────────────────────────────────────────

function renderStats(total, active, errors24h, runs, successRate, failRate, status, silent = 0, windowLabel = '24h') {
  const el = document.getElementById('stats-grid');
  if (!el) return;
  const instanceName = status.active_instance ? status.active_instance.name : '';
  el.innerHTML = `
    <div class="stat-card-accent stat-card-accent--info" style="cursor:pointer" onclick="window.__nav('workflows', { filter: 'all' })" title="View all workflows">
      <div class="stat-value">${total}</div>
      <div class="stat-label">Workflows</div>
      ${instanceName ? `<div class="stat-trend stat-trend--neutral">${esc(instanceName)}</div>` : ''}
    </div>
    <div class="stat-card-accent stat-card-accent--success" style="cursor:pointer" onclick="window.__nav('workflows', { filter: 'active' })" title="View active workflows">
      <div class="stat-value" style="color:var(--success)">${active}</div>
      <div class="stat-label">Active</div>
      <div class="stat-trend stat-trend--neutral">${total ? Math.round((active / total) * 100) : 0}% of total</div>
    </div>
    <div class="stat-card-accent stat-card-accent--error" style="cursor:pointer" onclick="window.__nav('errors')" title="View errors">
      <div class="stat-value" style="color:${failRate > 0 ? 'var(--error)' : 'var(--text-primary)'}">${failRate}%</div>
      <div class="stat-label">Failure Rate</div>
      <div class="stat-trend ${(errors24h > 0 || failRate > 20) ? 'stat-trend--down' : 'stat-trend--up'}">${errors24h > 0 ? `${errors24h} errors (${esc(windowLabel)})` : failRate > 20 ? `${failRate}% of recent runs failed` : 'All clear'}</div>
    </div>
    <div class="stat-card-accent stat-card-accent--warning" style="cursor:pointer" onclick="window.__nav('workflows')" title="View executions">
      <div class="stat-value">${runs}</div>
      <div class="stat-label">Executions</div>
      <div class="stat-trend ${successRate >= 80 ? 'stat-trend--up' : successRate >= 50 ? 'stat-trend--neutral' : 'stat-trend--down'}">${successRate}% success</div>
      ${silent > 0 ? `<div class="stat-trend stat-trend--down" style="color:var(--warning)" title="Runs n8n reported as success where a node failed or dropped its output" onclick="event.stopPropagation();window.__nav('observe')">${silent} silent failure${silent === 1 ? '' : 's'}</div>` : ''}
    </div>
  `;
}

// LLM spend card, appended to the stats grid; skipped when the module is off or unreachable.
async function renderLlmCostCard() {
  let card;
  try { card = await get('/api/llm-cost/card'); } catch { return; }
  const el = document.getElementById('stats-grid');
  if (!el || !card || !card.sources) return;
  const money = v => (v === null || v === undefined) ? '--' : `$${Number(v).toFixed(2)}`;
  const est = card.estimated ? ' <span style="font-size:10px;color:var(--text-dim)">EST</span>' : '';
  const q = card.worstQuota;
  const qPct = q && q.pct !== null && q.pct !== undefined ? Math.round(q.pct) : null;
  const trend = card.alerts > 0
    ? `<div class="stat-trend stat-trend--down">${card.alerts} alert${card.alerts === 1 ? '' : 's'}</div>`
    : qPct !== null
      ? `<div class="stat-trend ${qPct >= 90 ? 'stat-trend--down' : qPct >= 75 ? 'stat-trend--neutral' : 'stat-trend--up'}">${esc(q.label || q.scope || 'quota')} ${qPct}%</div>`
      : `<div class="stat-trend stat-trend--neutral">${money(card.spendMtd)} this month</div>`;
  // Two loads can overlap (first paint and a refresh); keep one tile.
  el.querySelectorAll('#llm-cost-stat').forEach(n => n.remove());
  el.insertAdjacentHTML('beforeend', `
    <div id="llm-cost-stat" class="stat-card-accent stat-card-accent--info" style="cursor:pointer" onclick="window.__nav('llm-cost')" title="LLM spend across providers and workstations">
      <div class="stat-value">${money(card.spendToday)}${est}</div>
      <div class="stat-label">LLM Spend Today</div>
      ${trend}
    </div>`);
}

// Template drift card: managed copies that differ from their template. Skipped
// when the Templates feature is off or nothing is managed yet.
async function renderTemplateDriftCard() {
  let s;
  try { s = await get('/api/templates/summary'); } catch { return; }
  const el = document.getElementById('stats-grid');
  if (!el || !s || !s.copies) return;
  const top = s.top && s.top[0];
  const go = s.drifted && top
    ? `window.__nav('templates',{templateId:'${jsStr(top.template_id)}',linkId:'${jsStr(top.link_id)}'})`
    : `window.__nav('templates')`;
  const list = (s.top || []).map(r => `${r.instance_name}: ${r.template_name} (${r.summary || 'changed'})`).join('\n');
  const title = s.drifted ? `Copies changed against their template:\n${list}` : 'Every managed copy matches its template';
  const trend = s.drifted
    ? `<div class="stat-trend stat-trend--down">${top ? esc(top.instance_name) + (s.drifted > 1 ? ` +${s.drifted - 1} more` : '') : ''}</div>`
    : s.broken
      ? `<div class="stat-trend stat-trend--down">${s.broken} missing or unreadable</div>`
      : `<div class="stat-trend stat-trend--up">All ${s.copies} in sync${s.behind ? `, ${s.behind} behind` : ''}</div>`;
  el.querySelectorAll('#tpl-drift-stat').forEach(n => n.remove());
  el.insertAdjacentHTML('beforeend', `
    <div id="tpl-drift-stat" class="stat-card-accent stat-card-accent--${s.drifted ? 'warning' : 'info'}" style="cursor:pointer" onclick="${esc(go)}" title="${attr(title)}">
      <div class="stat-value" style="color:${s.drifted ? 'var(--warning)' : 'var(--text-primary)'}">${s.drifted}<span style="font-size:13px;color:var(--text-secondary)"> / ${s.copies}</span></div>
      <div class="stat-label">Drifted From Template</div>
      ${trend}
    </div>`);
}

// ── Execution Timeline ───────────────────────────────────────────────────────

function renderTimeline(executions) {
  const el = document.getElementById('exec-timeline');
  const label = document.getElementById('timeline-label');
  if (!el) return;

  if (!el.dataset.wheelWired) {
    const wrap = document.getElementById('exec-timeline-wrap');

    const updateScrollShadows = () => {
      if (!wrap) return;
      const overflow = el.scrollWidth - el.clientWidth;
      if (overflow <= 0) { delete wrap.dataset.scrollLeft; delete wrap.dataset.scrollRight; return; }
      const atStart = el.scrollLeft <= 1;
      const atEnd   = el.scrollLeft >= overflow - 1;
      if (atStart) delete wrap.dataset.scrollLeft; else wrap.dataset.scrollLeft = '1';
      if (atEnd)   delete wrap.dataset.scrollRight; else wrap.dataset.scrollRight = '1';
    };

    el.addEventListener('wheel', (ev) => {
      if (Math.abs(ev.deltaX) > Math.abs(ev.deltaY)) return;
      if (el.scrollWidth <= el.clientWidth) return;
      ev.preventDefault();
      el.scrollLeft += ev.deltaY;
    }, { passive: false });

    let dragState = null;
    el.addEventListener('mousedown', (ev) => {
      if (ev.button !== 0) return;
      dragState = { startX: ev.clientX, startScroll: el.scrollLeft };
      el.classList.add('is-dragging');
    });
    window.addEventListener('mousemove', (ev) => {
      if (!dragState) return;
      el.scrollLeft = dragState.startScroll + (dragState.startX - ev.clientX);
    });
    const endDrag = () => { if (!dragState) return; dragState = null; el.classList.remove('is-dragging'); };
    window.addEventListener('mouseup', endDrag);
    window.addEventListener('mouseleave', endDrag);

    el.addEventListener('scroll', updateScrollShadows, { passive: true });
    window.addEventListener('resize', updateScrollShadows);

    // Open the clicked run in n8n.
    el.addEventListener('click', (ev) => {
      const url = ev.target.closest('.exec-block')?.dataset.url;
      if (url) window.open(safeUrl(url), '_blank');
    });

    el.dataset.wheelWired = '1';
    el.__updateNav = updateScrollShadows;
  }

  if (!executions.length) {
    el.innerHTML = '<div class="empty-state" style="padding:20px 0"><p>No recent executions</p></div>';
    el.__updateNav?.();
    return;
  }

  const ordered = [...executions].reverse();
  el.innerHTML = ordered.map((e, i) => {
    const execId = e.id || e.execution_id;
    const url = (e.workflow_id && execId && window.__n8nUrl)
      ? `${window.__n8nUrl}/workflow/${e.workflow_id}/executions/${execId}`
      : (window.__n8nUrl ? `${window.__n8nUrl}/executions` : '');
    return `<div class="exec-block exec-block--${e.silent ? 'silent' : statusClass(e.status)}"
         data-url="${attr(url)}"
         data-idx="${executions.length - 1 - i}"
         data-name="${attr(e.workflow_name)}"
         data-status="${e.silent ? 'silent error' : attr(e.status)}"
         data-time="${relativeTime(e.started_at)}">
    </div>`;
  }).join('');

  if (label) label.textContent = `Last ${executions.length} runs`;
  el.__updateNav?.();

  const tooltip = document.getElementById('timeline-tooltip');
  if (!tooltip) return;

  el.addEventListener('mouseover', (ev) => {
    const block = ev.target.closest('.exec-block');
    if (!block) return;
    // dataset values are decoded text. They are set as text, never as markup.
    const { name, status, time } = block.dataset;
    tooltip.innerHTML = `
      <div data-tt="name" style="font-weight:500;margin-bottom:1px"></div>
      <div style="display:flex;gap:6px;align-items:center">
        <span data-tt="status" class="pill pill-${status === 'silent error' ? 'silent' : statusClass(status)}" style="font-size:8px"></span>
        <span data-tt="time" class="time-relative"></span>
      </div>
      <div style="font-size:8px;color:rgba(255,255,255,.5);margin-top:2px">Click to open in n8n ↗</div>
    `;
    tooltip.querySelector('[data-tt="name"]').textContent = name;
    tooltip.querySelector('[data-tt="status"]').textContent = status;
    tooltip.querySelector('[data-tt="time"]').textContent = time;
    const rect = block.getBoundingClientRect();
    const gap = 24;
    tooltip.style.left = `${rect.left + rect.width / 2}px`;
    tooltip.style.transform = 'translateX(-50%)';
    tooltip.style.top = '-9999px'; // off-screen while browser lays out new content
    requestAnimationFrame(() => {
      const ttH = tooltip.getBoundingClientRect().height;
      tooltip.style.top = rect.top - gap >= ttH
        ? `${rect.top - gap - ttH}px`
        : `${rect.bottom + gap}px`;
      tooltip.style.opacity = '1';
    });
  }, true);

  el.addEventListener('mouseout', (ev) => {
    if (ev.target.closest('.exec-block')) tooltip.style.opacity = '0';
  }, true);
  el.addEventListener('click', () => { tooltip.style.opacity = '0'; });
}

// ── Workflow Health Grid ─────────────────────────────────────────────────────

function renderHealthGrid(workflows, executions) {
  const subtitle = document.getElementById('health-subtitle');
  const el = document.getElementById('health-grid');
  if (!el) return;

  const active = workflows.filter(w => w.active);
  if (subtitle) subtitle.textContent = `${active.length} active / ${workflows.length} total`;

  if (!active.length) {
    el.innerHTML = '<div class="empty-state"><p>No active workflows</p></div>';
    return;
  }

  const lastStatus = {};
  for (const e of executions) {
    if (!lastStatus[e.workflow_name]) lastStatus[e.workflow_name] = e.status;
  }

  const display = active.slice(0, 12);
  const remaining = active.length - display.length;

  el.innerHTML = display.map(w => {
    const status = lastStatus[w.name] || 'active';
    const dotClass = status === 'error' ? 'offline' : status === 'running' ? 'checking' : 'online';
    return `
      <div class="health-card" data-wf-id="${attr(w.id)}" data-wf-name="${attr(w.name)}" data-wf-status="${attr(status)}" style="cursor:pointer">
        <div class="health-card-name" title="${attr(w.name)}">${esc(w.name)}</div>
        <div class="health-card-meta">
          <span class="health-card-status"><span class="status-dot ${dotClass}"></span> ${status}</span>
          <span class="health-card-trigger">${triggerIcon(w.trigger_type)}</span>
        </div>
      </div>
    `;
  }).join('') + (remaining > 0 ? `<div class="health-card" style="display:flex;align-items:center;justify-content:center;cursor:pointer;color:var(--text-dim)" onclick="window.__nav('workflows')">+${remaining} more</div>` : '');

  el.querySelectorAll('.health-card[data-wf-id]').forEach(card => {
    card.addEventListener('click', () => {
      openWorkflowDrawer(card.dataset.wfId, card.dataset.wfName, card.dataset.wfStatus);
    });
  });
}

// ── Error Feed ───────────────────────────────────────────────────────────────

function renderErrors(errors, count24h) {
  const el = document.getElementById('dashboard-errors');
  const badge = document.getElementById('error-count-badge');
  if (!el) return;

  if (badge && count24h > 0) {
    badge.textContent = count24h;
    badge.classList.remove('hidden');
  }

  el.innerHTML = errors.length
    ? errors.map(renderErrorItem).join('')
    : '<div class="empty-state" style="padding:20px 0"><p>No recent errors</p></div>';
}

function prependError(error) {
  const el = document.getElementById('dashboard-errors');
  if (!el) return;
  el.querySelector('.empty-state')?.remove();
  const div = document.createElement('div');
  div.innerHTML = renderErrorItem(error);
  el.prepend(div.firstElementChild);
  const badge = document.getElementById('error-count-badge');
  if (badge) {
    badge.textContent = (parseInt(badge.textContent) || 0) + 1;
    badge.classList.remove('hidden');
  }
}

function _instanceBadge(id) {
  const inst = _instanceMap[id];
  const name = inst ? inst.name : (id ? 'unknown' : 'no instance');
  const color = inst && inst.color ? inst.color : 'var(--text-dim)';
  return `<span class="instance-badge" title="${attr(id)}" style="display:inline-flex;align-items:center;gap:4px;font-size:10px;padding:2px 6px;border-radius:var(--radius);background:var(--bg-input);color:var(--text-secondary);font-family:var(--font-mono)">`
    + `<span style="width:6px;height:6px;border-radius:50%;background:${attr(color)}"></span>`
    + `${esc(name)}</span>`;
}

function renderErrorItem(e) {
  const n8nBase = (window.__n8nUrl || '').replace(/\/$/, '');
  const n8nExecUrl = e.execution_id && e.workflow_id && n8nBase
    ? `${n8nBase}/workflow/${encodeURIComponent(e.workflow_id)}/executions/${encodeURIComponent(e.execution_id)}`
    : '';
  return `
    <div class="error-item" onclick="this.classList.toggle('expanded')">
      <div class="error-item-header" style="display:flex;justify-content:space-between;align-items:center;gap:8px">
        <span class="error-item-workflow" style="display:flex;align-items:center;gap:8px;flex:1;min-width:0">
          ${_instanceBadge(e.instance_id)}
          <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(e.workflow_name)}</span>
        </span>
        <span class="time-relative">${relativeTime(e.occurred_at)}</span>
      </div>
      <div class="error-item-message">${esc(e.error_message)}</div>
      <div class="error-item-detail">
        ${e.node_name ? `<div><strong>Node:</strong> ${esc(e.node_name)}</div>` : ''}
        <div><strong>Type:</strong> ${esc(e.error_type)}</div>
        ${e.execution_id ? `<div><strong>Execution:</strong> <code style="display:inline;padding:2px 6px;font-size:11px">${esc(e.execution_id)}</code></div>` : ''}
        <code>${esc(e.error_message)}</code>
        <div style="display:flex;gap:8px;margin-top:10px" onclick="event.stopPropagation()">
          <button class="btn btn-sm btn-primary" onclick="window.__nav('workflows',{selectId:'${jsStr(e.workflow_id)}'})">View workflow</button>
          ${n8nExecUrl ? `<a class="btn btn-sm btn-ghost" href="${attr(safeUrl(n8nExecUrl))}" target="_blank" rel="noopener">Open in n8n</a>` : ''}
          ${e.execution_id ? `<button class="btn btn-sm btn-danger" onclick="window.__deleteExecution('${jsStr(e.execution_id)}', this)">Delete this error</button>` : ''}
        </div>
      </div>
    </div>
  `;
}

// ── Execution Detail Modal ───────────────────────────────────────────────────

async function openExecModal(exec) {
  document.getElementById('exec-detail-modal')?.remove();

  const statusCls = statusClass(exec.status);
  const modal = document.createElement('div');
  modal.id = 'exec-detail-modal';
  modal.className = 'modal';
  modal.onclick = (e) => { if (e.target === modal) modal.remove(); };

  const errorSection = exec.error_message ? `
    <div style="margin-top:12px">
      <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:6px">
        <span style="font-size:12px;font-weight:500;color:var(--error)">Error</span>
        <button class="btn btn-sm btn-ghost" onclick="window.__copyExecError('${jsStr(exec.execution_id || '')}')">Copy error</button>
      </div>
      <pre id="exec-error-${attr(exec.execution_id || 'x')}" style="background:var(--bg-void);border:1px solid var(--border-dim);border-radius:var(--radius);padding:10px 12px;font-size:11px;font-family:var(--font-mono);color:var(--error);overflow-x:auto;white-space:pre-wrap;max-height:200px;overflow-y:auto">${esc(exec.error_message)}</pre>
    </div>
  ` : '';

  modal.innerHTML = `
    <div class="modal-content" style="max-width:560px">
      <div style="display:flex;justify-content:space-between;align-items:start;margin-bottom:16px">
        <div>
          <h2 style="margin:0 0 4px;font-size:16px">${esc(exec.workflow_name)}</h2>
          <div style="display:flex;align-items:center;gap:8px">
            <span class="pill pill-${statusCls}" style="font-size:10px">${exec.status}</span>
            <span style="font-size:12px;color:var(--text-secondary)">${relativeTime(exec.started_at)}</span>
          </div>
        </div>
        <button class="btn btn-sm btn-ghost" onclick="document.getElementById('exec-detail-modal').remove()" style="font-size:18px;padding:2px 8px">&times;</button>
      </div>
      <div style="display:grid;grid-template-columns:1fr 1fr 1fr;gap:10px;margin-bottom:12px">
        <div style="background:var(--bg-input);border-radius:var(--radius);padding:8px 10px">
          <div style="font-size:10px;color:var(--text-dim);margin-bottom:2px">STARTED</div>
          <div style="font-size:12px">${exec.started_at ? new Date(exec.started_at).toLocaleTimeString() : '—'}</div>
        </div>
        <div style="background:var(--bg-input);border-radius:var(--radius);padding:8px 10px">
          <div style="font-size:10px;color:var(--text-dim);margin-bottom:2px">DURATION</div>
          <div style="font-size:12px" id="exec-duration">—</div>
        </div>
        <div style="background:var(--bg-input);border-radius:var(--radius);padding:8px 10px">
          <div style="font-size:10px;color:var(--text-dim);margin-bottom:2px">EXECUTION ID</div>
          <div style="font-size:11px;font-family:var(--font-mono);overflow:hidden;text-overflow:ellipsis">${esc(exec.execution_id || '—')}</div>
        </div>
      </div>
      ${errorSection}
      <div id="exec-detail-loading" style="margin-top:12px;font-size:12px;color:var(--text-dim)">Loading full details…</div>
    </div>
  `;

  document.body.appendChild(modal);

  window.__execErrors = window.__execErrors || {};
  window.__execErrors[exec.execution_id] = exec.error_message || '';

  if (exec.execution_id) {
    try {
      const detail = await get(`/api/n8n/executions/${exec.execution_id}`);
      const loadingEl = document.getElementById('exec-detail-loading');
      if (!loadingEl) return;

      const duration = detail.started_at && detail.finished_at
        ? `${((new Date(detail.finished_at) - new Date(detail.started_at)) / 1000).toFixed(1)}s`
        : '—';
      const durEl = document.getElementById('exec-duration');
      if (durEl) durEl.textContent = duration;

      const nodes = detail.data?.resultData?.runData || {};
      const failedNodes = Object.entries(nodes)
        .filter(([, runs]) => runs?.some(r => r.error))
        .map(([name, runs]) => ({ name, error: runs.find(r => r.error)?.error?.message || 'Unknown error' }));

      if (failedNodes.length) {
        const fullError = failedNodes.map(n => `[${n.name}] ${n.error}`).join('\n');
        window.__execErrors[exec.execution_id] = fullError;
        const errEl = document.getElementById(`exec-error-${exec.execution_id}`);
        if (errEl) errEl.textContent = fullError;
        loadingEl.innerHTML = `<span style="color:var(--error)">${failedNodes.length} failed node${failedNodes.length > 1 ? 's' : ''}</span>`;
      } else {
        loadingEl.innerHTML = `<span style="color:var(--success)">${Object.keys(nodes).length} nodes completed</span>`;
      }

      if (window.__n8nUrl && exec.execution_id) {
        loadingEl.innerHTML += ` &nbsp;<a href="${attr(safeUrl(`${window.__n8nUrl}/workflow/${encodeURIComponent(detail.workflowId || '')}/executions/${encodeURIComponent(exec.execution_id)}`))}" target="_blank" rel="noopener" style="color:var(--accent-text);font-size:12px">Open in n8n ↗</a>`;
      }
    } catch {
      const loadingEl = document.getElementById('exec-detail-loading');
      if (loadingEl) loadingEl.innerHTML = '';
    }
  } else {
    const loadingEl = document.getElementById('exec-detail-loading');
    if (loadingEl) loadingEl.innerHTML = '';
  }
}

window.__copyExecError = (execId) => {
  const text = (window.__execErrors || {})[execId] || '';
  if (!text) return;
  navigator.clipboard.writeText(text).then(() => toast.success('Error copied!')).catch(() => {
    document.getElementById(`exec-error-${execId}`)?.select?.();
  });
};

// ── Workflow detail drawer ───────────────────────────────────────────────────

let _wfDrawerEscHandler = null;

async function openWorkflowDrawer(workflowId, workflowName, wfStatus) {
  // Close any existing drawer first.
  const prev = document.getElementById('agd-step-panel');
  if (prev) { prev.remove(); }
  if (_wfDrawerEscHandler) { document.removeEventListener('keydown', _wfDrawerEscHandler); _wfDrawerEscHandler = null; }
  document.getElementById('agd-drawer-scrim')?.remove();

  const scrim = document.createElement('div');
  scrim.id = 'agd-drawer-scrim';
  scrim.className = 'drawer-scrim';
  document.body.appendChild(scrim);

  const panel = document.createElement('div');
  panel.id = 'agd-step-panel';
  panel.className = 'agd-step-panel agd-step-panel--wide';
  panel.setAttribute('role', 'dialog');
  panel.setAttribute('aria-modal', 'false');
  panel.setAttribute('aria-label', `Workflow: ${workflowName}`);

  panel.innerHTML = `
    <div class="agd-step-panel-header">
      <span class="agd-step-panel-title">${esc(workflowName)}</span>
      <div style="display:flex;gap:8px;align-items:center;flex-shrink:0">
        <button class="btn btn-sm btn-ghost" id="agd-wf-nav-btn" style="font-size:12px">View in Workflows →</button>
        <button class="agd-step-panel-close" id="agd-panel-close" aria-label="Close">&#x2715;</button>
      </div>
    </div>
    <div class="agd-step-panel-body" id="agd-wf-drawer-body">
      <div class="spinner"></div>
    </div>
  `;

  document.body.appendChild(panel);
  requestAnimationFrame(() => requestAnimationFrame(() => panel.classList.add('is-open')));

  function closeDrawer() {
    panel.classList.remove('is-open');
    scrim.remove();
    panel.addEventListener('transitionend', () => panel.remove(), { once: true });
    if (_wfDrawerEscHandler) { document.removeEventListener('keydown', _wfDrawerEscHandler); _wfDrawerEscHandler = null; }
    document.removeEventListener('agd:view-changed', navHandler);
  }

  scrim.addEventListener('click', closeDrawer);
  const navHandler = () => closeDrawer();
  document.addEventListener('agd:view-changed', navHandler);

  document.getElementById('agd-panel-close').addEventListener('click', closeDrawer);
  document.getElementById('agd-wf-nav-btn').addEventListener('click', () => {
    closeDrawer();
    window.__nav('workflows', { selectId: workflowId });
  });

  _wfDrawerEscHandler = (e) => { if (e.key === 'Escape') closeDrawer(); };
  document.addEventListener('keydown', _wfDrawerEscHandler);

  // Fetch full workflow data and render the feature-complete detail panel.
  const bodyEl = document.getElementById('agd-wf-drawer-body');
  try {
    const [wf, execData] = await Promise.all([
      get(`/api/n8n/workflows/${workflowId}`),
      get(`/api/n8n/executions?workflow_id=${workflowId}&limit=15`),
    ]);
    const executions = execData.executions || [];
    if (!bodyEl) return;
    bodyEl.innerHTML = '';
    bodyEl.appendChild(WorkflowDetailPanel(wf, executions, {
      onActivate: async (id, active) => {
        try {
          const result = await post(`/api/n8n/workflows/${id}/active`, { active });
          if (result.success) {
            toast.success(`Workflow ${active ? 'activated' : 'deactivated'}`);
            loadDashboardData();
            openWorkflowDrawer(id, wf.name, active ? 'success' : 'active');
          } else {
            toast.error(result.error || 'Failed');
          }
        } catch (e) { toast.error(e.message); }
      },
      onInject: (id) => {
        if (window.__injectDashboardTrigger) window.__injectDashboardTrigger(id);
      },
      onRemove: (id) => {
        if (window.__removeDashboardTrigger) window.__removeDashboardTrigger(id);
      },
      onDelete: async (id) => {
        if (!confirm(`Delete workflow "${wf.name}"? This cannot be undone.`)) return;
        try {
          const result = await fetch(`/api/n8n/workflows/${id}`, { method: 'DELETE' }).then(r => r.json()).finally(() => invalidate());
          if (result.success) {
            toast.success(`Deleted: ${wf.name}`);
            closeDrawer();
            loadDashboardData();
          } else {
            toast.error(result.error || 'Delete failed');
          }
        } catch (e) { toast.error(e.message); }
      },
      onAnalyze: (execId, wfName, wfId) => {
        if (window.__analyzeExec) window.__analyzeExec(execId, wfName, wfId);
      },
    }));
  } catch (e) {
    if (bodyEl) bodyEl.innerHTML = `<div class="empty-state"><p style="color:var(--error)">Failed to load: ${esc(e.message)}</p></div>`;
  }
}

// ── Utilities ────────────────────────────────────────────────────────────────

function relativeTime(iso) {
  if (!iso) return 'just now';
  const ms = Date.now() - new Date(iso).getTime();
  const s = Math.floor(ms / 1000);
  if (s < 60) return 'just now';
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m ago`;
  const h = Math.floor(m / 60);
  if (h < 24) return `${h}h ago`;
  const d = Math.floor(h / 24);
  if (d < 7) return `${d}d ago`;
  return new Date(iso).toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
}

function statusClass(s) {
  if (s === 'success') return 'success';
  if (s === 'error') return 'error';
  if (s === 'running') return 'running';
  if (s === 'waiting') return 'waiting';
  return 'success';
}

function triggerIcon(t) {
  if (t === 'webhook') return 'webhook';
  if (t === 'schedule') return 'schedule';
  if (t === 'manual') return 'manual';
  if (t === 'error') return 'error';
  return t || 'other';
}
