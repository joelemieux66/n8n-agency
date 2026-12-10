/**
 * Observe — per-execution OpenTelemetry traces from n8n.
 *
 * Top: a metrics strip (executions, error rate, run time, p50/p95 latency,
 * spend) for the active instance over a window (every instance in the
 * workspace when the active one is outside it). Each card names the source of
 * its number: n8n (Insights, /metrics) where n8n has it, traces elsewhere. Left: recent traces (one per
 * execution). Right: the selected trace as a waterfall. Live-updates on new traces.
 * Accepts a workflow filter via nav opts ({workflowId, workflowName}) so Insights
 * can deep-link into one workflow's traces. Setup instructions when the receiver
 * is off, or when it is on but the active instance has never exported a span.
 */

import { get, post, onEvent } from '../api.js';
import * as toast from '../components/toast.js';
import { buildWaterfall } from '../components/trace-waterfall.js';
import { esc, attr } from '../lib/html.js';
import { stripCards } from '../lib/observe-strip.js';

let _wsBound = false;
let _selected = null;
let _filter = { workflowId: '', workflowName: '' };
let _container = null;
let _scopeAll = false;

function wfQuery() {
  const wf = _filter.workflowId ? `&workflow_id=${encodeURIComponent(_filter.workflowId)}` : '';
  return wf + (_scopeAll ? '&instance_id=all' : '');
}

export async function render(container) {
  const o = window.__viewOpts || {};
  _filter = { workflowId: o.workflowId || '', workflowName: o.workflowName || '' };
  _container = container;

  container.innerHTML = `
    <div class="section-header" style="align-items:flex-start;gap:16px">
      <div>
        <h2 class="section-title">Observe</h2>
        <span style="font-size:12px;color:var(--text-secondary)">Per-execution OpenTelemetry traces from n8n: node-by-node timing and exactly where a run slowed down or failed.</span>
      </div>
      <div id="obs-status" style="white-space:nowrap"></div>
    </div>
    <div id="obs-body"><div class="spinner"></div></div>
  `;
  await load(container);

  if (!_wsBound) {
    onEvent('otel:trace', () => {
      if (window.__currentView === 'observe') { refreshList(); renderMetrics(); }
    });
    // Silent-failure detected (the global toast lives in app.js); refresh the
    // list + strip so the flagged run and the count update live.
    onEvent('otel:silent', () => {
      if (window.__currentView === 'observe') { refreshList(); renderMetrics(); }
    });
    // Live backfill progress: running summary per execution, full reload on done.
    onEvent('backfill_progress', (d) => {
      if (window.__currentView === 'observe') updateBackfillProgress(d || {});
    });
    onEvent('backfill_done', () => {
      if (window.__currentView === 'observe' && _container) load(_container);
    });
    _wsBound = true;
  }
}

async function load(container) {
  let status = {};
  try { status = await get('/api/otel/status'); } catch { /* receiver may be absent */ }

  // The traces list and metrics strip are scoped to the active instance, so the
  // badge counts this instance's spans, not the fleet's. A fleet-wide number
  // here reads as "data is arriving" on an instance that never exported one.
  // Active instance outside the workspace: show the workspace's instances instead.
  _scopeAll = status.active_instance_in_scope === false;
  const mine = _scopeAll ? (status.span_count ?? 0) : (status.instance_span_count ?? status.span_count ?? 0);
  const fleet = status.span_count ?? 0;
  const others = Math.max(0, fleet - mine);

  const statusEl = container.querySelector('#obs-status');
  if (statusEl) {
    statusEl.innerHTML = status.enabled
      ? `<span class="pill pill-success">Receiver on</span> <span class="pill ${mine ? 'pill-neutral' : 'pill-warning'}">${mine} spans</span>`
        + (others ? ` <span class="pill pill-neutral" title="Spans held for other instances in this workspace">+${others} other</span>` : '')
        + forwardPill(status.forward)
      : '<span class="pill pill-warning">Receiver off</span>';
  }

  const body = container.querySelector('#obs-body');
  if (!status.enabled) {
    // Receiver off is exactly the outage state Rebuild exists for; the backend
    // backfill works without the receiver, so keep the recovery action reachable.
    body.innerHTML = `
      <div style="display:flex;justify-content:flex-end;margin-bottom:8px">${backfillPanelHtml(false)}</div>
      ${setupHtml()}`;
    bindBackfill();
    return;
  }
  // Receiver on, but this instance has never exported a span. The list would
  // just say "run a workflow", which is a dead end when the runs are happening
  // and the instance simply is not wired to export.
  if (!mine) {
    body.innerHTML = setupHtml(status);
    bindBackfill();
    return;
  }
  body.innerHTML = `
    ${filterChip()}
    <div style="display:flex;justify-content:flex-end;margin-bottom:8px">${backfillPanelHtml(true)}</div>
    <div id="obs-metrics" style="margin-bottom:16px"></div>
    <div style="display:flex;gap:16px;align-items:stretch;flex-wrap:wrap">
      <div style="flex:1 1 340px;min-width:280px">
        <div id="obs-traces-list"><div class="spinner"></div></div>
      </div>
      <div style="flex:2 1 460px;min-width:320px">
        <div id="obs-detail" style="position:sticky;top:12px;max-height:calc(100vh - 90px);overflow:auto;padding:16px;border:1px solid var(--border-dim);border-radius:10px;background:var(--bg-elevated)">
          <div class="empty-state"><p>Select a trace to see its waterfall.</p></div>
        </div>
      </div>
    </div>`;
  bindBackfill();
  renderMetrics();
  await refreshList();
}

// Forwarding to an external OTLP backend (AGD_OTEL_FORWARD_URL). Hidden while it is not set.
function forwardPill(f) {
  if (!f || !f.configured) return '';
  const notSent = (f.failed || 0) + (f.dropped || 0);
  const err = f.config_error || f.last_error || '';
  const tip = [
    f.endpoint ? `Forwarding to ${f.endpoint}` : 'Forwarding to an external OTLP backend',
    `Since the last restart: ${f.forwarded || 0} sent, ${f.failed || 0} failed, ${f.dropped || 0} dropped`,
    err ? `Last error: ${err}` : '',
  ].filter(Boolean).join('. ');
  const label = !f.enabled ? 'Forwarding misconfigured' : notSent ? `Forwarding: ${notSent} not sent` : 'Forwarding on';
  return ` <span class="pill ${!f.enabled || notSent ? 'pill-warning' : 'pill-neutral'}" title="${attr(tip)}">${esc(label)}</span>`;
}

function filterChip() {
  if (!_filter.workflowId) return '';
  return `
    <div style="display:flex;align-items:center;gap:8px;margin-bottom:14px;font-size:13px">
      <span style="color:var(--text-secondary)">Traces for</span>
      <span class="pill pill-neutral">${esc(_filter.workflowName || _filter.workflowId)}</span>
      <button class="btn btn-sm btn-ghost" style="font-size:11px;padding:2px 8px" onclick="window.__nav('observe')">Clear filter</button>
    </div>`;
}

const TONE = { error: 'var(--error)', warning: 'var(--warning)' };

// One card. The tag at the top right names the source of the number (n8n or traces); its title says more.
function metricCard(c) {
  return `
    <div style="flex:1 1 120px;min-width:110px;padding:12px 14px;border:1px solid var(--border-dim);border-radius:10px;background:var(--bg-elevated)">
      <div style="display:flex;justify-content:space-between;align-items:baseline;gap:6px">
        <div style="font-size:10px;text-transform:uppercase;font-family:var(--font-mono);letter-spacing:0.07em;color:var(--text-secondary)">${esc(c.label)}</div>
        <span data-source="${attr(c.source)}" title="${attr(c.title)}" style="font-size:9px;text-transform:uppercase;font-family:var(--font-mono);letter-spacing:0.07em;color:var(--text-dim);border:1px solid var(--border-dim);border-radius:4px;padding:0 4px;white-space:nowrap;cursor:help">${esc(c.source)}</span>
      </div>
      <div style="font-size:22px;font-weight:500;margin-top:3px;color:${TONE[c.tone] || 'var(--text-primary)'}">${esc(c.value)}</div>
      ${c.sub ? `<div style="font-size:11px;color:var(--text-dim);margin-top:1px">${esc(c.sub)}</div>` : ''}
    </div>`;
}

async function renderMetrics() {
  const el = document.getElementById('obs-metrics');
  if (!el) return;
  let m = {};
  try { m = await get(`/api/otel/metrics?window_hours=24${wfQuery()}`); } catch { return; }
  el.innerHTML = `<div style="display:flex;gap:12px;flex-wrap:wrap">${stripCards(m).map(metricCard).join('')}</div>`;
}

/**
 * Setup instructions. Called two ways:
 *   setupHtml()        receiver is off: turn it on first.
 *   setupHtml(status)  receiver is on, but the active instance has never
 *                      exported a span: wire that instance's n8n.
 */
function setupHtml(status) {
  const wired = !!status;
  const name = wired ? (status.instance_name || status.instance_id || 'this instance') : '';
  const others = wired ? Math.max(0, (status.span_count || 0) - (status.instance_span_count || 0)) : 0;
  const endpoint = `${window.location.origin}/api/otel`;
  const tokenNote = wired && !status.token_set
    ? '<p style="font-size:12px;color:var(--warning)"><code>AGD_OTEL_TOKEN</code> is unset: the receiver accepts spans from anyone who can reach it. Set it unless this is a trusted LAN.</p>'
    : '';
  const header = wired
    ? `<h3>${esc(name)} is not exporting traces yet</h3>
       <p style="color:var(--text-secondary);font-size:13px">The receiver is on${others ? ` and holding ${others} span${others === 1 ? '' : 's'} from other instances` : ''}, but nothing has arrived from <strong>${esc(name)}</strong>.
       Docker bundles and Helm releases n8n Agency deploys export here automatically when <code>AGD_PUBLIC_URL</code> is set${status.public_url_set ? '' : ' (it is not set yet)'}.
       An instance connected by URL needs n8n's own OpenTelemetry export pointed here. Set these on that n8n and restart it:</p>`
    : `<h3>Turn on the trace receiver</h3>
       <p style="color:var(--text-secondary);font-size:13px">Set on n8n Agency, then restart it:</p>
       <pre style="text-align:left;background:var(--bg-void,rgba(0,0,0,.25));border:1px solid var(--border-dim);border-radius:6px;padding:12px;font-size:12px;font-family:var(--font-mono);color:var(--text-secondary);overflow:auto">AGD_OTEL_ENABLED=true
AGD_OTEL_TOKEN=&lt;random secret&gt;
AGD_PUBLIC_URL=&lt;URL your n8n containers use to reach n8n Agency&gt;</pre>
       <p style="color:var(--text-secondary);font-size:13px"><code>AGD_PUBLIC_URL</code> makes every n8n n8n Agency deploys (Docker bundle or Helm release) export here automatically. For an n8n you connected by URL, set its native exporter:</p>`;
  const target = wired ? esc(endpoint) : 'http://&lt;agd-host&gt;:&lt;port&gt;/api/otel';
  return `
    <div class="empty-state" style="max-width:720px;margin:0 auto;text-align:left">
      ${header}
      <pre style="text-align:left;background:var(--bg-void,rgba(0,0,0,.25));border:1px solid var(--border-dim);border-radius:6px;padding:12px;font-size:12px;font-family:var(--font-mono);color:var(--text-secondary);overflow:auto">N8N_OTEL_ENABLED=true
N8N_OTEL_EXPORTER_OTLP_ENDPOINT=${target}
N8N_OTEL_EXPORTER_OTLP_HEADERS=authorization=Bearer &lt;AGD_OTEL_TOKEN&gt;
OTEL_RESOURCE_ATTRIBUTES=agd.instance.name=${wired ? esc(encodeURIComponent(name)) : '&lt;AGD instance name&gt;'}</pre>
      <p style="font-size:12px;color:var(--text-dim)">The n8n host must reach that URL. Drop the headers line if <code>AGD_OTEL_TOKEN</code> is unset. <code>OTEL_RESOURCE_ATTRIBUTES</code> is optional: without it the receiver learns the instance by probing once.
      Behind an OpenTelemetry collector (the enterprise stack), point its <code>otlphttp</code> exporter at <code>/api/otel</code> with <code>Authorization: Bearer &lt;AGD_OTEL_TOKEN&gt;</code>.</p>
      ${tokenNote}
      ${wired
        ? `<p style="font-size:12px;color:var(--text-dim)">Traces, silent-failure detection, and Spend for this instance stay empty until it exports.</p>`
        : ''}
      ${wired ? `
      <div style="margin-top:18px;padding-top:14px;border-top:1px solid var(--border-dim)">
        <h3 style="margin:0 0 4px">Recover missing traces</h3>
        <p style="color:var(--text-secondary);font-size:13px;margin:0 0 10px">If workflows already ran while export was off, n8n still holds their per-node timings. Rebuild those traces from execution history.</p>
        ${backfillPanelHtml(false)}
      </div>` : ''}
    </div>`;
}

// ── Rebuild traces (backfill) ───────────────────────────────────────────────

function backfillPanelHtml(compact) {
  return `
    <div id="obs-backfill" style="${compact ? 'flex:0 1 auto;max-width:560px;text-align:right' : ''}">
      <button id="obs-bf-start" class="btn btn-sm ${compact ? 'btn-ghost' : 'btn-primary'}"
        title="Rebuild missing traces from n8n execution history">Rebuild traces</button>
      <div id="obs-bf-body" style="text-align:left"></div>
    </div>`;
}

function bindBackfill() {
  const btn = document.getElementById('obs-bf-start');
  if (btn) btn.addEventListener('click', startBackfillPreview);
}

// Preview first: counts plus the coverage warning, then an explicit confirm.
async function startBackfillPreview() {
  const body = document.getElementById('obs-bf-body');
  if (!body) return;
  body.innerHTML = '<div class="spinner"></div>';
  let p;
  try {
    p = await get('/api/otel/backfill/preview');  // active instance
  } catch (e) {
    body.innerHTML = '';
    toast.error(`Preview failed: ${e.message}`);
    return;
  }
  const cov = p.coverage || {};
  let covLine = '';
  if (cov.status === 'degraded') {
    const affected = (cov.affected_workflows || []).map(w => w.name).filter(Boolean).join(', ');
    const tip = affected
      ? `Discards successful run data: ${affected}`
      : (cov.reason || 'instance default discards successful run data');
    covLine = `
      <div style="margin-top:8px;font-size:12px">
        <span class="pill pill-warning" style="font-size:9px">Coverage gap</span>
        <span style="color:var(--text-secondary)">${esc(tip)}. Those runs left no data to rebuild from.</span>
      </div>`;
  }
  const n = p.rebuildable || 0;
  body.innerHTML = `
    <div style="margin-top:10px;padding:12px 14px;border:1px solid var(--border-dim);border-radius:8px;background:var(--bg-elevated);font-size:13px">
      <div><strong>${n}</strong> execution${n === 1 ? '' : 's'} rebuildable
        <span style="color:var(--text-secondary)">of ${p.completed || 0} completed
        (${p.already_traced || 0} already traced, ${p.outside_retention || 0} outside the ${p.retention_hours}h retention window, cap ${p.cap})</span>
      </div>
      ${covLine}
      <div style="display:flex;align-items:center;gap:10px;margin-top:10px">
        <button id="obs-bf-run" class="btn btn-sm btn-primary" ${n ? '' : 'disabled'}>Rebuild ${n} trace${n === 1 ? '' : 's'}</button>
        <span id="obs-bf-progress" style="font-size:12px;color:var(--text-secondary)"></span>
      </div>
    </div>`;
  const runBtn = document.getElementById('obs-bf-run');
  if (runBtn) runBtn.addEventListener('click', () => runBackfill(p.instance_id));
}

async function runBackfill(instanceId) {
  const btn = document.getElementById('obs-bf-run');
  if (btn) btn.disabled = true;
  updateBackfillProgress(null);
  try {
    const res = await post('/api/otel/backfill/run', { instance_id: instanceId });
    const s = res.summary || {};
    toast.success(`Rebuilt ${s.backfilled || 0} trace${s.backfilled === 1 ? '' : 's'} (${s.spans || 0} spans)`);
  } catch (e) {
    if (e.status === 409) toast.error('A backfill is already running');
    else toast.error(`Backfill failed: ${e.message}`);
    if (btn) btn.disabled = false;
  }
}

function updateBackfillProgress(d) {
  const el = document.getElementById('obs-bf-progress');
  if (!el) return;
  if (!d) { el.textContent = 'Rebuilding…'; return; }
  const done = (d.backfilled || 0) + (d.skipped_traced || 0) + (d.no_data || 0) + (d.errors || 0);
  el.textContent = `Rebuilt ${d.backfilled || 0} (${d.spans || 0} spans), ${done} processed`
    + (d.errors ? `, ${d.errors} failed` : '');
}

async function refreshList() {
  const listEl = document.getElementById('obs-traces-list');
  if (!listEl) return;
  let traces = [];
  try { traces = (await get(`/api/otel/traces?limit=50${wfQuery()}`)).traces || []; } catch { /* ignore */ }

  if (!traces.length) {
    listEl.innerHTML = `<div class="empty-state"><p>No traces yet. Run a workflow on ${_scopeAll ? 'an instance in this workspace' : 'the active instance'}.</p></div>`;
    return;
  }

  listEl.innerHTML = traces.map(t => `
    <button class="obs-trace-row" data-trace="${attr(t.trace_id)}"
      style="display:block;width:100%;text-align:left;border:1px solid ${t.trace_id === _selected ? 'var(--accent)' : 'var(--border-dim)'};border-radius:8px;background:var(--bg-elevated);padding:10px 12px;margin-bottom:8px;cursor:pointer">
      <div style="display:flex;justify-content:space-between;gap:8px;align-items:center">
        <span style="font-size:13px;color:var(--text-primary);white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(t.workflow_name || '(unknown workflow)')}</span>
        ${t.has_error
          ? '<span class="pill pill-error">error</span>'
          : t.has_silent
            ? '<span class="pill pill-warning" title="Ran green but a node failed or dropped its output">silent</span>'
            : '<span class="pill pill-success">ok</span>'}
      </div>
      <div style="display:flex;justify-content:space-between;margin-top:4px;font-size:11px;color:var(--text-secondary);font-family:var(--font-mono)">
        <span>exec ${esc(t.execution_id || '—')} · ${t.span_count} spans</span>
        <span>${t.duration_ms}ms${t.cost_usd ? ` · <span style="color:var(--accent-text)">$${Number(t.cost_usd).toFixed(t.cost_usd < 1 ? 4 : 2)}</span>` : ''}</span>
      </div>
    </button>`).join('');

  listEl.querySelectorAll('.obs-trace-row').forEach(b =>
    b.addEventListener('click', () => selectTrace(b.dataset.trace)));

  const keep = _selected && traces.some(t => t.trace_id === _selected);
  selectTrace(keep ? _selected : traces[0].trace_id);
}

async function selectTrace(traceId) {
  _selected = traceId;
  document.querySelectorAll('.obs-trace-row').forEach(r => {
    r.style.borderColor = r.dataset.trace === traceId ? 'var(--accent)' : 'var(--border-dim)';
  });
  const detail = document.getElementById('obs-detail');
  if (!detail) return;
  detail.innerHTML = '<div class="spinner"></div>';
  // Bring the detail into view when a row low in a long list is clicked (the
  // sticky panel may be scrolled out of view above the click point).
  detail.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  try {
    const d = await get(`/api/otel/traces/${encodeURIComponent(traceId)}`);
    detail.innerHTML = '';
    detail.appendChild(buildWaterfall(d.spans || []));
  } catch (e) {
    detail.innerHTML = `<div class="empty-state"><p>Failed to load trace: ${esc(e.message)}</p></div>`;
  }
}
