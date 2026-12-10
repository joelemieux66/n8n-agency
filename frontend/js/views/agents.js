/**
 * Agents view — live Claude Code agent roster.
 *
 * Layout:
 *   ┌─ Summary strip (active sessions, live runs, totals) ─────────────┐
 *   │                                                                   │
 *   ├─ Session list ──┬─ Session timeline (swim lanes) ─────────────── ┤
 *   │   sidebar       │   each row = one run                           │
 *   │                 │   click row → detail panel below               │
 *   └─────────────────┴──────────────────────────────────────────────── ┘
 *
 * Live updates via WebSocket events: `agent.started`, `agent.completed`.
 * Data comes from:
 *   GET /api/agents/sessions          — session list
 *   GET /api/agents/sessions/{id}     — runs for one session
 *   GET /api/agents/live              — currently running
 */

import { get, apiFetch, onEvent, pollWhileVisible } from '../api.js';
import * as toast from '../components/toast.js';
import { esc, attr, safeUrl } from '../lib/html.js';

let selectedSessionId = null;
let unsubStarted = null;
let unsubCompleted = null;
let refreshTimer = null;
let _escHandler = null;
let _navHandler = null;

// ── Formatting helpers ──────────────────────────────────────────────────────

function fmtDuration(ms) {
  if (ms == null) return '—';
  if (ms < 1000) return `${ms}ms`;
  if (ms < 60000) return `${(ms / 1000).toFixed(1)}s`;
  const s = Math.round(ms / 1000);
  return `${Math.floor(s / 60)}m ${s % 60}s`;
}

function fmtRelative(isoString) {
  if (!isoString) return '—';
  const t = new Date(isoString.replace(' ', 'T') + 'Z');
  const diff = Date.now() - t.getTime();
  if (diff < 60_000) return 'just now';
  if (diff < 3600_000) return `${Math.round(diff / 60000)}m ago`;
  if (diff < 86400_000) return `${Math.round(diff / 3600000)}h ago`;
  return `${Math.round(diff / 86400000)}d ago`;
}

function statusColor(status) {
  return {
    running: 'var(--info)',
    completed: 'var(--success)',
    failed: 'var(--error)',
    stale: 'var(--text-dim)',
  }[status] || 'var(--text-dim)';
}

function statusDot(status) {
  const color = statusColor(status);
  const pulse = status === 'running' ? 'animation:pulse 1.2s ease-in-out infinite;' : '';
  return `<span style="display:inline-block;width:8px;height:8px;border-radius:50%;background:${color};${pulse}"></span>`;
}

function shortId(id) {
  return id ? id.slice(0, 8) : '—';
}

function truncate(s, max = 120) {
  if (!s) return '';
  return s.length > max ? s.slice(0, max) + '…' : s;
}

// ── Render ──────────────────────────────────────────────────────────────────

export async function render(container) {
  container.innerHTML = `
    <style>
      @keyframes pulse {
        0%, 100% { opacity: 1; }
        50% { opacity: 0.3; }
      }
      @keyframes run-pulse {
        0%, 100% { background: rgba(96,165,250,0.04); }
        50% { background: rgba(96,165,250,0.16); }
      }
      .run-row.run-row--live {
        animation: run-pulse 2s ease-in-out infinite;
      }
      .run-row-chevron {
        font-size: 11px; color: var(--text-dim);
        transition: transform 0.15s; flex-shrink: 0; margin-left: auto;
      }
      .run-row.expanded .run-row-chevron { transform: rotate(90deg); }
      .agents-grid {
        display: grid;
        grid-template-columns: 280px 1fr;
        gap: 14px;
        height: calc(100vh - 180px);
        min-height: 500px;
      }
      .agents-panel {
        background: var(--bg-panel);
        border: 1px solid var(--border-dim);
        border-radius: var(--radius);
        overflow: hidden;
        display: flex;
        flex-direction: column;
      }
      .agents-panel-header {
        padding: 10px 14px;
        border-bottom: 1px solid var(--border-dim);
        font-size: 11px;
        text-transform: uppercase; font-family: var(--font-mono);
        letter-spacing: 0.5px;
        color: var(--text-dim);
        font-weight: 500;
      }
      .agents-panel-body { flex: 1; overflow-y: auto; }
      .session-item {
        padding: 10px 14px;
        border-bottom: 1px solid var(--border-dim);
        cursor: pointer;
        transition: background 0.1s;
      }
      .session-item:hover { background: var(--bg-hover); }
      .session-item.active { background: var(--accent-glow); color: var(--accent-text); }
      .run-row {
        display: grid;
        grid-template-columns: 12px 140px 1fr 80px 16px;
        gap: 10px;
        padding: 10px 14px;
        border-bottom: 1px solid var(--border-dim);
        cursor: pointer;
        align-items: center;
        font-size: 13px;
      }
      .run-row:hover { background: rgba(255,255,255,0.04); }
      .run-row.expanded { background: rgba(96,165,250,0.06); }
      .run-detail {
        grid-column: 1/-1;
        background: var(--bg-deep);
        padding: 12px;
        border-radius: 6px;
        margin-top: 6px;
        font-family: var(--font-mono);
        font-size: 12px;
        white-space: pre-wrap;
        max-height: 320px;
        overflow: auto;
      }
    </style>

    <div class="section-header">
      <div>
        <h2 class="section-title">Agents</h2>
        <span style="font-size:12px;color:var(--text-secondary)" id="agents-summary">Loading…</span>
      </div>
      <div style="display:flex;gap:8px">
        <button class="btn btn-sm btn-ghost" id="agents-install-btn" title="Show hook install instructions">Install hooks</button>
        <button class="btn btn-sm btn-ghost" id="agents-gc-btn" title="Mark stuck runs as stale">GC</button>
        <button class="btn btn-sm btn-ghost" id="agents-refresh-btn">Refresh</button>
      </div>
    </div>

    <div class="agents-grid">
      <div class="agents-panel">
        <div class="agents-panel-header">Sessions</div>
        <div class="agents-panel-body" id="sessions-list"><div class="spinner"></div></div>
      </div>
      <div class="agents-panel">
        <div class="agents-panel-header" id="runs-header">Runs</div>
        <div class="agents-panel-body" id="runs-list">
          <div style="padding:40px 20px;text-align:center;color:var(--text-dim);font-size:13px">
            Select a session to view runs, or install the Claude Code hook to start capturing.
          </div>
        </div>
      </div>
    </div>

    <div id="install-instructions" style="display:none;margin-top:14px"></div>
  `;

  document.getElementById('agents-refresh-btn').addEventListener('click', loadSessions);
  document.getElementById('agents-gc-btn').addEventListener('click', runGc);
  document.getElementById('agents-install-btn').addEventListener('click', toggleInstallPanel);

  // Subscribe to live updates.
  unsubStarted = onEvent('agent.started', onStarted);
  unsubCompleted = onEvent('agent.completed', onCompleted);

  await loadSessions();

  // Gentle polling fallback in case WS drops mid-run — refreshes session
  // list every 20s so counts stay honest even without live events.
  refreshTimer = pollWhileVisible(loadSessions, 20000);
}

export function cleanup() {
  if (unsubStarted) unsubStarted();
  if (unsubCompleted) unsubCompleted();
  if (refreshTimer) clearInterval(refreshTimer);
  unsubStarted = unsubCompleted = refreshTimer = null;
  closeStepPanel();
}

// ── Data loading ────────────────────────────────────────────────────────────

async function loadSessions() {
  try {
    const [sessionsResp, liveResp] = await Promise.all([
      get('/api/agents/sessions?limit=50'),
      get('/api/agents/live'),
    ]);
    renderSummary(sessionsResp.sessions, liveResp.runs);
    renderSessions(sessionsResp.sessions, liveResp.runs);
    if (selectedSessionId) loadSessionRuns(selectedSessionId);
  } catch (e) {
    // Guard for the case where the agents view has been navigated away from
    // since the poll fired — without it, `null.innerHTML = ...` throws and
    // pollutes the console on every nav change.
    const el = document.getElementById('sessions-list');
    if (el) {
      el.innerHTML =
        `<div style="padding:14px;color:var(--error);font-size:12px">Failed to load: ${esc(e.message)}</div>`;
    }
  }
}

function renderSummary(sessions, liveRuns) {
  const el = document.getElementById('agents-summary');
  if (!el) return;
  const totalRuns = sessions.reduce((s, x) => s + x.run_count, 0);
  const activeSessions = sessions.filter(s => s.running_count > 0).length;
  el.innerHTML = `
    <strong style="color:var(--info)">${liveRuns.length}</strong> live ·
    <strong>${activeSessions}</strong> active sessions ·
    <strong>${sessions.length}</strong> sessions tracked ·
    <strong>${totalRuns}</strong> total runs
  `;
}

function renderSessions(sessions, liveRuns) {
  const el = document.getElementById('sessions-list');
  if (!sessions.length) {
    el.innerHTML = `
      <div style="padding:24px 14px;color:var(--text-dim);font-size:12px;line-height:1.5">
        No sessions yet. Install the Claude Code hook and start a new session
        to begin capturing agent activity.
      </div>
    `;
    return;
  }

  const liveBySession = new Map();
  for (const r of liveRuns) {
    liveBySession.set(r.session_id, (liveBySession.get(r.session_id) || 0) + 1);
  }

  el.innerHTML = sessions.map(s => {
    const liveCount = liveBySession.get(s.session_id) || 0;
    const active = s.session_id === selectedSessionId ? ' active' : '';
    return `
      <div class="session-item${active}" data-session="${attr(s.session_id)}">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px">
          <code style="font-size:11px;opacity:0.7">${esc(shortId(s.session_id))}</code>
          ${liveCount ? `<span style="color:var(--info);font-size:11px">● ${liveCount} live</span>` : ''}
        </div>
        <div style="display:flex;gap:10px;margin-top:4px;font-size:11px;color:var(--text-secondary)">
          <span>${esc(s.run_count)} run${s.run_count === 1 ? '' : 's'}</span>
          ${s.failed_count ? `<span style="color:var(--error)">${esc(s.failed_count)} failed</span>` : ''}
        </div>
        <div style="font-size:10px;opacity:0.5;margin-top:2px">${fmtRelative(s.last_activity_at)}</div>
      </div>
    `;
  }).join('');

  el.querySelectorAll('.session-item').forEach(item => {
    item.addEventListener('click', () => {
      selectedSessionId = item.dataset.session;
      el.querySelectorAll('.session-item').forEach(n =>
        n.classList.toggle('active', n.dataset.session === selectedSessionId));
      loadSessionRuns(selectedSessionId);
    });
  });
}

async function loadSessionRuns(sessionId) {
  const header = document.getElementById('runs-header');
  header.textContent = `Runs · ${shortId(sessionId)}`;
  const list = document.getElementById('runs-list');
  list.innerHTML = '<div class="spinner"></div>';

  try {
    const data = await get(`/api/agents/sessions/${encodeURIComponent(sessionId)}`);
    renderRuns(data.runs);
  } catch (e) {
    list.innerHTML =
      `<div style="padding:14px;color:var(--error);font-size:12px">Failed: ${esc(e.message)}</div>`;
  }
}

function renderRuns(runs) {
  const list = document.getElementById('runs-list');
  if (!runs.length) {
    list.innerHTML = '<div style="padding:20px;text-align:center;color:var(--text-dim);font-size:12px">No runs in this session yet.</div>';
    return;
  }

  list.innerHTML = runs.map(r => {
    const statusBadge = `
      <span style="display:inline-flex;align-items:center;gap:6px;font-size:11px;color:${statusColor(r.status)}">
        ${statusDot(r.status)}
        ${esc(r.status)}
      </span>
    `;
    const agentType = r.subagent_type || 'agent';
    const desc = r.description || '(no description)';
    const durationHtml = r.duration_ms != null
      ? `<span style="font-size:11px;color:var(--text-dim);text-align:right">${fmtDuration(r.duration_ms)}</span>`
      : `<span style="font-size:11px;color:var(--info);text-align:right">running…</span>`;

    return `
      <div class="run-row${r.status === 'running' ? ' run-row--live' : ''}" data-run-id="${attr(r.id)}">
        <span>${statusDot(r.status)}</span>
        <span style="font-size:11px;opacity:0.8"><code>${esc(agentType)}</code></span>
        <span>${esc(desc)}</span>
        ${durationHtml}
        <span class="run-row-chevron">▸</span>
      </div>
      <div class="run-detail" id="run-detail-${attr(r.id)}" style="display:none"></div>
    `;
  }).join('');

  list.querySelectorAll('.run-row').forEach(row => {
    row.addEventListener('click', () => toggleRunDetail(row.dataset.runId, runs).catch(() => {}));
  });
}

async function toggleRunDetail(runId, runs) {
  const detail = document.getElementById(`run-detail-${runId}`);
  const row = [...document.querySelectorAll('.run-row')].find(el => el.dataset.runId === runId);
  if (!detail || !row) return;

  if (detail.style.display !== 'none') {
    detail.style.display = 'none';
    row.classList.remove('expanded');
    return;
  }

  // Close all others first.
  document.querySelectorAll('.run-detail').forEach(d => (d.style.display = 'none'));
  document.querySelectorAll('.run-row').forEach(r => r.classList.remove('expanded'));

  const run = runs.find(x => x.id === runId);
  if (!run) return;

  detail.innerHTML = '<div style="opacity:0.5;font-size:11px;padding:4px 0">Loading steps…</div>';
  detail.style.display = 'block';
  row.classList.add('expanded');

  // Load child steps (tool calls recorded by pydantic_runner).
  let stepsHtml = '';
  try {
    const stepsData = await get(`/api/agents/runs/${encodeURIComponent(runId)}/steps`);
    if (stepsData.steps && stepsData.steps.length) {
      const stepRows = stepsData.steps.map((s, idx) => {
        const isFailed = s.status === 'failed';
        const failedClass = isFailed ? ' step-row-failed' : '';
        const failedAttr = isFailed ? ` data-step-idx="${idx}"` : '';
        const titleAttr = isFailed
          ? ` title="${attr(s.error || s.description)} — click for details"`
          : ` title="${attr(s.description)}"`;
        return `
          <div class="step-row-inline${failedClass}"${failedAttr} style="display:grid;grid-template-columns:8px 1fr 60px;gap:8px;align-items:center;padding:5px 8px;background:rgba(255,255,255,0.03);border-radius:4px;font-size:11px"${titleAttr}>
            <span>${statusDot(s.status)}</span>
            <span style="font-family:var(--font-mono);overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(s.description)}</span>
            <span style="text-align:right;color:var(--text-dim)">${fmtDuration(s.duration_ms)}</span>
          </div>
          ${s.error ? `<div style="padding:2px 16px;color:var(--error);font-size:10px">${esc(s.error)}</div>` : ''}
        `;
      }).join('');

      stepsHtml = `
        <div style="color:var(--text-dim);font-size:10px;text-transform:uppercase;font-family:var(--font-mono);letter-spacing:0.5px;margin-top:12px">Steps (${stepsData.steps.length})</div>
        <div id="step-rows-${attr(runId)}" style="display:flex;flex-direction:column;gap:4px;margin-top:6px">
          ${stepRows}
        </div>
      `;

      // Attach click handlers for failed steps after the HTML is inserted.
      // We do this via a post-render callback stored in a closure.
      detail._pendingSteps = stepsData.steps;
    }
  } catch { /* steps endpoint optional — gracefully omit */ }

  const tokenHtml = run.token_usage
    ? `<div style="opacity:0.7;margin-top:8px">tokens: ${esc(run.token_usage)}</div>`
    : '';

  const pendingSteps = detail._pendingSteps;
  delete detail._pendingSteps;

  detail.innerHTML = `
    <div style="color:var(--text-dim);font-size:10px;text-transform:uppercase;font-family:var(--font-mono);letter-spacing:0.5px">Prompt</div>
    <div>${esc(run.prompt || '(empty)')}</div>
    ${run.result ? `
      <div style="color:var(--text-dim);font-size:10px;text-transform:uppercase;font-family:var(--font-mono);letter-spacing:0.5px;margin-top:12px">Result</div>
      <div>${esc(run.result)}</div>
    ` : ''}
    ${run.error ? `
      <div style="color:var(--error);font-size:10px;text-transform:uppercase;font-family:var(--font-mono);letter-spacing:0.5px;margin-top:12px">Error</div>
      <div style="color:var(--error)">${esc(run.error)}</div>
    ` : ''}
    ${stepsHtml}
    ${tokenHtml}
    <div style="opacity:0.5;font-size:10px;margin-top:10px">
      ${esc(run.id)} · started ${esc(run.started_at)}${run.ended_at ? ` · ended ${esc(run.ended_at)}` : ''}
    </div>
  `;

  // Wire click handlers for failed step rows — must happen after innerHTML is set.
  if (pendingSteps) {
    detail.querySelectorAll('.step-row-failed[data-step-idx]').forEach(el => {
      const idx = parseInt(el.dataset.stepIdx, 10);
      const step = pendingSteps[idx];
      if (step) {
        el.addEventListener('click', () => openStepPanel(step));
      }
    });
  }
}

// ── Step drilldown slide-over ────────────────────────────────────────────────

function closeStepPanel() {
  const existing = document.getElementById('agd-step-panel');
  if (existing) {
    existing.classList.remove('is-open');
    existing.addEventListener('transitionend', () => existing.remove(), { once: true });
  }
  document.getElementById('agd-drawer-scrim')?.remove();
  if (_escHandler) {
    document.removeEventListener('keydown', _escHandler);
    _escHandler = null;
  }
  if (_navHandler) {
    document.removeEventListener('agd:view-changed', _navHandler);
    _navHandler = null;
  }
}

function openStepPanel(step) {
  // Remove any existing panel and scrim first (handles rapid re-clicks).
  const existing = document.getElementById('agd-step-panel');
  if (existing) existing.remove();
  document.getElementById('agd-drawer-scrim')?.remove();
  if (_escHandler) {
    document.removeEventListener('keydown', _escHandler);
    _escHandler = null;
  }
  if (_navHandler) {
    document.removeEventListener('agd:view-changed', _navHandler);
    _navHandler = null;
  }

  const scrim = document.createElement('div');
  scrim.id = 'agd-drawer-scrim';
  scrim.className = 'drawer-scrim';
  document.body.appendChild(scrim);
  scrim.addEventListener('click', closeStepPanel);

  const panel = document.createElement('div');
  panel.id = 'agd-step-panel';
  panel.className = 'agd-step-panel';
  panel.setAttribute('role', 'dialog');
  panel.setAttribute('aria-modal', 'false');
  panel.setAttribute('aria-label', `Step details: ${step.description || step.subagent_type || 'step'}`);

  // Build meta line: duration + timestamps.
  const metaParts = [];
  if (step.duration_ms != null) metaParts.push(`Duration: ${fmtDuration(step.duration_ms)}`);
  if (step.started_at) metaParts.push(`Started: ${step.started_at}`);
  if (step.ended_at) metaParts.push(`Ended: ${step.ended_at}`);
  const metaHtml = metaParts.length
    ? `<div class="agd-step-panel-meta">${esc(metaParts.join('  |  '))}</div>`
    : '';

  // Error section.
  const errorHtml = step.error
    ? `<div>
         <div class="agd-step-panel-section-label">Error</div>
         <div class="agd-step-panel-error">${esc(step.error)}</div>
       </div>`
    : '';

  // Traceback section — field absent in current schema; show absent notice.
  const traceHtml = step.traceback
    ? `<div>
         <div class="agd-step-panel-section-label">Traceback</div>
         <pre class="agd-step-panel-pre">${esc(step.traceback)}</pre>
       </div>`
    : `<div>
         <div class="agd-step-panel-section-label">Traceback</div>
         <div style="font-size:11px;color:var(--text-dim);font-style:italic">Not captured — backend does not yet store traceback on step records.</div>
       </div>`;

  // Stdout section.
  const stdoutText = step.stdout
    ? step.stdout.split('\n').slice(-50).join('\n')
    : null;
  const stdoutHtml = stdoutText
    ? `<details style="margin:0">
         <summary style="font-size:11px;color:var(--text-secondary);cursor:pointer;list-style:none;padding:4px 0">
           <span class="agd-step-panel-section-label" style="display:inline">Stdout (last 50 lines)</span>
         </summary>
         <pre class="agd-step-panel-pre" style="margin-top:6px">${esc(stdoutText)}</pre>
       </details>`
    : `<details style="margin:0">
         <summary style="font-size:11px;color:var(--text-dim);cursor:pointer;list-style:none;padding:4px 0">
           <span style="font-size:10px;text-transform:uppercase;font-family:var(--font-mono);letter-spacing:0.6px;color:var(--text-dim);font-weight:500">Stdout</span>
           <span style="font-size:11px;color:var(--text-dim);font-style:italic;margin-left:6px">(empty)</span>
         </summary>
       </details>`;

  // Stderr section.
  const stderrText = step.stderr
    ? step.stderr.split('\n').slice(-50).join('\n')
    : null;
  const stderrHtml = stderrText
    ? `<details style="margin:0">
         <summary style="font-size:11px;color:var(--text-secondary);cursor:pointer;list-style:none;padding:4px 0">
           <span class="agd-step-panel-section-label" style="display:inline">Stderr (last 50 lines)</span>
         </summary>
         <pre class="agd-step-panel-pre" style="margin-top:6px">${esc(stderrText)}</pre>
       </details>`
    : `<details style="margin:0">
         <summary style="font-size:11px;color:var(--text-dim);cursor:pointer;list-style:none;padding:4px 0">
           <span style="font-size:10px;text-transform:uppercase;font-family:var(--font-mono);letter-spacing:0.6px;color:var(--text-dim);font-weight:500">Stderr</span>
           <span style="font-size:11px;color:var(--text-dim);font-style:italic;margin-left:6px">(empty)</span>
         </summary>
       </details>`;

  // Action buttons.
  const actionBtns = [];

  // "View in n8n" — only when n8n_execution_id is present.
  if (step.n8n_execution_id && window.__n8nUrl) {
    const execUrl = `${window.__n8nUrl}/executions/${encodeURIComponent(step.n8n_execution_id)}`;
    actionBtns.push(
      `<a href="${attr(safeUrl(execUrl))}" target="_blank" rel="noopener"
          class="btn btn-sm btn-ghost" style="text-decoration:none">View in n8n &#8599;</a>`
    );
  } else if (step.n8n_execution_id) {
    // Has ID but n8n URL not available yet.
    actionBtns.push(
      `<span class="btn btn-sm btn-ghost" style="opacity:0.5;cursor:default"
              title="n8n URL not configured">View in n8n &#8599;</span>`
    );
  }

  // "View container logs" — navigate to containers view.
  if (step.container_id) {
    actionBtns.push(
      `<button class="btn btn-sm btn-ghost" id="agd-panel-go-containers">View container logs &#8599;</button>`
    );
  }

  const actionsHtml = actionBtns.length
    ? `<div class="agd-step-panel-actions">${actionBtns.join('')}</div>`
    : '';

  const stepTitle = step.description || step.subagent_type || 'Step';

  panel.innerHTML = `
    <div class="agd-step-panel-header">
      <span class="agd-step-panel-title" title="${attr(stepTitle)}">${esc(stepTitle)}</span>
      <button class="agd-step-panel-close" id="agd-panel-close" aria-label="Close">&#x2715;</button>
    </div>
    <div class="agd-step-panel-body">
      ${metaHtml}
      ${errorHtml}
      ${traceHtml}
      ${stdoutHtml}
      ${stderrHtml}
      ${actionsHtml}
    </div>
  `;

  document.body.appendChild(panel);

  // Trigger slide-in on next frame so the CSS transition fires.
  requestAnimationFrame(() => {
    requestAnimationFrame(() => panel.classList.add('is-open'));
  });

  // Close button.
  document.getElementById('agd-panel-close').addEventListener('click', closeStepPanel);

  // "View container logs" navigation.
  const goCt = document.getElementById('agd-panel-go-containers');
  if (goCt) {
    goCt.addEventListener('click', () => {
      closeStepPanel();
      if (window.__nav) window.__nav('containers');
    });
  }

  // ESC key and nav-change handlers — cleaned up on close.
  _escHandler = (e) => {
    if (e.key === 'Escape') closeStepPanel();
  };
  document.addEventListener('keydown', _escHandler);

  _navHandler = () => closeStepPanel();
  document.addEventListener('agd:view-changed', _navHandler);
}

// ── Live event handlers ─────────────────────────────────────────────────────

function onStarted(payload) {
  // Steps (parent_run_id set) are tool calls inside an agent — don't toast.
  if (!payload.parent_run_id) {
    toast.info(`Agent started: ${payload.description || payload.subagent_type || 'unknown'}`);
  }
  // If the step belongs to the currently displayed session, refresh its runs.
  if (payload.session_id && payload.session_id === selectedSessionId) {
    loadSessionRuns(selectedSessionId);
  } else {
    loadSessions();
  }
}

function onCompleted(payload) {
  if (payload.status === 'failed' && !payload.parent_run_id) {
    toast.error(`Agent failed: ${payload.error || 'unknown'}`);
  }
  if (selectedSessionId) {
    loadSessionRuns(selectedSessionId);
  }
  loadSessions();
}

// ── Actions ─────────────────────────────────────────────────────────────────

async function runGc() {
  try {
    const res = await apiFetch('/api/agents/gc', { method: 'POST' }).then(r => r.json());
    toast.success(`Marked ${res.stale_marked} run(s) as stale`);
    loadSessions();
  } catch (e) {
    toast.error(`GC failed: ${e.message}`);
  }
}

function toggleInstallPanel() {
  const el = document.getElementById('install-instructions');
  if (!el) return;
  if (el.style.display !== 'none') {
    el.style.display = 'none';
    return;
  }
  const url = `${window.location.protocol}//${window.location.host}`;
  el.innerHTML = `
    <div style="background:var(--bg-panel);border:1px solid var(--border-dim);border-radius:var(--radius);padding:14px;font-size:13px">
      <strong>Install Claude Code hooks</strong>
      <div style="margin:8px 0;color:var(--text-secondary)">
        From the repo root, run:
      </div>
      <pre style="background:var(--bg-deep);padding:10px;border-radius:4px;font-size:12px;overflow:auto"><code>AGENIUSDESK_URL=${url} ./install/install-hooks.sh</code></pre>
      <div style="margin-top:8px;color:var(--text-dim);font-size:11px;line-height:1.5">
        Installs a hook script to ~/.claude/hooks/ageniusdesk-agent.py and adds
        PreToolUse + PostToolUse entries to ~/.claude/settings.json.
        Start a new Claude Code session after installing — hooks don't apply
        to sessions already in progress.
      </div>
    </div>
  `;
  el.style.display = 'block';
}
