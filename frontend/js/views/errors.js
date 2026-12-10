/**
 * Errors view — grouped-by-default feed with instance badges.
 *
 * Default: groups by (workflow, node, error_type) so 80 identical OAuth
 * failures collapse into one row with a ×count. Toggle to Flat to see
 * every occurrence. Both modes show the originating n8n instance as a
 * colored chip so the user knows which stack produced each error.
 */

import { get, post, del, apiFetch, onEvent, inScope, cachedGet, syncErrors } from '../api.js';
import { renderMd } from '../lib/markdown.js';
import { openTraceModal } from '../components/trace-waterfall.js';
import { getErrorLookback, setErrorLookback, lookbackOptionsHtml, LOOKBACK_OPTIONS } from '../error-prefs.js';
import { esc, attr, jsStr } from '../lib/html.js';

let unsub = null;

// Open the Observe trace for an error's execution on its own instance.
window.__observeError = (btn) => {
  const execId = btn.dataset.exec;
  if (!execId) return;
  openTraceModal({ execId, instanceId: btn.dataset.inst || '', title: `Trace · ${btn.dataset.wf || 'workflow'} · exec ${execId}` });
};

// Rows the Observe health check raised (mirrors backend health.SILENT_ERROR_TYPE).
const SILENT_TYPE = 'Silent failure';

function silentBadge() {
  return '<span class="pill pill-silent" title="Run reported success, but a node dropped its work">&#9888; Silent</span>';
}

function traceBtn(execId, wfName, instId) {
  return `<button class="btn btn-sm btn-ghost" data-wf="${attr(wfName)}" data-exec="${attr(execId)}" data-inst="${attr(instId)}" onclick="event.stopPropagation();window.__observeError(this)" title="View this execution's OpenTelemetry trace">&#128202; Trace</button>`;
}

const VIEW_STORAGE_KEY = 'ageniusdesk:errors_view';
const VALID_RANGES = new Set(LOOKBACK_OPTIONS.map(o => o.value));
const VALID_VIEWS = new Set(['grouped', 'flat']);

let _instanceMap = {};

function getInitialRange() {
  return getErrorLookback();
}

function getInitialView() {
  try {
    const stored = sessionStorage.getItem(VIEW_STORAGE_KEY);
    if (stored && VALID_VIEWS.has(stored)) return stored;
  } catch { /* ignore */ }
  return 'grouped';
}

function rangeLabel(range) {
  if (range === 'all') return 'all time';
  const o = LOOKBACK_OPTIONS.find(x => x.value === range);
  return o ? o.label.toLowerCase() : 'last 24h';
}

async function loadInstanceMap() {
  try {
    const d = await get('/api/n8n/instances');
    _instanceMap = Object.fromEntries(
      (d.instances || []).map(i => [i.id, { name: i.name || i.id, color: i.color || 'var(--text-dim)' }])
    );
  } catch {
    _instanceMap = {};
  }
}

function instanceBadge(id) {
  const inst = _instanceMap[id];
  const name = inst ? inst.name : (id ? 'unknown' : 'no instance');
  const color = inst && inst.color ? inst.color : 'var(--text-dim)';
  return `<span class="instance-badge" title="${attr(id)}" style="display:inline-flex;align-items:center;gap:4px;font-size:10px;padding:2px 6px;border-radius:var(--radius);background:var(--bg-input);color:var(--text-secondary);font-family:var(--font-mono)">`
    + `<span style="width:6px;height:6px;border-radius:50%;background:${attr(color)}"></span>`
    + `${esc(name)}</span>`;
}

export async function render(container) {
  const initialRange = getInitialRange();
  const initialView = getInitialView();

  container.innerHTML = `
    <div class="section-header">
      <div>
        <h2 class="section-title">Workflow errors</h2>
        <span style="font-size:12px;color:var(--text-secondary)" id="error-count-label">Loading…</span>
      </div>
      <div style="display:flex;gap:8px;align-items:center">
        <div class="toggle-group" style="display:inline-flex;border:1px solid var(--border-dim);border-radius:var(--radius);overflow:hidden">
          <button class="btn btn-sm btn-ghost errors-view-btn" data-view="grouped" style="border-radius:0;${initialView==='grouped' ? 'background:var(--bg-input);color:var(--text-primary)' : ''}">Grouped</button>
          <button class="btn btn-sm btn-ghost errors-view-btn" data-view="flat" style="border-radius:0;${initialView==='flat' ? 'background:var(--bg-input);color:var(--text-primary)' : ''}">Flat</button>
        </div>
        <label style="display:flex;align-items:center;gap:6px;margin:0;font-size:12px;color:var(--text-secondary)">
          <span>Range</span>
          <select id="errors-range-select" style="width:auto;margin-top:0;padding:6px 10px;font-size:12px">
            ${lookbackOptionsHtml(initialRange)}
          </select>
        </label>
        <button class="btn btn-sm btn-danger" id="clear-errors-btn">Clear all</button>
      </div>
    </div>
    <div class="card">
      <div id="error-feed"><div class="spinner"></div></div>
    </div>
  `;

  await loadInstanceMap();

  document.getElementById('clear-errors-btn').addEventListener('click', clearErrors);

  document.querySelectorAll('.errors-view-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      const v = btn.dataset.view;
      if (!VALID_VIEWS.has(v)) return;
      try { sessionStorage.setItem(VIEW_STORAGE_KEY, v); } catch { /* ignore */ }
      document.querySelectorAll('.errors-view-btn').forEach(b => {
        const active = b.dataset.view === v;
        b.style.background = active ? 'var(--bg-input)' : '';
        b.style.color = active ? 'var(--text-primary)' : '';
      });
      loadErrors();
    });
  });

  const rangeSelect = document.getElementById('errors-range-select');
  rangeSelect.addEventListener('change', () => {
    const value = rangeSelect.value;
    if (!VALID_RANGES.has(value)) return;
    setErrorLookback(value);
    loadErrors();
  });

  if (unsub) unsub();
  unsub = onEvent('error', (data) => {
    // Live event: only surface when current view scope matches the incoming
    // event's instance_id. In grouped mode we reload to keep counts honest.
    // Broadcasts are fleet-wide on the wire, so the workspace filter is here.
    if (!inScope(data.instance_id)) return;
    if (getCurrentView() === 'grouped') {
      loadErrors();
    } else {
      prependError(data);
    }
    updateBadge();
  });

  loadErrors();
  syncErrors().then(res => { if (res && res.synced > 0) loadErrors(); }).catch(() => {});
}

function getCurrentRange() {
  const select = document.getElementById('errors-range-select');
  const value = select ? select.value : getInitialRange();
  return VALID_RANGES.has(value) ? value : getErrorLookback();
}

function getCurrentView() {
  const btn = document.querySelector('.errors-view-btn[data-view][style*="var(--bg-input)"]');
  if (btn && VALID_VIEWS.has(btn.dataset.view)) return btn.dataset.view;
  return getInitialView();
}

async function loadErrors() {
  const el = document.getElementById('error-feed');
  const range = getCurrentRange();
  const view = getCurrentView();
  // A revisit paints the last feed at once and repaints if the refresh brings new rows.
  const swr = { onUpdate: loadErrors, live: () => el?.isConnected && window.__currentView === 'errors' };
  try {
    if (view === 'grouped') {
      const data = await cachedGet(`/api/errors/grouped?limit=100&range=${encodeURIComponent(range)}`, swr);
      const groups = data.groups || [];
      const rangeCount = (data.count_range !== undefined) ? data.count_range : (data.count_24h || 0);
      const label = document.getElementById('error-count-label');
      if (label) label.textContent = `${rangeCount} in ${rangeLabel(range)} · ${groups.length} group${groups.length === 1 ? '' : 's'}`;
      updateBadge(data.count_24h);

      if (!groups.length) {
        el.innerHTML = '<div class="empty-state"><h3>No errors</h3><p>Errors on the active instance will appear here in real-time</p></div>';
        return;
      }
      el.innerHTML = groups.map(renderGroupItem).join('');
    } else {
      const data = await cachedGet(`/api/errors?limit=100&range=${encodeURIComponent(range)}`, swr);
      const errors = data.errors || [];
      const rangeCount = (data.count_range !== undefined) ? data.count_range : (data.count_24h || 0);
      const label = document.getElementById('error-count-label');
      if (label) label.textContent = `${rangeCount} in ${rangeLabel(range)} · ${errors.length} row${errors.length === 1 ? '' : 's'}`;
      updateBadge(data.count_24h);

      if (!errors.length) {
        el.innerHTML = '<div class="empty-state"><h3>No errors</h3><p>Errors on the active instance will appear here in real-time</p></div>';
        return;
      }
      el.innerHTML = errors.map(renderErrorItem).join('');
    }
  } catch (e) {
    el.innerHTML = `<div class="empty-state"><p>Failed to load errors: ${esc(e.message)}</p></div>`;
  }
}

function prependError(error) {
  const feed = document.getElementById('error-feed');
  if (!feed) return;
  const empty = feed.querySelector('.empty-state');
  if (empty) empty.remove();
  const div = document.createElement('div');
  div.innerHTML = renderErrorItem(error);
  feed.prepend(div.firstElementChild);
}

function executionLink(workflowId, executionId) {
  if (!workflowId || !executionId || !window.__n8nUrl) return '';
  try {
    const url = new URL(window.__n8nUrl);
    if (!['http:', 'https:'].includes(url.protocol)) return '';
    url.search = '';
    url.hash = '';
    url.pathname = url.pathname.replace(/\/$/, '') +
      '/workflow/' + encodeURIComponent(workflowId) + '/executions/' + encodeURIComponent(executionId);
    return url.href;
  } catch { return ''; }
}

function renderGroupItem(g) {
  const n8nExecUrl = executionLink(g.workflow_id, g.last_execution_id);
  return `
    <div class="error-item" onclick="this.classList.toggle('expanded')">
      <div class="error-item-header" style="display:flex;justify-content:space-between;align-items:center;gap:8px">
        <span class="error-item-workflow" style="display:flex;align-items:center;gap:8px;flex:1;min-width:0">
          ${instanceBadge(g.instance_id)}
          ${g.error_type === SILENT_TYPE ? silentBadge() : ''}
          <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(g.workflow_name)}</span>
        </span>
        <span style="display:flex;gap:8px;align-items:center;flex-shrink:0">
          <span class="error-count-pill" style="background:var(--bg-input);padding:2px 8px;border-radius:var(--radius);font-size:11px;color:var(--text-primary);font-weight:500">×${g.count}</span>
          <span class="error-item-time">${formatTime(g.last_occurred)}</span>
        </span>
      </div>
      <div class="error-item-message">${[g.node_name ? `<strong>${esc(g.node_name)}</strong>` : '', esc(g.error_type || ''), esc(g.last_error_message || '')].filter(Boolean).join(' · ')}</div>
      <div class="error-item-detail">
        <div><strong>Workflow ID:</strong> <code style="display:inline;padding:2px 6px;font-size:11px">${esc(g.workflow_id)}</code></div>
        ${g.node_name ? `<div><strong>Node:</strong> ${esc(g.node_name)}</div>` : ''}
        <div><strong>Type:</strong> ${esc(g.error_type)}</div>
        <div><strong>First seen:</strong> ${formatTime(g.first_occurred)}</div>
        <div><strong>Last seen:</strong> ${formatTime(g.last_occurred)}</div>
        ${g.last_execution_id ? `<div><strong>Last execution:</strong> <code style="display:inline;padding:2px 6px;font-size:11px">${esc(g.last_execution_id)}</code></div>` : ''}
        <code>${esc(g.last_error_message || '')}</code>
        <div style="display:flex;gap:8px;margin-top:10px;flex-wrap:wrap" onclick="event.stopPropagation()">
          <button class="btn btn-sm btn-primary" onclick="window.__nav('workflows',{selectId:'${jsStr(g.workflow_id)}'})">View workflow</button>
          ${n8nExecUrl ? `<a class="btn btn-sm btn-ghost" href="${attr(n8nExecUrl)}" target="_blank" rel="noopener">Open last in n8n</a>` : ''}
          ${g.last_execution_id ? traceBtn(g.last_execution_id, g.workflow_name, g.instance_id) : ''}
          ${g.last_execution_id ? `<button class="btn btn-sm btn-primary" onclick="window.__triageError('${jsStr(g.last_execution_id)}', this)" title="Run the Error Triage agent on the most recent execution in this group">Triage last with AI</button>` : ''}
          <button class="btn btn-sm btn-danger" onclick="window.__clearGroup('${jsStr(g.workflow_id)}','${jsStr(g.node_name || '')}','${jsStr(g.error_type)}', ${g.count}, this)">Clear Group (×${g.count})</button>
        </div>
        <div class="triage-slot" style="margin-top:10px"></div>
      </div>
    </div>
  `;
}

function renderErrorItem(e) {
  const n8nExecUrl = executionLink(e.workflow_id, e.execution_id);
  return `
    <div class="error-item" onclick="this.classList.toggle('expanded')">
      <div class="error-item-header" style="display:flex;justify-content:space-between;align-items:center;gap:8px">
        <span class="error-item-workflow" style="display:flex;align-items:center;gap:8px;flex:1;min-width:0">
          ${instanceBadge(e.instance_id)}
          ${e.error_type === SILENT_TYPE ? silentBadge() : ''}
          <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(e.workflow_name)}</span>
        </span>
        <span class="error-item-time">${formatTime(e.occurred_at)}</span>
      </div>
      <div class="error-item-message">${esc(e.error_message)}</div>
      <div class="error-item-detail">
        <div><strong>Workflow ID:</strong> <code style="display:inline;padding:2px 6px;font-size:11px">${esc(e.workflow_id)}</code></div>
        ${e.execution_id ? `<div><strong>Execution:</strong> <code style="display:inline;padding:2px 6px;font-size:11px">${esc(e.execution_id)}</code></div>` : ''}
        ${e.node_name ? `<div><strong>Node:</strong> ${esc(e.node_name)}</div>` : ''}
        <div><strong>Type:</strong> ${esc(e.error_type)}</div>
        <code>${esc(e.error_message)}</code>
        <div style="display:flex;gap:8px;margin-top:10px" onclick="event.stopPropagation()">
          <button class="btn btn-sm btn-primary" onclick="window.__nav('workflows',{selectId:'${jsStr(e.workflow_id)}'})">View workflow</button>
          ${n8nExecUrl ? `<a class="btn btn-sm btn-ghost" href="${attr(n8nExecUrl)}" target="_blank" rel="noopener">Open in n8n</a>` : ''}
          ${e.execution_id ? traceBtn(e.execution_id, e.workflow_name, e.instance_id) : ''}
          ${e.execution_id ? `<button class="btn btn-sm btn-primary" onclick="window.__triageError('${jsStr(e.execution_id)}', this)" title="Run the Error Triage agent: root cause and a suggested fix">Triage with AI</button>` : ''}
          ${e.execution_id ? `<button class="btn btn-sm btn-danger" onclick="window.__deleteExecution('${jsStr(e.execution_id)}', this)">Delete this error</button>` : ''}
          <button class="btn btn-sm btn-danger" style="opacity:0.7" onclick="window.__clearWorkflowErrors('${jsStr(e.workflow_id)}', this)">Clear all for workflow</button>
        </div>
        <div class="triage-slot" style="margin-top:10px"></div>
      </div>
    </div>
  `;
}

window.__deleteExecution = async (executionId, btn) => {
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
};

window.__clearWorkflowErrors = async (workflowId, btn) => {
  if (!confirm('Delete all executions for this workflow from n8n and clear errors here?')) return;
  const orig = btn.textContent;
  btn.disabled = true;
  btn.textContent = 'Clearing…';
  try {
    const res = await del(`/api/errors?workflow_id=${encodeURIComponent(workflowId)}&purge_n8n=true`);
    const n8nOk = res.n8n?.success !== false;
    loadErrors();
    if (!n8nOk) alert('Local errors cleared but n8n purge failed: ' + (res.n8n?.error || 'unknown'));
  } catch (e) {
    alert('Error: ' + e.message);
    btn.disabled = false;
    btn.textContent = orig;
  }
};

window.__clearGroup = async (workflowId, nodeName, errorType, count, btn) => {
  if (!confirm(`Delete ${count} identical error${count === 1 ? '' : 's'} (node: ${nodeName || 'n/a'}, type: ${errorType})?\n\nOK = delete local rows only.\nCancel to also purge the executions from n8n, hit OK with Shift held.`)) return;
  const purgeN8n = window.event && window.event.shiftKey;
  const orig = btn.textContent;
  btn.disabled = true;
  btn.textContent = 'Clearing…';
  try {
    const res = await post('/api/errors/clear-group', {
      workflow_id: workflowId,
      node_name: nodeName,
      error_type: errorType,
      purge_n8n: purgeN8n,
    });
    loadErrors();
    if (purgeN8n) {
      const failed = (res.purged || []).filter(p => !p.success).length;
      if (failed) alert(`Deleted ${res.deleted} local rows. n8n purge: ${failed} failures.`);
    }
  } catch (e) {
    alert('Error: ' + e.message);
    btn.disabled = false;
    btn.textContent = orig;
  }
};

// ── AI triage ───────────────────────────────────────────────────────────────

const SEVERITY_PILL = (sev) => {
  if (sev >= 8) return 'pill-error';
  if (sev >= 3) return 'pill-warning';
  return 'pill-info';
};

const CATEGORY_LABEL = {
  transient: 'transient',
  config: 'config',
  logic: 'logic',
  external: 'external',
  credential: 'credential',
};

function renderTriageReport(report) {
  const sevPill = SEVERITY_PILL(report.severity);
  const humanFlag = report.needs_human
    ? `<span class="pill pill-error">Needs human</span>`
    : `<span class="pill pill-success">Auto-OK</span>`;

  const diagnoses = (report.diagnoses || []).map(d => `
    <div style="padding:8px 12px;margin:8px 0;border:1px solid var(--border-dim);border-radius:var(--radius)">
      <div style="font-size:12px;color:var(--text-secondary)">
        <strong>${esc(d.workflow_name || '')}</strong>
        ${d.node_name ? ` / <code style="font-size:11px">${esc(d.node_name)}</code>` : ''}
        · confidence ${(d.confidence * 100).toFixed(0)}%
      </div>
      <div style="margin-top:4px"><strong>Cause:</strong> ${esc(d.root_cause || '')}</div>
      <div><strong>Fix:</strong> ${esc(d.fix || '')}</div>
    </div>
  `).join('');

  const actions = (report.suggested_actions || []).map(a => `<li>${esc(a)}</li>`).join('');

  return `
    <div class="triage-report" style="background:var(--bg-input);border:1px solid var(--border);border-radius:var(--radius);padding:12px;margin-top:6px">
      <div style="display:flex;align-items:center;gap:10px;margin-bottom:8px;flex-wrap:wrap">
        <span class="pill ${sevPill}">Severity ${report.severity}/10</span>
        <span class="pill pill-neutral">${esc(CATEGORY_LABEL[report.category] || report.category)}</span>
        ${humanFlag}
      </div>
      <div style="font-size:13px;line-height:1.5;margin-bottom:8px">${esc(report.summary || '')}</div>
      ${report.recurring && report.recurring !== 'unknown' ? `<div style="font-size:12px;color:var(--text-secondary);margin-bottom:6px"><strong>Recurring:</strong> ${esc(report.recurring)}</div>` : ''}
      ${diagnoses ? `<div style="margin-top:8px"><strong style="font-size:12px;color:var(--text-secondary);text-transform:uppercase;font-family:var(--font-mono);letter-spacing:0.05em">Diagnoses</strong>${diagnoses}</div>` : ''}
      ${actions ? `<div style="margin-top:10px"><strong style="font-size:12px;color:var(--text-secondary);text-transform:uppercase;font-family:var(--font-mono);letter-spacing:0.05em">Suggested actions</strong><ul style="margin:6px 0 0 18px;padding:0;font-size:13px">${actions}</ul></div>` : ''}
    </div>
  `;
}

function renderTriageStale(detail) {
  const msg = (detail && detail.message) || 'This execution is no longer in n8n.';
  return `
    <div class="triage-stale" style="background:var(--bg-input);border:1px dashed var(--border);border-radius:var(--radius);padding:10px;font-size:12px;color:var(--text-secondary)">
      <strong style="color:var(--warning)">Execution purged.</strong> ${esc(msg)}
    </div>
  `;
}

function renderTriageError(message) {
  return `
    <div style="background:var(--bg-input);border:1px solid var(--error);border-radius:var(--radius);padding:10px;font-size:12px;color:var(--error)">
      Triage failed: ${esc(message || 'unknown error')}
    </div>
  `;
}

// Human labels for the agent's tool calls, shown as progress while it works.
const TRIAGE_STEP_LABEL = {
  get_execution: (a) => `Reading execution ${a.execution_id || ''}`,
  get_workflow: (a) => `Reading workflow ${a.workflow_id || ''}`,
  errors_for_workflow: (a) => `Checking whether ${a.workflow_id || 'this workflow'} fails repeatedly`,
  list_executions: () => 'Checking recent executions',
  list_recent_errors: () => 'Listing recent errors',
  fleet_health: () => 'Checking fleet health',
};

function triageStepLabel(ev) {
  const f = TRIAGE_STEP_LABEL[ev.tool];
  return f ? f(ev.args || {}) : `Calling ${ev.tool}`;
}

function renderTriageProgress(steps) {
  const items = steps.map((t, i) => {
    const last = i === steps.length - 1;
    return `<li style="${last ? 'color:var(--text-primary)' : 'color:var(--text-secondary)'}">${esc(t)}${last ? ' <span class="spinner" style="display:inline-block;width:10px;height:10px;margin-left:4px"></span>' : ''}</li>`;
  }).join('');
  return `
    <div style="background:var(--bg-input);border:1px solid var(--border);border-radius:var(--radius);padding:10px;font-size:12px">
      <div style="color:var(--text-secondary);margin-bottom:4px">Error Triage agent is investigating</div>
      <ul style="margin:0 0 0 18px;padding:0">${items || '<li>Starting</li>'}</ul>
    </div>
  `;
}

function renderTriageProse(html) {
  return `
    <div class="triage-report" style="background:var(--bg-input);border:1px solid var(--border);border-radius:var(--radius);padding:12px;margin-top:6px;font-size:13px">
      ${html}
    </div>
  `;
}

function renderTriageFooter(runId) {
  return `
    <div style="font-size:11px;color:var(--text-secondary);margin-top:4px">
      Run <code style="display:inline;padding:1px 5px;font-size:10px">${esc(runId.slice(0, 8))}</code> ·
      <a href="#" onclick="event.preventDefault();window.__nav('agents', { tab: 'fleet' })">Open in Agents</a>
    </div>
  `;
}

window.__triageError = async (executionId, btn) => {
  const slot = btn.closest('.error-item-detail')?.querySelector('.triage-slot');
  if (!slot) return;
  const orig = btn.textContent;
  btn.disabled = true;
  btn.textContent = 'Triaging…';
  slot.innerHTML = renderTriageProgress([`Starting on execution ${executionId}`]);

  const reset = () => { btn.disabled = false; btn.textContent = orig; };

  let started;
  try {
    const res = await apiFetch('/api/langgraph/triage', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ agent_id: 'error-triage', execution_id: executionId }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      // FastAPI HTTPException(detail=dict) lands as data.detail being the dict.
      const d = data && data.detail;
      if (res.status === 404 && d && typeof d === 'object' && d.code === 'execution_purged') {
        slot.innerHTML = renderTriageStale(d);
        btn.textContent = 'Purged';
        return;
      }
      const msg = res.status === 409
        ? 'Another agent run is in progress. Try again in a moment.'
        : ((d && (d.message || d)) || data.detail || `HTTP ${res.status}`);
      slot.innerHTML = renderTriageError(msg);
      reset();
      return;
    }
    started = data;
  } catch (e) {
    slot.innerHTML = renderTriageError(e.message);
    reset();
    return;
  }

  const runId = started.run_id;
  const steps = [];
  let settled = false;
  let unsub = () => {};
  let poll = null;

  const finish = async (run) => {
    if (settled) return;
    settled = true;
    unsub();
    if (poll) clearInterval(poll);
    if (run.status === 'error') {
      slot.innerHTML = renderTriageError(run.error || 'agent run failed');
      reset();
      return;
    }
    const body = run.report
      ? renderTriageReport(run.report)
      : renderTriageProse(await renderMd(run.triage_md || ''));
    slot.innerHTML = body + renderTriageFooter(runId);
    btn.textContent = 'Re-triage';
    btn.disabled = false;
  };

  // Live progress over the WebSocket; the poll below covers a missed event.
  unsub = onEvent('langgraph:run', (ev) => {
    if (!ev || ev.run_id !== runId) return;
    if (ev.phase === 'tool_call') {
      steps.push(triageStepLabel(ev));
      slot.innerHTML = renderTriageProgress(steps);
    } else if (ev.phase === 'final') {
      finish({ status: 'done', report: ev.report, triage_md: ev.triage_md });
    } else if (ev.phase === 'error') {
      finish({ status: 'error', error: ev.message });
    }
  });
  poll = setInterval(async () => {
    try {
      const run = await get(`/api/langgraph/runs/${encodeURIComponent(runId)}`);
      if (run.status === 'done' || run.status === 'error') finish(run);
    } catch { /* transient; the next tick retries */ }
  }, 5000);
};

async function clearErrors() {
  if (!confirm('Clear all errors for the active instance?')) return;
  try {
    await del('/api/errors');
    loadErrors();
  } catch { /* ignore */ }
}

function updateBadge(count) {
  const badge = document.getElementById('error-badge');
  if (!badge) return;
  if (count === undefined) {
    get('/api/errors?limit=1').then(d => {
      badge.textContent = d.count_24h || 0;
      badge.classList.toggle('hidden', !d.count_24h);
    });
  } else {
    badge.textContent = count;
    badge.classList.toggle('hidden', !count);
  }
}

function formatTime(iso) {
  if (!iso) return 'just now';
  return new Date(iso).toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit' });
}
