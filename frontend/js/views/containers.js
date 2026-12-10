/**
 * Containers view — Docker container management.
 *
 * Shows all containers grouped optionally by compose project.
 * Supports start / stop / restart actions and a live log panel
 * that streams via Server-Sent Events.
 */

import { get, post, apiFetch, eventStream, pollWhileVisible } from '../api.js';
import * as toast from '../components/toast.js';
import { openModal } from '../components/modal.js';
import { secretField } from '../components/secretfield.js';
import { esc, attr, safeUrl } from '../lib/html.js';

let _allContainers = [];
let _projects = [];
let _filter = 'all';     // 'all' | 'running' | '<project-name>'
let _groupByProject = true;

let _logContainerId = null;
let _logSource = null;    // active EventSource
let _logFollow = false;
let _refreshTimer = null;

// Deploy panel state
let _deployTemplates = [];
let _selectedTemplate = null;
let _clusters = [];  // registered Kubernetes targets (Settings > Targets)
let _dockerHosts = [];  // registered Docker hosts incl. the implicit local one
let _dockerHost = 'local';  // the host this view is looking at

// Every container call carries the selected Docker host.
function hq(url) {
  return url + (url.includes('?') ? '&' : '?') + 'host=' + encodeURIComponent(_dockerHost);
}

async function _loadDockerHosts() {
  try { _dockerHosts = (await get('/api/containers/hosts')).hosts || []; } catch { _dockerHosts = [{ id: 'local', name: 'This host', kind: 'local' }]; }
  if (!_dockerHosts.some(h => h.id === _dockerHost)) _dockerHost = 'local';
  const sel = document.getElementById('ct-host-select');
  if (!sel) return;
  sel.innerHTML = _dockerHosts.map(h => `<option value="${attr(h.id)}" ${h.id === _dockerHost ? 'selected' : ''}>${esc(h.name)}${h.kind && h.kind !== 'local' ? ` (${esc(h.kind)})` : ''}</option>`).join('');
  sel.style.display = _dockerHosts.length > 1 ? '' : 'none';
}
let _deploySource = null;  // active deploy SSE

// Public host for synthesizing "Open container" URLs. Resolved from the
// backend on view render (AGD_PUBLIC_HOST env → request Host header →
// "localhost"). Right value for remote dashboards (LXC, NAS, VPS).
let _publicHost = 'localhost';

async function _refreshPublicHost() {
  try {
    const res = await get(hq('/api/containers/public-host'));
    if (res && typeof res.public_host === 'string' && res.public_host) {
      _publicHost = res.public_host;
    }
  } catch {
    // Leave fallback in place.
  }
}

// ── Render ──────────────────────────────────────────────────────────────────

export async function render(container) {
  container.innerHTML = `
    <style>
      .ct-table { width: 100%; border-collapse: collapse; font-size: 13px; }
      .ct-table th {
        text-align: left; font-size: 10px; text-transform: uppercase; font-family: var(--font-mono);
        letter-spacing: 0.5px; color: var(--text-dim);
        padding: 6px 12px; border-bottom: 1px solid var(--border-dim);
        font-weight: 500;
      }
      .ct-row { border-bottom: 1px solid var(--border-dim); transition: background 0.1s; }
      .ct-row:hover { background: rgba(255,255,255,0.03); }
      .ct-row td { padding: 9px 12px; vertical-align: middle; }
      .ct-badge {
        display: inline-block; padding: 1px 7px; border-radius: 10px;
        font-size: 10px; font-weight: 500; letter-spacing: 0.3px;
      }
      .ct-project-header {
        padding: 8px 12px; font-size: 10px; font-weight: 500;
        text-transform: uppercase; font-family: var(--font-mono); letter-spacing: 0.6px;
        color: var(--text-dim); background: rgba(255,255,255,0.02);
        border-bottom: 1px solid var(--border-dim);
      }
      .ct-action-btn {
        padding: 4px 7px; font-size: 11px; border-radius: 4px;
        border: 1px solid var(--border-dim); background: transparent;
        color: var(--text-secondary); cursor: pointer; transition: all 0.1s;
        margin-right: 3px; display: inline-flex; align-items: center;
        justify-content: center; width: 28px; height: 26px;
      }
      .ct-action-btn:hover { background: rgba(255,255,255,0.07); color: var(--text-primary); }
      .ct-action-btn:disabled { opacity: 0.4; cursor: not-allowed; }
      .ct-action-btn.danger:hover { color: var(--error); border-color: var(--error); }
      .ct-action-btn.primary:hover { color: var(--success); border-color: color-mix(in srgb, var(--success) 27%, transparent); }
      .ct-more-btn { width: 28px; height: 26px; font-size: 14px; letter-spacing: -0.5px; }
      #ct-log-panel {
        border: 1px solid var(--border-dim);
        border-radius: var(--radius);
        background: var(--bg-void);
        display: flex; flex-direction: column;
        height: 340px; margin-top: 14px;
        overflow: hidden;
      }
      #ct-log-header {
        display: flex; align-items: center; gap: 10px;
        padding: 8px 12px;
        border-bottom: 1px solid var(--border-dim);
        flex-shrink: 0;
      }
      #ct-log-body {
        flex: 1; overflow-y: auto; padding: 10px 14px;
        font-family: var(--font-mono); font-size: 11px;
        line-height: 1.6; color: var(--text-secondary); margin: 0;
        white-space: pre-wrap; word-break: break-all;
      }
      .filter-btn {
        padding: 3px 10px; font-size: 11px; border-radius: 4px;
        border: 1px solid var(--border-dim); background: transparent;
        color: var(--text-secondary); cursor: pointer;
      }
      .filter-btn.active {
        background: var(--bg-hover); border-color: var(--border-bright);
        color: var(--text-primary);
      }
      /* Template tile grid */
      .ct-tmpl-cat {
        font-size: 9px; font-weight: 500; text-transform: uppercase; font-family: var(--font-mono);
        letter-spacing: 0.7px; color: var(--text-dim);
        padding: 14px 0 6px; margin-bottom: 2px;
      }
      .ct-tmpl-cat:first-child { padding-top: 0; }
      .ct-tmpl-grid-row {
        display: grid;
        grid-template-columns: repeat(auto-fill, minmax(180px, 1fr));
        gap: 10px; margin-bottom: 4px;
      }
      .ct-tmpl-tile {
        position: relative;
        background: var(--bg-input);
        border: 1px solid var(--border-dim);
        border-radius: var(--radius);
        cursor: pointer;
        display: flex; flex-direction: column; align-items: center;
        padding: 16px 12px 12px;
        text-align: center;
        transition: border-color 0.15s, background 0.15s;
        min-height: 140px;
      }
      .ct-tmpl-tile:hover { border-color: var(--border-bright); background: var(--bg-hover); }
      .ct-tmpl-tile-icon { font-size: 26px; line-height: 1; margin-bottom: 8px; }
      .ct-tmpl-tile-name {
        font-size: 12px; font-weight: 500; color: var(--text-primary);
        margin-bottom: 4px; word-break: break-word;
      }
      .ct-tmpl-tile-footer { margin-top: auto; width: 100%; }
      .ct-tmpl-tile-desc {
        font-size: 10px; color: var(--text-dim);
        overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
      }
      .ct-tmpl-tile-tags { display: flex; gap: 4px; flex-wrap: wrap; justify-content: center; margin-top: 4px; }
      .ct-tmpl-badge {
        font-size: 9px; font-weight: 500; text-transform: uppercase; font-family: var(--font-mono);
        letter-spacing: 0.4px; color: var(--accent-text);
        background: var(--accent-glow); border: 1px solid color-mix(in srgb, var(--accent) 20%, transparent);
        border-radius: 3px; padding: 1px 4px;
      }
      .ct-tmpl-tile-running {
        position: absolute; top: 6px; right: 6px;
        display: flex; align-items: center; gap: 4px;
        font-size: 9px; font-weight: 500; text-transform: uppercase; font-family: var(--font-mono);
        letter-spacing: 0.3px; color: var(--success);
        background: var(--success-glow); border: 1px solid color-mix(in srgb, var(--success) 27%, transparent);
        border-radius: 3px; padding: 2px 5px;
      }
      .ct-tmpl-docs {
        font-size: 10px; color: var(--info); text-decoration: none;
        padding: 1px 5px; border: 1px solid color-mix(in srgb, var(--info) 27%, transparent); border-radius: 3px;
        display: inline-block; margin-top: 4px;
      }
      .ct-tmpl-docs:hover { background: var(--info-glow); }
    </style>

    <div class="section-header">
      <div>
        <h2 class="section-title">Containers</h2>
        <span id="ct-summary" style="font-size:12px;color:var(--text-secondary)">Loading…</span>
      </div>
      <div style="display:flex;gap:8px;align-items:center">
        <select id="ct-host-select" title="Docker host" style="display:none;padding:4px 6px;font-size:11px;background:var(--bg-input);border:1px solid var(--border-control);border-radius:var(--radius);color:var(--text-primary)"></select>
        <label style="font-size:11px;color:var(--text-dim);display:flex;align-items:center;gap:5px;cursor:pointer">
          <input type="checkbox" id="ct-group-toggle" checked> Group by project
        </label>
        <button class="btn btn-sm btn-ghost" id="ct-deploy-btn" title="Deploy a new container from a template">+ Deploy</button>
        <button class="btn btn-sm btn-ghost" id="ct-refresh-btn">Refresh</button>
      </div>
    </div>

    <!-- Deploy panel -->
    <div id="ct-deploy-panel" style="display:none;margin-bottom:14px;background:var(--bg-panel);border:1px solid var(--accent-dim);border-radius:var(--radius);overflow:hidden">
      <div style="display:flex;align-items:center;padding:10px 14px;border-bottom:1px solid var(--border-dim)">
        <span style="font-weight:500;font-size:13px">Deploy new instance</span>
        <button id="ct-deploy-close" class="btn btn-sm btn-ghost" style="margin-left:auto" aria-label="Close">✕</button>
      </div>
      <!-- Step 1: template picker -->
      <div id="ct-deploy-step1" style="padding:14px">
        <div style="font-size:11px;color:var(--text-dim);margin-bottom:10px;text-transform:uppercase;font-family:var(--font-mono);letter-spacing:0.5px">Choose a template</div>
        <div id="ct-template-grid"></div>
      </div>
      <!-- Step 2: config form -->
      <div id="ct-deploy-step2" style="display:none;padding:14px">
        <button id="ct-deploy-back" style="background:none;border:none;color:var(--text-dim);cursor:pointer;font-size:12px;padding:0;margin-bottom:12px">← Back</button>
        <div id="ct-deploy-form-title" style="font-size:13px;font-weight:500;margin-bottom:12px"></div>
        <div id="ct-deploy-fields" style="display:grid;grid-template-columns:1fr 1fr;gap:10px"></div>
        <div style="margin-top:14px;display:flex;align-items:center;gap:10px">
          <button class="btn btn-sm btn-primary" id="ct-deploy-submit">Deploy</button>
          <span id="ct-deploy-err" style="font-size:11px;color:var(--error)"></span>
        </div>
      </div>
      <!-- Step 3: progress -->
      <div id="ct-deploy-step3" style="display:none;padding:14px">
        <div id="ct-deploy-steps-list" style="display:flex;flex-direction:column;gap:6px;font-size:12px"></div>
        <div id="ct-deploy-result" style="display:none;margin-top:14px;padding:12px;background:var(--success-glow);border:1px solid color-mix(in srgb, var(--success) 27%, transparent);border-radius:6px">
          <div style="font-weight:500;color:var(--success);margin-bottom:8px">Deployed successfully!</div>
          <div id="ct-deploy-result-body" style="font-size:12px;color:var(--text-secondary)"></div>
          <div style="display:flex;gap:8px;margin-top:10px">
            <a id="ct-deploy-open-link" href="#" target="_blank" class="btn btn-sm btn-ghost">Open instance</a>
            <button id="ct-deploy-register-btn" class="btn btn-sm btn-ghost">Add to n8n Agency</button>
            <button id="ct-deploy-another-btn" class="btn btn-sm btn-ghost">Deploy another</button>
          </div>
        </div>
        <div id="ct-deploy-error-box" style="display:none;margin-top:14px;padding:12px;background:var(--error-glow);border:1px solid var(--error);border-radius:6px;color:var(--error);font-size:12px"></div>
      </div>
    </div>

    <div style="display:flex;gap:6px;margin-bottom:12px;flex-wrap:wrap" id="ct-filter-bar">
      <button class="filter-btn active" data-filter="all">All</button>
      <button class="filter-btn" data-filter="running">Running</button>
    </div>

    <div style="background:var(--bg-panel);border:1px solid var(--border-dim);border-radius:var(--radius);overflow:hidden">
      <table class="ct-table">
        <thead>
          <tr>
            <th style="width:10px"></th>
            <th>Name</th>
            <th>Image</th>
            <th>Ports</th>
            <th>Status</th>
            <th>Actions</th>
          </tr>
        </thead>
        <tbody id="ct-tbody">
          <tr><td colspan="6" style="padding:40px;text-align:center;color:var(--text-dim)">Loading…</td></tr>
        </tbody>
      </table>
    </div>

    <div id="ct-log-panel" style="display:none">
      <div id="ct-log-header">
        <span style="font-size:11px;font-weight:500;font-family:var(--font-mono)" id="ct-log-title">Logs</span>
        <label style="font-size:11px;color:var(--text-dim);display:flex;align-items:center;gap:4px;cursor:pointer;margin-left:8px">
          <input type="checkbox" id="ct-log-follow"> Follow
        </label>
        <button class="btn btn-sm btn-ghost" id="ct-log-clear-btn" style="margin-left:auto">Clear</button>
        <button class="btn btn-sm btn-ghost" id="ct-log-close-btn" aria-label="Close logs">✕</button>
      </div>
      <pre id="ct-log-body"></pre>
    </div>
  `;

  document.getElementById('ct-deploy-btn').addEventListener('click', openDeployPanel);
  document.getElementById('ct-deploy-close').addEventListener('click', closeDeployPanel);
  document.getElementById('ct-deploy-back').addEventListener('click', () => showDeployStep(1));
  document.getElementById('ct-deploy-submit').addEventListener('click', submitDeploy);
  document.getElementById('ct-refresh-btn').addEventListener('click', () => loadContainers(true));
  document.getElementById('ct-host-select').addEventListener('change', async (e) => {
    _dockerHost = e.target.value || 'local';
    await _refreshPublicHost();
    loadContainers();
  });
  _loadDockerHosts();
  document.getElementById('ct-group-toggle').addEventListener('change', (e) => {
    _groupByProject = e.target.checked;
    renderContainerTable();
  });
  document.getElementById('ct-log-follow').addEventListener('change', (e) => {
    if (e.target.checked && _logContainerId) {
      openLogs(_logContainerId, _logFollow = true);
    }
  });
  document.getElementById('ct-log-clear-btn').addEventListener('click', () => {
    document.getElementById('ct-log-body').textContent = '';
  });
  document.getElementById('ct-log-close-btn').addEventListener('click', closeLogs);

  document.getElementById('ct-filter-bar').addEventListener('click', (e) => {
    const btn = e.target.closest('.filter-btn[data-filter]');
    if (!btn) return;
    _filter = btn.dataset.filter;
    document.querySelectorAll('.filter-btn').forEach(b =>
      b.classList.toggle('active', b.dataset.filter === _filter));
    renderContainerTable();
  });

  await _refreshPublicHost();
  await loadContainers();
  _refreshTimer = pollWhileVisible(loadContainers, 15000);

  // Deep-link handler: dashboard welcome card can route here with opts.
  const opts = window.__viewOpts;
  if (opts && opts.quickdeploy === 'n8n') {
    window.__viewOpts = null;
    quickDeployN8n();
  } else if (opts && opts.openDeploy) {
    window.__viewOpts = null;
    openDeployPanel();
  }
}

// ── One-click n8n quick deploy ──────────────────────────────────────────────
//
// Called via deep-link from the dashboard welcome card. Auto-generates the
// admin password, fills every form field with sensible defaults, submits the
// deploy, and surfaces the generated credentials in the result banner so the
// user can copy them once before they're rotated out of view.

function _genPassword(length = 16) {
  // n8n requires 8+ chars, owner-setup also enforces 1 uppercase + 1 number.
  // This password protects a (potentially internet-facing) admin login —
  // crypto.getRandomValues is the right entropy source, not Math.random.
  const lower = 'abcdefghijkmnopqrstuvwxyz';
  const upper = 'ABCDEFGHJKLMNPQRSTUVWXYZ';
  const digits = '23456789';
  const all = lower + upper + digits;
  const buf = new Uint32Array(length);
  crypto.getRandomValues(buf);
  const pick = (s, i) => s[buf[i] % s.length];
  // Guarantee one upper and one digit, then fill from the union alphabet.
  const chars = [pick(upper, 0), pick(digits, 1)];
  for (let i = 2; i < length; i++) chars.push(pick(all, i));
  // Fisher-Yates shuffle so the guaranteed upper/digit aren't always at 0/1.
  const shuffleBuf = new Uint32Array(length);
  crypto.getRandomValues(shuffleBuf);
  for (let i = length - 1; i > 0; i--) {
    const j = shuffleBuf[i] % (i + 1);
    [chars[i], chars[j]] = [chars[j], chars[i]];
  }
  return chars.join('');
}

async function quickDeployN8n() {
  await openDeployPanel();
  const n8n = _deployTemplates.find(t => t.id === 'n8n');
  if (!n8n) {
    toast.error('n8n template not available');
    return;
  }
  _selectedTemplate = n8n;
  renderConfigForm();

  const generatedPassword = _genPassword(16);

  // Pre-fill every field with its default; replace the empty password with a
  // generated one. instance_name + port stay at template defaults.
  for (const f of n8n.fields) {
    const el = document.getElementById(`ct-field-${f.id}`);
    if (!el) continue;
    if (f.id === 'password') {
      el.value = generatedPassword;
      el.type = 'text';  // surface it so the user can see + copy before deploy
    } else if (f.default !== undefined && f.default !== null && f.default !== '') {
      el.value = f.default;
    }
  }

  // Surface a banner inside the deploy form noting this was auto-prefilled
  // and the password is the one thing they should save somewhere safe.
  const fieldsEl = document.getElementById('ct-deploy-fields');
  if (fieldsEl && !document.getElementById('ct-quickdeploy-banner')) {
    const banner = document.createElement('div');
    banner.id = 'ct-quickdeploy-banner';
    banner.style.cssText = 'margin-bottom:10px;padding:8px 10px;border-radius:var(--radius);background:rgba(52,211,153,0.08);border:1px solid rgba(52,211,153,0.3);font-size:11px;color:var(--text-secondary);line-height:1.5';
    banner.innerHTML = `
      <strong style="color:var(--success)">Quick deploy</strong> — defaults set, password generated.
      Copy the password before clicking Deploy. You can change it now if you'd rather pick your own.
    `;
    fieldsEl.parentNode.insertBefore(banner, fieldsEl);
  }
}

export function cleanup() {
  closeLogs();
  closeDeployPanel();
  if (_refreshTimer) clearInterval(_refreshTimer);
  _refreshTimer = null;
}

// ── Data loading ────────────────────────────────────────────────────────────

async function loadContainers(showToast = false) {
  try {
    const [statusResp, listResp, projResp] = await Promise.all([
      get(hq('/api/containers/status')),
      get(hq('/api/containers?all=true')),
      get(hq('/api/containers/projects')),
    ]);

    if (!statusResp.reachable) {
      renderUnavailable();
      return;
    }

    _writeScope = statusResp.write_scope === 'all' ? 'all' : 'managed';
    _allContainers = listResp.containers || [];
    _projects = projResp.projects || [];

    renderSummary(statusResp);
    renderFilterBar();
    renderContainerTable();

    if (showToast) toast.success('Refreshed');
  } catch (e) {
    // Without a Docker daemon every container call answers 503.
    if (e.status === 503) { renderUnavailable(); return; }
    const summary = document.getElementById('ct-summary');
    if (summary) summary.textContent = 'Could not load containers';
    document.getElementById('ct-tbody').innerHTML =
      `<tr><td colspan="6" style="padding:24px;color:var(--error);font-size:12px">Failed to load: ${esc(e.message)}</td></tr>`;
  }
}

// Empty state for a dashboard with no Docker daemon to talk to.
function renderUnavailable() {
  document.getElementById('ct-summary').textContent = 'Docker not connected';
  const why = _dockerHost === 'local'
    ? 'The dashboard service has no Docker socket. Container management is opt-in: start the stack with the Docker socket overlay, which mounts <code style="font-family:var(--font-mono)">/var/run/docker.sock</code>, to manage containers here. See docs/quickstart.md.'
    : 'The selected Docker host did not answer.';
  document.getElementById('ct-tbody').innerHTML = `
    <tr><td colspan="6">
      <div class="empty-state">
        <h3>Docker is not connected to this dashboard</h3>
        <p>${why}</p>
      </div>
    </td></tr>
  `;
}

function renderSummary(info) {
  const el = document.getElementById('ct-summary');
  if (!el) return;
  el.innerHTML = `
    <strong style="color:var(--success)">${info.running ?? 0}</strong> running ·
    <strong>${info.stopped ?? 0}</strong> stopped ·
    <strong>${info.images ?? 0}</strong> images
    ${info.docker_version ? `· Docker ${esc(info.docker_version)}` : ''}
  `;
}

function renderFilterBar() {
  const bar = document.getElementById('ct-filter-bar');
  if (!bar) return;

  // Remove old project filters, keep All + Running.
  bar.querySelectorAll('.filter-btn[data-project]').forEach(b => b.remove());

  for (const p of _projects) {
    const btn = document.createElement('button');
    btn.className = 'filter-btn' + (_filter === p.name ? ' active' : '');
    btn.dataset.filter = p.name;
    btn.dataset.project = '1';
    btn.textContent = `${p.name} (${p.running}/${p.total})`;
    bar.appendChild(btn);
  }
}

// ── Table rendering ─────────────────────────────────────────────────────────

function getFiltered() {
  if (_filter === 'all') return _allContainers;
  if (_filter === 'running') return _allContainers.filter(c => c.state === 'running');
  return _allContainers.filter(c => c.compose_project === _filter);
}

function renderContainerTable() {
  const tbody = document.getElementById('ct-tbody');
  if (!tbody) return;

  const filtered = getFiltered();
  if (!filtered.length) {
    tbody.innerHTML = `<tr><td colspan="6" style="padding:32px;text-align:center;color:var(--text-dim);font-size:12px">No containers match this filter.</td></tr>`;
    return;
  }

  if (_groupByProject) {
    renderGrouped(tbody, filtered);
  } else {
    tbody.innerHTML = filtered.map(rowHtml).join('');
    attachRowHandlers(tbody, filtered);
  }
}

function renderGrouped(tbody, containers) {
  const groups = new Map();
  for (const c of containers) {
    const key = c.compose_project || '__standalone__';
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(c);
  }

  let html = '';
  for (const [project, items] of groups) {
    const label = project === '__standalone__' ? 'Standalone' : project;
    const running = items.filter(c => c.state === 'running').length;
    html += `<tr><td colspan="6" class="ct-project-header">
      ${esc(label)}
      <span style="font-weight:400;margin-left:6px;opacity:0.6">${running}/${items.length} running</span>
    </td></tr>`;
    html += items.map(rowHtml).join('');
  }
  tbody.innerHTML = html;
  attachRowHandlers(tbody, containers);
}

function stateColor(state) {
  return {
    running: 'var(--success)',
    paused: 'var(--warning)',
    restarting: 'var(--info)',
    exited: 'var(--text-dim)',
    dead: 'var(--error)',
    created: 'var(--accent-text)',
  }[state] || 'var(--text-dim)';
}

function getPublicUrl(c) {
  for (const p of c.ports) {
    const m = p.match(/^(\d+)→/);
    if (m) return `http://${_publicHost}:${m[1]}`;
  }
  return '';
}

// HTTP-shaped port detection for the Open button.
// Returns the host-side URL for the first port whose container-side mapping
// looks like a web UI, or '' if none found.
const _HTTP_PORTS = new Set([80, 443, 3000, 4000, 4200, 5000, 5173, 6006, 7860, 8000, 8080, 8090, 8888, 9000, 9001, 11434]);

function getHttpUrl(c) {
  for (const p of c.ports) {
    // Format: "hostPort→containerPort" or "hostPort->containerPort/proto"
    const m = p.match(/^(\d+)[→>](\d+)/);
    if (!m) continue;
    const containerPort = parseInt(m[2], 10);
    if (_HTTP_PORTS.has(containerPort)) {
      return `http://${_publicHost}:${m[1]}`;
    }
  }
  // Fall back to the first published port if none matched the HTTP set.
  for (const p of c.ports) {
    const m = p.match(/^(\d+)→/);
    if (m) return `http://${_publicHost}:${m[1]}`;
  }
  return '';
}

/**
 * Returns the preferred pre-fill URL for registering a container as an
 * n8n instance. Prefers compose service name (reachable from within the
 * same Docker network) over localhost port mapping.
 */
function getRegisterUrl(c) {
  // If the container is in a compose project and has a service name,
  // use http://<service>:<internal_port> so it resolves inside Docker.
  if (c.compose_service) {
    // Try to extract the container-side port from the first port mapping.
    for (const p of c.ports) {
      // Format is "hostPort->containerPort/proto" or "hostPort→containerPort"
      const m = p.match(/^\d+[→>](\d+)/);
      if (m) return `http://${c.compose_service}:${m[1]}`;
    }
    // Fall back to default n8n port if we can't parse the mapping.
    return `http://${c.compose_service}:5678`;
  }
  // Non-compose container: fall back to localhost:hostPort.
  return getPublicUrl(c);
}

function isN8nContainer(c) {
  // Match containers we deployed from the n8n template OR any container
  // whose image name contains "n8n" (e.g. n8nio/n8n, ghcr.io/n8n-io/n8n).
  if ((c.labels || {})['ageniusdesk.template'] === 'n8n') return true;
  if ((c.labels || {})['agd.type'] === 'n8n') return true;
  const img = (c.image || '').toLowerCase();
  return img.includes('n8n');
}

// Keep backward-compat alias used elsewhere in this file.
/** A container this app deployed carries an ageniusdesk.* label. */
function isAppDeployed(c) {
  return Object.keys(c.labels || {}).some(k => k.startsWith('ageniusdesk.'));
}

// Server setting AGD_CONTAINERS_SCOPE, read from /api/containers/status: 'managed' or 'all'.
let _writeScope = 'managed';

/** Whether start, stop, recreate and destroy are allowed on this container. */
function canWrite(c) {
  return _writeScope !== 'managed' || isAppDeployed(c);
}

const NOT_DEPLOYED_HERE = 'Not deployed by this app: start, stop, recreate and destroy are off unless AGD_CONTAINERS_SCOPE=all is set';

function isN8nManaged(c) {
  return isN8nContainer(c);
}

function rowHtml(c) {
  const color = stateColor(c.state);
  const isRunning = c.state === 'running';
  const lock = canWrite(c) ? '' : `disabled title="${NOT_DEPLOYED_HERE}"`;
  const ports = c.ports.slice(0, 3).join(' · ') + (c.ports.length > 3 ? ' …' : '');
  const svc = c.compose_service
    ? `<span class="ct-badge" style="background:rgba(96,165,250,0.12);color:var(--info)">${esc(c.compose_service)}</span> `
    : '';
  const openUrl = getPublicUrl(c);
  const httpUrl = getHttpUrl(c);
  const hasHttp = !!httpUrl;

  // External-link SVG (Open button)
  const iconExternalLink = `<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/></svg>`;
  // Document-text SVG (Logs button)
  const iconDocText = `<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="16" y1="13" x2="8" y2="13"/><line x1="16" y1="17" x2="8" y2="17"/><polyline points="10 9 9 9 8 9"/></svg>`;

  return `
    <tr class="ct-row" data-id="${attr(c.id_full)}">
      <td><span style="display:inline-block;width:8px;height:8px;border-radius:50%;background:${color}"></span></td>
      <td>
        ${svc}<code style="font-size:12px">${esc(c.name)}</code>
        <div style="font-size:10px;color:var(--text-dim);margin-top:2px">${esc(c.id)}</div>
      </td>
      <td style="font-size:11px;color:var(--text-secondary);max-width:200px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${attr(c.image)}">
        ${esc(c.image)}
      </td>
      <td style="font-size:11px;color:var(--text-dim);white-space:nowrap">${esc(ports)}</td>
      <td style="font-size:11px;white-space:nowrap;color:${color}">${esc(c.status)}</td>
      <td style="white-space:nowrap;position:relative">
        ${isRunning
          ? `<button class="ct-action-btn danger" data-action="stop" data-id="${attr(c.id_full)}" data-name="${attr(c.name)}" ${lock || `title="Stop ${attr(c.name)}"`}>
               <svg width="12" height="12" viewBox="0 0 24 24" fill="currentColor"><rect x="4" y="4" width="16" height="16" rx="2"/></svg>
             </button>
             <button class="ct-action-btn" data-action="restart" data-id="${attr(c.id_full)}" data-name="${attr(c.name)}" ${lock || `title="Restart ${attr(c.name)}"`}>
               <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><polyline points="1 4 1 10 7 10"/><path d="M3.51 15a9 9 0 1 0 .49-4.48"/></svg>
             </button>`
          : `<button class="ct-action-btn primary" data-action="start" data-id="${attr(c.id_full)}" data-name="${attr(c.name)}" ${lock || `title="Start ${attr(c.name)}"`}>
               <svg width="12" height="12" viewBox="0 0 24 24" fill="currentColor"><polygon points="5 3 19 12 5 21"/></svg>
             </button>`
        }
        <button class="ct-action-btn"
                data-action="open" data-id="${attr(c.id_full)}" data-name="${attr(c.name)}"
                data-url="${attr(httpUrl)}"
                title="${hasHttp ? `Open ${attr(c.name)} in browser` : 'No web UI exposed'}"
                ${hasHttp ? '' : 'disabled'}>${iconExternalLink}</button>
        <button class="ct-action-btn" data-action="logs" data-id="${attr(c.id_full)}" data-name="${attr(c.name)}"
                title="View logs for ${attr(c.name)}">${iconDocText}</button>
        <button class="ct-action-btn ct-more-btn" data-action="more" data-id="${attr(c.id_full)}" data-name="${attr(c.name)}"
                data-n8n="${isN8nManaged(c) ? '1' : ''}" data-url="${attr(openUrl)}" title="More actions">⋯</button>
        <div class="ct-dropdown" id="dd-${attr(c.id)}" style="display:none;position:absolute;right:0;top:100%;z-index:100;background:var(--bg-panel);border:1px solid var(--border-dim);border-radius:var(--radius);min-width:180px;box-shadow:var(--shadow-float)">
          <button class="ct-dd-item" data-action="inspect" data-id="${attr(c.id_full)}" data-name="${attr(c.name)}">Inspect</button>
          <button class="ct-dd-item" data-action="update" data-id="${attr(c.id_full)}" data-name="${attr(c.name)}" ${lock}>↑ Recreate (pull latest)</button>
          ${isN8nManaged(c) ? `<button class="ct-dd-item" data-action="register" data-id="${attr(c.id_full)}" data-name="${attr(c.name)}" data-url="${attr(getRegisterUrl(c))}">+ Register as instance</button>` : ''}
          <button class="ct-dd-item ct-dd-item--disabled" title="Coming soon — G1 snapshot support">Snapshot <span style="font-size:9px;opacity:0.5;margin-left:4px">soon</span></button>
          ${(c.labels || {})['ageniusdesk.bundle'] ? `<button class="ct-dd-item" data-action="recreate-bundle" data-id="${attr(c.id_full)}" data-bundle="${attr((c.labels || {})['ageniusdesk.bundle'])}">⟳ Recreate bundle (pull latest)</button>` : ''}
          ${(c.labels || {})['ageniusdesk.bundle.member'] === 'sandbox-api' ? `<button class="ct-dd-item" data-action="sandbox-probe" data-id="${attr(c.id_full)}" data-name="${attr(c.name)}" data-bundle="${attr((c.labels || {})['ageniusdesk.bundle'])}">Probe sandbox</button>` : ''}
          ${(c.labels || {})['ageniusdesk.bundle.member'] === 'searxng' ? `<button class="ct-dd-item" data-action="searxng-probe" data-id="${attr(c.id_full)}" data-name="${attr(c.name)}" data-bundle="${attr((c.labels || {})['ageniusdesk.bundle'])}">Probe web search</button>` : ''}
          <button class="ct-dd-item ct-dd-item--danger" data-action="destroy" data-id="${attr(c.id_full)}" ${lock} data-name="${attr(c.name)}" data-managed="${(c.labels || {})['ageniusdesk.managed'] === 'true' ? '1' : ''}" data-bundle="${attr((c.labels || {})['ageniusdesk.bundle'] || '')}">Destroy…</button>
        </div>
      </td>
    </tr>
    <tr class="ct-register-row" id="reg-${attr(c.id)}" style="display:none">
      <td colspan="6" style="padding:0">
        <div style="padding:12px 14px;background:rgba(96,165,250,0.06);border-bottom:1px solid var(--border-dim)">
          <div style="font-size:11px;font-weight:500;margin-bottom:8px">Register <code>${esc(c.name)}</code> as an n8n instance</div>
          <div style="display:grid;grid-template-columns:1fr 1fr 1fr auto;gap:8px;align-items:end">
            <div>
              <label style="font-size:10px;color:var(--text-dim);display:block;margin-bottom:3px">Instance name</label>
              <input id="ri-name-${attr(c.id)}" type="text" value="${attr(c.name.replace(/^agd-/, ''))}"
                style="width:100%;padding:5px 8px;font-size:12px;background:var(--bg-input);border:1px solid var(--border-control);border-radius:var(--radius);color:var(--text-primary);box-sizing:border-box">
            </div>
            <div>
              <label style="font-size:10px;color:var(--text-dim);display:block;margin-bottom:3px">URL</label>
              <input id="ri-url-${attr(c.id)}" type="text" value="${attr(openUrl)}"
                style="width:100%;padding:5px 8px;font-size:12px;background:var(--bg-input);border:1px solid var(--border-control);border-radius:var(--radius);color:var(--text-primary);box-sizing:border-box">
            </div>
            <div>
              <label style="font-size:10px;color:var(--text-dim);display:block;margin-bottom:3px">API key</label>
              <input id="ri-key-${attr(c.id)}" type="password" placeholder="n8n API key"
                style="width:100%;padding:5px 8px;font-size:12px;background:var(--bg-input);border:1px solid var(--border-control);border-radius:var(--radius);color:var(--text-primary);box-sizing:border-box">
            </div>
            <div style="display:flex;gap:6px">
              <button class="btn btn-sm btn-primary ct-reg-submit" data-cid="${attr(c.id)}">Add</button>
              <button class="btn btn-sm btn-ghost ct-reg-cancel" data-cid="${attr(c.id)}" aria-label="Cancel">✕</button>
            </div>
          </div>
          <div id="ri-err-${attr(c.id)}" style="font-size:11px;color:var(--error);margin-top:6px"></div>
        </div>
      </td>
    </tr>
  `;
}

function attachRowHandlers(tbody, containers) {
  // Close any open dropdown when clicking elsewhere.
  const closeDropdowns = () => {
    tbody.querySelectorAll('.ct-dropdown').forEach(d => (d.style.display = 'none'));
  };
  document.addEventListener('click', closeDropdowns, { once: true });

  tbody.querySelectorAll('.ct-more-btn').forEach(btn => {
    btn.addEventListener('click', (e) => {
      e.stopPropagation();
      const dd = document.getElementById(`dd-${btn.dataset.id.slice(0, 12)}`);
      if (!dd) return;
      const isOpen = dd.style.display !== 'none';
      closeDropdowns();
      if (!isOpen) {
        dd.style.display = 'block';
        document.addEventListener('click', closeDropdowns, { once: true });
      }
    });
  });

  tbody.querySelectorAll('[data-action]').forEach(btn => {
    btn.addEventListener('click', async (e) => {
      e.stopPropagation();
      const action = btn.dataset.action;
      const id = btn.dataset.id;
      const name = btn.dataset.name || id;
      const shortId = id.slice(0, 12);

      if (action === 'more') return; // handled above

      if (action === 'open') {
        const url = btn.dataset.url;
        if (url) window.open(url, '_blank', 'noopener,noreferrer');
        return;
      }

      if (action === 'logs') {
        openLogs(id, false, name);
        return;
      }

      if (action === 'inspect') {
        closeDropdowns();
        openInspect(id, name);
        return;
      }

      if (action === 'register') {
        closeDropdowns();
        // Pre-fill the shared Add Instance dialog and show it.
        // btn.dataset.url is the host-port URL; if no port binding use service name.
        const preUrl = btn.dataset.url || '';
        if (typeof window.__addInstance === 'function') {
          window.__addInstance();
          // Set URL and name after __addInstance clears the fields.
          const urlInput = document.getElementById('setup-url');
          const nameInput = document.getElementById('setup-name');
          if (urlInput && preUrl) urlInput.value = preUrl;
          if (nameInput && !nameInput.value) nameInput.value = name;
          // Trigger the localhost hint check if the helper is available.
          urlInput?.dispatchEvent(new Event('input', { bubbles: true }));
        }
        return;
      }

      if (action === 'update') {
        closeDropdowns();
        const confirmed = await openModal({
          title: 'Recreate container',
          body: 'This will stop the container, pull the latest image, and restart it. There will be brief downtime.',
          confirmLabel: 'Recreate',
          cancelLabel: 'Cancel',
          danger: true,
          triggerEl: btn,
        });
        if (confirmed) await startRecreate(id, name);
        return;
      }

      if (action === 'destroy') {
        closeDropdowns();
        await destroyContainer(id, name, btn.dataset.managed === '1', btn, btn.dataset.bundle || '');
        return;
      }

      if (action === 'sandbox-probe') {
        closeDropdowns();
        btn.disabled = true;
        try {
          const r = await post(hq(`/api/containers/bundle/${encodeURIComponent(btn.dataset.bundle)}/sandbox-probe`), {});
          if (r.ok) toast.success(`Sandbox ok: ${probeSummary(r)}`);
          else toast.error(`Sandbox probe failed: ${r.error || 'see server log'}`);
        } catch (err) {
          toast.error(`Sandbox probe failed: ${err.message}`);
        } finally {
          btn.disabled = false;
        }
        return;
      }

      if (action === 'searxng-probe') {
        closeDropdowns();
        btn.disabled = true;
        try {
          const r = await post(hq(`/api/containers/bundle/${encodeURIComponent(btn.dataset.bundle)}/searxng-probe`), {});
          if (r.ok) toast.success(`Web search ok: ${probeSummary(r)}`);
          else toast.error(`Web search probe failed: ${r.error || 'see server log'}`);
        } catch (err) {
          toast.error(`Web search probe failed: ${err.message}`);
        } finally {
          btn.disabled = false;
        }
        return;
      }

      if (action === 'recreate-bundle') {
        closeDropdowns();
        const bundleId = btn.dataset.bundle;
        const confirmed = await openModal({
          title: 'Recreate bundle',
          body: `Pull the latest image for every member of <code>${bundleId}</code> and recreate them in dependency order. Data volumes are preserved.`,
          confirmLabel: 'Recreate bundle',
          cancelLabel: 'Cancel',
          danger: false,
          triggerEl: btn,
        });
        if (confirmed) await startBundleRecreate(bundleId);
        return;
      }

      // start / stop / restart / pause / unpause
      btn.disabled = true;
      try {
        await post(hq(`/api/containers/${encodeURIComponent(id)}/${action}`), {});
        toast.success(`${action.charAt(0).toUpperCase() + action.slice(1)} sent to ${name}`);
        setTimeout(() => loadContainers(), 800);
      } catch (err) {
        toast.error(`${action} failed: ${err.message}`);
        btn.disabled = false;
      }
    });
  });

  // Register-instance form handlers
  tbody.querySelectorAll('.ct-reg-submit').forEach(btn => {
    btn.addEventListener('click', () => submitRegisterInstance(btn.dataset.cid));
  });
  tbody.querySelectorAll('.ct-reg-cancel').forEach(btn => {
    btn.addEventListener('click', () => {
      const row = document.getElementById(`reg-${btn.dataset.cid}`);
      if (row) row.style.display = 'none';
    });
  });
}

// ── Inspect ───────────────────────────────────────────────────────────────────

async function openInspect(id, name) {
  // Show a loading modal while we fetch inspect data.
  let inspectJson = 'Loading…';
  try {
    const resp = await apiFetch(hq(`/api/containers/${encodeURIComponent(id)}/inspect`));
    if (!resp.ok) throw new Error(resp.statusText);
    const data = await resp.json();
    inspectJson = JSON.stringify(data, null, 2);
  } catch (err) {
    inspectJson = `Failed to load inspect data: ${err.message}`;
  }

  const bodyEl = document.createElement('div');
  bodyEl.style.cssText = 'max-height:60vh;overflow:auto';
  const pre = document.createElement('pre');
  pre.style.cssText = `font-family:var(--font-mono);font-size:11px;line-height:1.5;
    color:var(--text-secondary);background:var(--bg-void);padding:12px;border-radius:4px;
    white-space:pre;overflow-x:auto;margin:0`;
  pre.textContent = inspectJson;
  bodyEl.appendChild(pre);

  await openModal({
    title: `Inspect: ${name}`,
    body: bodyEl,
    confirmLabel: 'Close',
    cancelLabel: null,
  });
}

// ── Destroy ───────────────────────────────────────────────────────────────────

async function destroyContainer(id, name, isManaged, triggerEl, bundleId = '') {
  // Build the body element with optional volume-delete checkbox.
  const bodyEl = document.createElement('div');

  const descEl = document.createElement('p');
  descEl.style.cssText = 'margin:0 0 12px;color:var(--text-secondary);font-size:14px;line-height:1.5';
  if (bundleId) {
    descEl.innerHTML = `Container <code>${esc(name)}</code> is a member of bundle <code>${esc(bundleId)}</code>. You can destroy this container alone, or the whole bundle.`;
  } else {
    descEl.textContent = `Permanently remove container "${name}"? This cannot be undone.`;
  }
  bodyEl.appendChild(descEl);

  // Bundle escalation checkbox (cascade destroy).
  let bundleCheckbox = null;
  if (bundleId) {
    const blabel = document.createElement('label');
    blabel.style.cssText = 'display:flex;align-items:center;gap:8px;font-size:13px;color:var(--text-secondary);cursor:pointer;user-select:none;margin-bottom:8px';
    bundleCheckbox = document.createElement('input');
    bundleCheckbox.type = 'checkbox';
    bundleCheckbox.id = '_destroy_bundle_chk';
    bundleCheckbox.style.cssText = 'margin:0;flex-shrink:0';
    bundleCheckbox.checked = true;  // Default: destroy whole bundle.
    const blabelText = document.createElement('span');
    blabelText.innerHTML = `Destroy <strong>entire bundle</strong> (recommended)`;
    blabel.appendChild(bundleCheckbox);
    blabel.appendChild(blabelText);
    bodyEl.appendChild(blabel);
  }

  let volumeCheckbox = null;
  if (isManaged || bundleId) {
    const label = document.createElement('label');
    label.style.cssText = 'display:flex;align-items:center;gap:8px;font-size:13px;color:var(--text-secondary);cursor:pointer;user-select:none';
    volumeCheckbox = document.createElement('input');
    volumeCheckbox.type = 'checkbox';
    volumeCheckbox.id = '_destroy_volumes_chk';
    volumeCheckbox.style.cssText = 'margin:0;flex-shrink:0';
    const labelText = document.createElement('span');
    labelText.textContent = 'Also delete associated volumes (all data will be lost)';
    label.appendChild(volumeCheckbox);
    label.appendChild(labelText);
    bodyEl.appendChild(label);
  }

  const confirmed = await openModal({
    title: bundleId ? 'Destroy bundle member' : 'Destroy container',
    body: bodyEl,
    confirmLabel: 'Destroy',
    cancelLabel: 'Cancel',
    danger: true,
    triggerEl,
  });

  if (!confirmed) return;

  const removeVolumes = volumeCheckbox?.checked ?? false;
  const cascadeBundle = bundleCheckbox?.checked ?? false;

  try {
    const qs = removeVolumes ? '?remove_volumes=true' : '';
    const url = cascadeBundle
      ? hq(`/api/containers/bundle/${encodeURIComponent(bundleId)}${qs}`)
      : hq(`/api/containers/${encodeURIComponent(id)}${qs}`);
    const r = await apiFetch(url, { method: 'DELETE' });
    if (!r.ok) {
      const d = await r.json().catch(() => ({}));
      throw new Error(d.detail || r.statusText);
    }
    const data = await r.json().catch(() => ({}));
    const evicted = data.instances_removed || [];
    const volSuffix = removeVolumes ? ' (volumes removed)' : '';
    if (cascadeBundle) {
      const count = (data.removed || []).length;
      toast.success(`Bundle ${bundleId} destroyed (${count} container${count === 1 ? '' : 's'})${volSuffix}`);
    } else {
      toast.success(`${name} destroyed${volSuffix}`);
    }
    if (evicted.length) {
      toast.warning(`Instance${evicted.length > 1 ? 's' : ''} removed: ${evicted.join(', ')}`);
    }
    setTimeout(() => loadContainers(), 500);
  } catch (err) {
    toast.error(`Destroy failed: ${err.message}`);
  }
}

async function startBundleRecreate(bundleId) {
  // Open the deploy panel at step 3 (progress) and wire up the bundle SSE stream.
  const panel = document.getElementById('ct-deploy-panel');
  panel.style.display = 'block';
  panel.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  showDeployStep(3);

  const stepsList = document.getElementById('ct-deploy-steps-list');
  stepsList.innerHTML = '';
  document.getElementById('ct-deploy-result').style.display = 'none';
  document.getElementById('ct-deploy-error-box').style.display = 'none';

  let deployId;
  try {
    const res = await post(hq(`/api/containers/bundle/${encodeURIComponent(bundleId)}/recreate`), {});
    deployId = res.deploy_id;
  } catch (err) {
    document.getElementById('ct-deploy-error-box').textContent = `Recreate failed: ${err.message}`;
    document.getElementById('ct-deploy-error-box').style.display = 'block';
    return;
  }

  // Reuse the same SSE consumer as deploy by simulating its event loop.
  _deploySource = eventStream(`/api/containers/deploy/${deployId}/progress`);
  _deploySource.onmessage = (e) => {
    let item;
    try { item = JSON.parse(e.data); } catch { return; }
    if (item === null) { _deploySource.close(); _deploySource = null; return; }
    if (item.event === 'step') {
      const row = document.createElement('div');
      row.style.cssText = 'display:flex;align-items:flex-start;gap:8px;padding:4px 0';
      row.innerHTML = `<span style="color:var(--success);flex-shrink:0">✓</span><span>${esc(item.message)}</span>`;
      stepsList.appendChild(row);
      return;
    }
    if (item.event === 'hook_result') { renderHookResult(stepsList, item); return; }
    if (item.event === 'bundle_step') {
      const row = document.createElement('div');
      row.style.cssText = 'display:flex;align-items:center;gap:8px;padding:8px 0 4px;margin-top:6px;border-top:1px solid var(--border-dim);font-size:11px;font-weight:500;color:var(--info)';
      row.innerHTML = `<span style="background:rgba(96,165,250,0.15);color:var(--info);padding:2px 7px;border-radius:8px;font-size:10px">${item.current}/${item.total}</span><span>Container <code>${esc(item.container_name)}</code></span>`;
      stepsList.appendChild(row);
      return;
    }
    if (item.event === 'done') {
      const resultBox = document.getElementById('ct-deploy-result');
      document.getElementById('ct-deploy-result-body').innerHTML =
        `Bundle <code>${esc(bundleId)}</code> recreated.`;
      document.getElementById('ct-deploy-open-link').style.display = 'none';
      document.getElementById('ct-deploy-register-btn').style.display = 'none';
      document.getElementById('ct-deploy-another-btn').onclick = closeDeployPanel;
      document.getElementById('ct-deploy-another-btn').textContent = 'Done';
      resultBox.style.display = 'block';
      setTimeout(() => loadContainers(), 1500);
      return;
    }
    if (item.event === 'error') {
      document.getElementById('ct-deploy-error-box').textContent = item.message;
      document.getElementById('ct-deploy-error-box').style.display = 'block';
      _deploySource.close();
      _deploySource = null;
    }
  };
}

// ── Update (recreate) ─────────────────────────────────────────────────────────

async function startRecreate(id, name) {
  // Open the deploy panel at step 3 (progress) and wire up the SSE stream.
  const panel = document.getElementById('ct-deploy-panel');
  panel.style.display = 'block';
  panel.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  showDeployStep(3);

  const stepsList = document.getElementById('ct-deploy-steps-list');
  stepsList.innerHTML = '';
  document.getElementById('ct-deploy-result').style.display = 'none';
  document.getElementById('ct-deploy-error-box').style.display = 'none';

  let deployId;
  try {
    const res = await post(hq(`/api/containers/${encodeURIComponent(id)}/recreate`), {});
    deployId = res.deploy_id;
  } catch (err) {
    document.getElementById('ct-deploy-error-box').textContent = `Update failed: ${err.message}`;
    document.getElementById('ct-deploy-error-box').style.display = 'block';
    return;
  }

  _deploySource = eventStream(`/api/containers/deploy/${deployId}/progress`);

  _deploySource.onmessage = (e) => {
    let item;
    try { item = JSON.parse(e.data); } catch { return; }
    if (item === null) { _deploySource.close(); _deploySource = null; return; }

    if (item.event === 'step') {
      const row = document.createElement('div');
      row.style.cssText = 'display:flex;align-items:flex-start;gap:8px;padding:4px 0';
      row.innerHTML = `<span style="color:var(--success);flex-shrink:0">✓</span><span>${esc(item.message)}</span>`;
      stepsList.appendChild(row);
      return;
    }
    if (item.event === 'done') {
      const resultBox = document.getElementById('ct-deploy-result');
      document.getElementById('ct-deploy-result-body').innerHTML =
        `<strong>${esc(name)}</strong> updated and restarted.`;
      document.getElementById('ct-deploy-open-link').style.display = 'none';
      document.getElementById('ct-deploy-register-btn').style.display = 'none';
      document.getElementById('ct-deploy-another-btn').onclick = closeDeployPanel;
      document.getElementById('ct-deploy-another-btn').textContent = 'Done';
      resultBox.style.display = 'block';
      setTimeout(() => loadContainers(), 1500);
      return;
    }
    if (item.event === 'error') {
      document.getElementById('ct-deploy-error-box').textContent = item.message;
      document.getElementById('ct-deploy-error-box').style.display = 'block';
      _deploySource.close(); _deploySource = null;
    }
  };

  _deploySource.onerror = () => {
    document.getElementById('ct-deploy-error-box').textContent = 'Lost connection to update stream.';
    document.getElementById('ct-deploy-error-box').style.display = 'block';
    _deploySource = null;
  };
}

// ── Register as n8n instance ──────────────────────────────────────────────────

async function submitRegisterInstance(shortId) {
  const nameEl = document.getElementById(`ri-name-${shortId}`);
  const urlEl  = document.getElementById(`ri-url-${shortId}`);
  const keyEl  = document.getElementById(`ri-key-${shortId}`);
  const errEl  = document.getElementById(`ri-err-${shortId}`);

  const name = nameEl?.value.trim();
  const url  = urlEl?.value.trim();
  const key  = keyEl?.value.trim();

  if (!name || !url || !key) {
    if (errEl) errEl.textContent = 'Name, URL and API key are all required.';
    return;
  }
  if (errEl) errEl.textContent = 'Connecting…';

  try {
    const res = await post('/instances', { name, url, api_key: key, color: '', login_url: url });
    if (res.success) {
      toast.success(`Instance "${name}" added to n8n Agency`);
      const row = document.getElementById(`reg-${shortId}`);
      if (row) row.style.display = 'none';
    } else {
      if (errEl) errEl.textContent = res.detail || 'Failed to register instance.';
    }
  } catch (err) {
    if (errEl) errEl.textContent = err.message;
  }
}

// ── Log panel ───────────────────────────────────────────────────────────────

function openLogs(containerId, follow = false, name = containerId) {
  closeLogs();

  _logContainerId = containerId;
  _logFollow = follow;

  const panel = document.getElementById('ct-log-panel');
  const title = document.getElementById('ct-log-title');
  const body = document.getElementById('ct-log-body');
  const followChk = document.getElementById('ct-log-follow');

  title.textContent = name;
  body.textContent = '';
  followChk.checked = follow;
  panel.style.display = 'flex';

  panel.scrollIntoView({ behavior: 'smooth', block: 'nearest' });

  const url = hq(`/api/containers/${encodeURIComponent(containerId)}/logs?tail=300${follow ? '&follow=true' : ''}`);
  _logSource = eventStream(url);
  let lineCount = 0;

  _logSource.onmessage = (e) => {
    try {
      const line = JSON.parse(e.data);
      if (line === '__END__') {
        _logSource.close();
        _logSource = null;
        appendLog('[stream ended]', 'var(--text-dim)');
        return;
      }
      appendLog(line);
      lineCount++;
      // Cap display at 2000 lines to avoid DOM bloat.
      if (lineCount > 2000) {
        const lines = body.textContent.split('\n');
        body.textContent = lines.slice(-1500).join('\n');
        lineCount = 1500;
      }
    } catch { /* ignore malformed */ }
  };

  _logSource.onerror = () => {
    appendLog('[connection lost]', 'var(--error)');
    _logSource = null;
  };
}

function appendLog(text, color = '') {
  const body = document.getElementById('ct-log-body');
  if (!body) return;
  const line = document.createElement('span');
  if (color) line.style.color = color;
  line.textContent = text + '\n';
  body.appendChild(line);
  if (body.scrollTop + body.clientHeight >= body.scrollHeight - 40) {
    body.scrollTop = body.scrollHeight;
  }
}

function closeLogs() {
  if (_logSource) {
    _logSource.close();
    _logSource = null;
  }
  _logContainerId = null;
  const panel = document.getElementById('ct-log-panel');
  if (panel) panel.style.display = 'none';
}

// ── Deploy panel ─────────────────────────────────────────────────────────────

async function openDeployPanel() {
  const panel = document.getElementById('ct-deploy-panel');
  panel.style.display = 'block';
  panel.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  showDeployStep(1);
  document.getElementById('ct-quickdeploy-banner')?.remove();

  if (!_deployTemplates.length) {
    try {
      const data = await get('/api/containers/templates');
      _deployTemplates = data.templates || [];
    } catch { _deployTemplates = []; }
  }
  try { _clusters = (await get('/api/k8s/clusters')).clusters || []; } catch { _clusters = []; }
  await _loadDockerHosts();
  renderTemplatePicker();
}

function closeDeployPanel() {
  const panel = document.getElementById('ct-deploy-panel');
  if (panel) panel.style.display = 'none';
  if (_deploySource) { _deploySource.close(); _deploySource = null; }
  _selectedTemplate = null;
  document.getElementById('ct-quickdeploy-banner')?.remove();
}

function showDeployStep(n) {
  [1, 2, 3].forEach(i => {
    const el = document.getElementById(`ct-deploy-step${i}`);
    if (el) el.style.display = i === n ? 'block' : 'none';
  });
}

const _CATEGORY_ORDER = ['automation', 'ai', 'database', 'storage', 'monitoring', 'community'];
const _CATEGORY_LABELS = {
  automation: 'Automation',
  ai: 'AI & ML',
  database: 'Databases',
  storage: 'Storage',
  monitoring: 'Monitoring',
  community: 'Community',
};

function renderTemplatePicker() {
  const grid = document.getElementById('ct-template-grid');
  if (!grid) return;

  if (!_deployTemplates.length) {
    grid.innerHTML = '<div style="color:var(--text-dim);font-size:12px;padding:8px">No templates available.</div>';
    return;
  }

  // Group by category.
  const groups = new Map();
  for (const t of _deployTemplates) {
    const cat = t.category || 'community';
    if (!groups.has(cat)) groups.set(cat, []);
    groups.get(cat).push(t);
  }

  // Sort categories by preferred order, then alphabetical for unknowns.
  const sortedCats = [...groups.keys()].sort((a, b) => {
    const ia = _CATEGORY_ORDER.indexOf(a), ib = _CATEGORY_ORDER.indexOf(b);
    if (ia === -1 && ib === -1) return a.localeCompare(b);
    if (ia === -1) return 1;
    if (ib === -1) return -1;
    return ia - ib;
  });

  let html = '';
  for (const cat of sortedCats) {
    const label = _CATEGORY_LABELS[cat] || cat.charAt(0).toUpperCase() + cat.slice(1);
    html += `<div class="ct-tmpl-cat">${esc(label)}</div><div class="ct-tmpl-grid-row">`;
    for (const t of groups.get(cat)) {
      const isRunning = _allContainers.some(
        c => (c.labels || {})['ageniusdesk.template'] === t.id && c.state === 'running'
      );
      html += `
        <button class="ct-tmpl-tile" data-tid="${attr(t.id)}">
          ${isRunning ? `<div class="ct-tmpl-tile-running"><span style="width:6px;height:6px;border-radius:50%;background:var(--success);display:inline-block"></span> Running</div>` : ''}
          <div class="ct-tmpl-tile-icon">${esc(t.icon)}</div>
          <div class="ct-tmpl-tile-name">${esc(t.name)}</div>
          <div class="ct-tmpl-tile-footer">
            <div class="ct-tmpl-tile-desc" title="${attr(t.description)}">${esc(t.description)}</div>
            <div class="ct-tmpl-tile-tags">
              ${t.bundle ? '<span class="ct-tmpl-badge" style="background:var(--info-glow);color:var(--info)">bundle</span>' : ''}
              ${t.community ? '<span class="ct-tmpl-badge">community</span>' : ''}
              ${t.documentation_url ? `<a class="ct-tmpl-docs" href="${attr(safeUrl(t.documentation_url))}" target="_blank" rel="noopener" onclick="event.stopPropagation()">Docs</a>` : ''}
            </div>
          </div>
        </button>
      `;
    }
    html += `</div>`;
  }

  // Community drop-in hint (compact single line at bottom).
  const hasCommunity = groups.has('community');
  html += `
    <div style="margin-top:10px;padding:7px 8px;font-size:10px;color:var(--text-dim);
                border-top:1px solid var(--border-dim);line-height:1.5">
      Drop any <code style="font-family:var(--font-mono)">.json</code> into
      <code style="font-family:var(--font-mono)">/app/data/templates/</code> — appears instantly.
      <a href="https://github.com/joelemieux66/n8n-agency/tree/main/docs/community-templates"
         target="_blank" rel="noopener" style="color:var(--info);text-decoration:none">Schema ↗</a>
    </div>
  `;

  grid.innerHTML = html;

  grid.querySelectorAll('.ct-tmpl-tile').forEach(tile => {
    tile.addEventListener('click', () => {
      _selectedTemplate = _deployTemplates.find(t => t.id === tile.dataset.tid);
      if (_selectedTemplate) renderConfigForm();
    });
  });
}

function renderConfigForm() {
  if (!_selectedTemplate) return;

  document.getElementById('ct-deploy-form-title').textContent =
    `Configure ${_selectedTemplate.name}`;

  const fieldsEl = document.getElementById('ct-deploy-fields');
  _secretFields = {};
  const renderField = (f) => {
    const inputId = attr(`ct-field-${f.id}`);
    const inputType = ['text', 'password', 'number'].includes(f.type) ? f.type : 'text';
    let inputHtml = '';
    if (f.type === 'secret') {
      // Mounted after innerHTML lands (see below); the wrapper carries the id.
      inputHtml = `<div id="${inputId}-mount"></div>`;
    } else if (f.type === 'select') {
      inputHtml = `<select id="${inputId}" style="width:100%;padding:6px 8px;font-size:12px;background:var(--bg-input);border:1px solid var(--border-control);border-radius:var(--radius);color:var(--text-primary)">
        ${f.options.map(o => `<option value="${attr(o)}" ${o === String(f.default) ? 'selected' : ''}>${esc(o)}</option>`).join('')}
      </select>`;
    } else {
      inputHtml = `<input id="${inputId}" type="${inputType}" value="${attr(String(f.default))}"
        placeholder="${attr(f.placeholder)}"
        style="width:100%;padding:6px 8px;font-size:12px;background:var(--bg-input);border:1px solid var(--border-control);border-radius:var(--radius);color:var(--text-primary);box-sizing:border-box"
        ${f.required ? 'required' : ''} autocomplete="off">`;
    }
    // URI-encoded: escHtml leaves quotes alone, which would end the attribute early.
    const showWhen = f.show_when && Object.keys(f.show_when).length ? encodeURIComponent(JSON.stringify(f.show_when)) : '';
    return `
      <div data-field="${attr(f.id)}" ${showWhen ? `data-show-when="${showWhen}"` : ''}${f.k8s_only ? ' data-k8s-only' : ''}>
        <label for="${inputId}" style="font-size:11px;color:var(--text-dim);display:block;margin-bottom:4px">
          ${esc(f.label)}${f.required ? '' : ' <span style="opacity:0.5">(optional)</span>'}
        </label>
        ${inputHtml}
        ${f.hint ? `<div style="font-size:10px;color:var(--text-dim);margin-top:3px">${esc(f.hint)}</div>` : ''}
      </div>
    `;
  };
  const mainFields = _selectedTemplate.fields.filter(f => f.group !== 'advanced');
  const advanced = _selectedTemplate.fields.filter(f => f.group === 'advanced');
  const remoteHosts = _dockerHosts.filter(h => h.id !== 'local');
  const targetHtml = (remoteHosts.length || (_selectedTemplate.id === 'n8n' && _clusters.length)) ? `
    <div data-field="__target" style="grid-column:1 / -1">
      <label for="ct-field-__target" style="font-size:11px;color:var(--text-dim);display:block;margin-bottom:4px">Deploy target</label>
      <select id="ct-field-__target" style="width:100%;padding:6px 8px;font-size:12px;background:var(--bg-input);border:1px solid var(--border-control);border-radius:var(--radius);color:var(--text-primary)">
        <option value="docker" ${_dockerHost === 'local' ? 'selected' : ''}>Docker: this host</option>
        ${remoteHosts.map(h => `<option value="docker:${attr(h.id)}" ${_dockerHost === h.id ? 'selected' : ''}>Docker: ${esc(h.name)} (${esc(h.kind)})</option>`).join('')}
        ${_selectedTemplate.id === 'n8n' ? _clusters.map(c => `<option value="k8s:${attr(c.id)}">Kubernetes: ${esc(c.name)}${c.ingress_class ? ` (${esc(c.ingress_class)})` : ''}</option>`).join('') : ''}
      </select>
      <div style="font-size:10px;color:var(--text-dim);margin-top:3px">A cluster deploys the official n8n Helm chart; Postgres and Redis must then be external. The Assistant sandbox and SearXNG deploy as siblings in the release namespace.</div>
    </div>
    <div data-field="host" data-k8s-only hidden>
      <label for="ct-field-host" style="font-size:11px;color:var(--text-dim);display:block;margin-bottom:4px">Public hostname</label>
      <input id="ct-field-host" type="text" placeholder="client-a.n8n.example.com" autocomplete="off"
        style="width:100%;padding:6px 8px;font-size:12px;background:var(--bg-input);border:1px solid var(--border-control);border-radius:var(--radius);color:var(--text-primary);box-sizing:border-box">
      <div style="font-size:10px;color:var(--text-dim);margin-top:3px">Ingress host. Blank = release name + the cluster's host suffix; no ingress when both are empty.</div>
    </div>` : '';
  fieldsEl.innerHTML = targetHtml + mainFields.map(renderField).join('') + (advanced.length ? `
    <details style="grid-column:1 / -1;margin-top:4px">
      <summary style="cursor:pointer;font-size:11px;color:var(--text-dim)">Advanced</summary>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-top:8px">${advanced.map(renderField).join('')}</div>
    </details>` : '');

  // Secret fields: the secretfield component (masked input + "Use existing secret").
  for (const f of _selectedTemplate.fields) {
    if (f.type !== 'secret') continue;
    const mount = document.getElementById(`ct-field-${f.id}-mount`);
    if (!mount) continue;
    _secretFields[f.id] = secretField({ container: mount, label: f.label, prefix: `${_selectedTemplate.id}_${f.id}`,
                                        placeholder: f.placeholder || 'Paste the password or pick a secret' });
    const lbl = mount.parentElement.querySelector('label');
    if (lbl) lbl.style.display = 'none';
  }
  // show_when: hide dependent fields until their controlling field matches.
  _applyShowWhen(fieldsEl);
  const targetSel = document.getElementById('ct-field-__target');
  if (targetSel) {
    targetSel.addEventListener('change', () => { _applyTarget(fieldsEl); _applyShowWhen(fieldsEl); });
    _applyTarget(fieldsEl);
  }
  fieldsEl.addEventListener('change', () => _applyShowWhen(fieldsEl));
  fieldsEl.addEventListener('input', () => _applyShowWhen(fieldsEl));

  // Suggest next free port by looking at already-used ones.
  const portField = document.getElementById('ct-field-port');
  if (portField) {
    const usedPorts = new Set(
      _allContainers.flatMap(c => c.ports)
        .map(p => parseInt(p.split('→')[0]))
        .filter(Boolean)
    );
    let suggested = parseInt(portField.value) || 5678;
    while (usedPorts.has(suggested)) suggested++;
    portField.value = suggested;
  }

  document.getElementById('ct-deploy-err').textContent = '';
  showDeployStep(2);
}

let _secretFields = {};

// One line per post-deploy hook. The sandbox probe carries its round-trip details.
function probeSummary(r) {
  const parts = [];
  if (r.create_ms != null) parts.push(`create ${r.create_ms} ms`);
  if (r.execution_time_ms != null) parts.push(`exec ${r.execution_time_ms} ms`);
  if (Array.isArray(r.versions) && r.versions.length) parts.push(r.versions.join(', '));
  if (r.search_ms != null) parts.push(`search ${r.search_ms} ms`);
  if (r.results != null) parts.push(`${r.results} results`);
  if (Array.isArray(r.engines) && r.engines.length) parts.push(r.engines.join(', '));
  return parts.join(' · ');
}

function renderHookResult(stepsList, item) {
  for (const r of item.results || []) {
    const row = document.createElement('div');
    row.style.cssText = 'display:flex;align-items:flex-start;gap:8px;padding:4px 0';
    const d = r.details || {};
    const detail = r.ok ? probeSummary(d) : (r.reason || d.error || 'failed');
    row.innerHTML = `<span style="color:${r.ok ? 'var(--success)' : 'var(--error)'};flex-shrink:0">${r.ok ? 'Passed' : 'Failed'}</span>`
      + `<span>Hook <code>${esc(r.hook)}</code>${detail ? `<div style="color:var(--text-dim);font-size:10px;margin-top:1px">${esc(detail)}</div>` : ''}</span>`;
    stepsList.appendChild(row);
  }
}

function _showWhenMatches(rule) {
  return Object.entries(rule).every(([id, want]) => {
    const el = document.getElementById(`ct-field-${id}`);
    return el && String(el.value) === String(want);
  });
}

// Kubernetes target: no host port, a hostname instead, and only the storage
// kinds the chart can run (external Postgres/Redis, or sqlite for a test).
function _renderK8sDone(item) {
  const resultBox = document.getElementById('ct-deploy-result');
  document.getElementById('ct-deploy-result-body').innerHTML = `
    Release <code>${esc(item.release)}</code> deployed to namespace <code>${esc(item.namespace)}</code> on cluster <code>${esc(item.cluster_id)}</code>.<br>
    ${item.url ? `Access at <strong>${esc(item.url)}</strong>` : 'No ingress host; port-forward the main service to reach it.'}
    ${item.topology ? `<div style="margin-top:6px;font-size:11px;color:var(--text-dim)">${esc(item.topology.mode)} · ${item.topology.workers || 0} workers · ${esc(item.topology.database?.kind || '')} postgres</div>` : ''}
  `;
  const openLink = document.getElementById('ct-deploy-open-link');
  if (item.url) { openLink.href = safeUrl(item.url); openLink.style.display = ''; } else openLink.style.display = 'none';
  const registerBtn = document.getElementById('ct-deploy-register-btn');
  registerBtn.style.display = '';
  registerBtn.onclick = async () => {
    const bodyEl = document.createElement('div');
    bodyEl.innerHTML = `<p style="font-size:12px;color:var(--text-secondary);margin:0 0 8px">Open the instance, finish n8n's owner setup, create an API key under Settings &rsaquo; n8n API, and paste it here.</p>
      <input id="ct-k8s-reg-key" class="input" style="width:100%;box-sizing:border-box" placeholder="n8n API key">`;
    const ok = await openModal({ title: `Register ${item.release}`, body: bodyEl, confirmLabel: 'Register' });
    if (!ok) return;
    const key = ((document.getElementById('ct-k8s-reg-key') || {}).value || '').trim();
    try {
      await post(`/api/k8s/clusters/${encodeURIComponent(item.cluster_id)}/releases/${encodeURIComponent(item.release)}/register`, { api_key: key, name: item.release });
      toast.success('Instance registered');
    } catch (e) { toast.error(e.message); }
  };
  document.getElementById('ct-deploy-another-btn').onclick = () => showDeployStep(1);
  resultBox.style.display = 'block';
}

function _deployTarget() {
  const sel = document.getElementById('ct-field-__target');
  return sel ? sel.value : 'docker';
}

function _targetIsK8s(t) { return (t || '').startsWith('k8s:'); }
function _targetDockerHost(t) { return (t || '').startsWith('docker:') ? t.slice(7) : 'local'; }

function _applyTarget(fieldsEl) {
  const k8s = _targetIsK8s(_deployTarget());
  const port = fieldsEl.querySelector('[data-field="port"]');
  if (port) port.hidden = k8s;
  fieldsEl.querySelectorAll('[data-k8s-only]').forEach(n => { n.hidden = !k8s; });
  const restrict = (id, allowed, pick) => {
    const sel = document.getElementById(`ct-field-${id}`);
    if (!sel) return;
    if (!sel.dataset.allOptions) sel.dataset.allOptions = JSON.stringify([...sel.options].map(o => o.value));
    const all = JSON.parse(sel.dataset.allOptions);
    const keep = k8s ? all.filter(o => allowed.includes(o)) : all;
    const current = sel.value;
    sel.innerHTML = keep.map(o => `<option value="${attr(o)}">${esc(o)}</option>`).join('');
    sel.value = keep.includes(current) ? current : (k8s ? pick : all[0]);
  };
  restrict('database', ['external', 'sqlite'], 'external');
  restrict('redis', ['external'], 'external');
}

function _applyShowWhen(fieldsEl) {
  const k8s = _targetIsK8s(_deployTarget());
  for (const wrap of fieldsEl.querySelectorAll('[data-show-when]')) {
    let rule = {};
    try { rule = JSON.parse(decodeURIComponent(wrap.dataset.showWhen)); } catch { rule = {}; }
    wrap.hidden = !_showWhenMatches(rule) || (wrap.hasAttribute('data-k8s-only') && !k8s);
  }
}

async function submitDeploy() {
  if (!_selectedTemplate) return;

  const errEl = document.getElementById('ct-deploy-err');
  const fields = {};
  let valid = true;

  const instanceName = (document.getElementById('ct-field-instance_name') || {}).value || '';
  const target = _deployTarget();
  if (_targetIsK8s(target)) fields.host = ((document.getElementById('ct-field-host') || {}).value || '').trim();
  for (const f of _selectedTemplate.fields) {
    const wrap = document.querySelector(`#ct-deploy-fields [data-field="${f.id}"]`);
    if (wrap && wrap.hidden) continue;  // show_when not met: field does not apply
    if (f.type === 'secret') {
      const raw = (_secretFields[f.id] && _secretFields[f.id].getValue() || '').trim();
      if (!raw) continue;
      if (raw.startsWith('$')) { fields[f.id] = raw; continue; }
      try {
        // Promote the pasted value so only the $ref travels with the deploy.
        const p = await post('/api/admin/secrets/promote', { value: raw, prefix: `${_selectedTemplate.id}_${f.id}`, context: instanceName });
        fields[f.id] = p.ref;
      } catch (err) {
        errEl.textContent = `Could not store ${f.label}: ${err.message}`;
        return;
      }
      continue;
    }
    const el = document.getElementById(`ct-field-${f.id}`);
    if (!el) continue;
    const val = el.value.trim();
    if (f.required && !val) {
      el.style.borderColor = 'var(--error)';
      valid = false;
    } else {
      el.style.borderColor = '';
      fields[f.id] = f.type === 'number' ? Number(val) : val;
    }
  }

  if (!valid) {
    errEl.textContent = 'Please fill in all required fields.';
    return;
  }

  // Basic password length check for n8n.
  if (fields.password && fields.password.length < 8) {
    errEl.textContent = 'Password must be at least 8 characters.';
    return;
  }

  errEl.textContent = '';
  showDeployStep(3);

  const stepsList = document.getElementById('ct-deploy-steps-list');
  stepsList.innerHTML = '';
  document.getElementById('ct-deploy-result').style.display = 'none';
  document.getElementById('ct-deploy-error-box').style.display = 'none';

  let deployId;
  try {
    const res = _targetIsK8s(target)
      ? await post('/api/k8s/deploy', { cluster_id: target.slice(4), fields })
      : await post(`/api/containers/deploy?host=${encodeURIComponent(_targetDockerHost(target))}`, { template_id: _selectedTemplate.id, fields });
    deployId = res.deploy_id;
  } catch (err) {
    document.getElementById('ct-deploy-error-box').textContent = `Deploy failed: ${err.message}`;
    document.getElementById('ct-deploy-error-box').style.display = 'block';
    return;
  }

  // Connect SSE and stream progress.
  _deploySource = eventStream(`/api/containers/deploy/${deployId}/progress`);

  _deploySource.onmessage = (e) => {
    let item;
    try { item = JSON.parse(e.data); } catch { return; }

    if (item === null) {
      _deploySource.close();
      _deploySource = null;
      return;
    }

    if (item.event === 'step') {
      const row = document.createElement('div');
      row.style.cssText = 'display:flex;align-items:flex-start;gap:8px;padding:4px 0';
      row.innerHTML = `
        <span style="color:var(--success);flex-shrink:0">✓</span>
        <span>${esc(item.message)}${item.detail ? `<div style="color:var(--text-dim);font-size:10px;margin-top:1px">${esc(item.detail)}</div>` : ''}</span>
      `;
      stepsList.appendChild(row);
      return;
    }

    if (item.event === 'hook_result') { renderHookResult(stepsList, item); return; }
    if (item.event === 'bundle_step') {
      // Bundle progress framing: "Container 2 of 3: redis"
      const row = document.createElement('div');
      row.style.cssText = 'display:flex;align-items:center;gap:8px;padding:8px 0 4px;margin-top:6px;border-top:1px solid var(--border-dim);font-size:11px;font-weight:500;color:var(--info)';
      row.innerHTML = `
        <span style="background:rgba(96,165,250,0.15);color:var(--info);padding:2px 7px;border-radius:8px;font-size:10px">${item.current}/${item.total}</span>
        <span>Container <code>${esc(item.container_name)}</code></span>
      `;
      stepsList.appendChild(row);
      return;
    }

    if (item.event === 'done') {
      if (item.runtime === 'kubernetes') { _renderK8sDone(item); return; }
      if (item.docker_host && item.docker_host !== _dockerHost) {
        // Follow the deploy to its host so the refreshed list shows the new containers.
        _dockerHost = item.docker_host;
        const sel = document.getElementById('ct-host-select');
        if (sel) sel.value = _dockerHost;
        _refreshPublicHost();
      }
      const resultBox = document.getElementById('ct-deploy-result');
      const isBundle = item.bundle === true;
      if (isBundle) {
        const memberRows = (item.containers || []).map(m => `
          <div style="display:flex;align-items:center;gap:8px;padding:3px 0;font-size:12px">
            <span style="background:${m.role === 'primary' ? 'var(--success-glow)' : 'rgba(255,255,255,0.05)'};color:${m.role === 'primary' ? 'var(--success)' : 'var(--text-dim)'};padding:1px 6px;border-radius:8px;font-size:9px;font-weight:500;text-transform:uppercase;font-family:var(--font-mono)">${esc(m.role)}</span>
            <code>${esc(m.name)}</code>
            ${m.url ? `<a href="${attr(safeUrl(m.url))}" target="_blank" style="color:var(--accent-text);font-size:11px">${esc(m.url)} &rarr;</a>` : ''}
          </div>
        `).join('');
        document.getElementById('ct-deploy-result-body').innerHTML = `
          Bundle <code>${esc(item.bundle_id)}</code> deployed (${(item.containers || []).length} containers).<br>
          ${item.primary_url ? `Access at <strong>${esc(item.primary_url)}</strong>` : ''}
          <div style="margin-top:10px;padding:8px;background:var(--bg-input);border-radius:var(--radius)">${memberRows}</div>
        `;
      } else {
        document.getElementById('ct-deploy-result-body').innerHTML = `
          Container <code>${esc(item.container_name)}</code> is running.<br>
          ${item.url ? `Access at <strong>${esc(item.url)}</strong>` : ''}
        `;
      }
      const openLink = document.getElementById('ct-deploy-open-link');
      if (item.url) {
        openLink.href = safeUrl(item.url);
        openLink.style.display = '';
      } else {
        openLink.style.display = 'none';
      }

      // "Add to n8n Agency" only makes sense for n8n, bundle or single container.
      const registerBtn = document.getElementById('ct-deploy-register-btn');
      const tmplId = (isBundle ? item.template_id : null) || (_selectedTemplate && _selectedTemplate.id);
      registerBtn.style.display = tmplId === 'n8n' ? '' : 'none';

      registerBtn.onclick = () => {
        const instanceUrl = item.url || '';
        const bodyEl = document.createElement('div');
        bodyEl.style.cssText = 'font-size:13px;line-height:1.7';
        bodyEl.innerHTML = `
          <p style="margin:0 0 12px;color:var(--text-secondary)">
            Before you can add this instance, n8n needs a one-time first-run setup:
          </p>
          <ol style="margin:0 0 14px;padding-left:18px;display:flex;flex-direction:column;gap:8px">
            <li>
              <strong>Open the instance</strong> and complete the owner account setup (email + password).
              ${instanceUrl ? `<br><a href="${attr(safeUrl(instanceUrl))}" target="_blank" style="color:var(--accent-text)">${esc(instanceUrl)} &rarr;</a>` : ''}
            </li>
            <li>
              Inside n8n: <strong>Settings &rsaquo; n8n API</strong>, enable the API and create an API key. Copy it.
            </li>
            <li>
              Return to <strong>Settings &rsaquo; Instances</strong> here and click Add instance — paste the URL and key.
              Workers, Redis and queue mode are read from the bundle that answers that URL.
            </li>
          </ol>
          ${instanceUrl ? `<p style="margin:0;font-size:11px;color:var(--text-dim)">URL: <code>${esc(instanceUrl)}</code></p>` : ''}
        `;
        openModal({
          title: 'Add to n8n Agency — setup required',
          body: bodyEl,
          confirmLabel: 'Go to Instances settings',
          cancelLabel: 'Close',
        }).then(confirmed => {
          if (confirmed) {
            window.__nav('settings');
            setTimeout(() => { if (window.__settingsTab) window.__settingsTab('instances'); }, 300);
          }
        });
      };

      document.getElementById('ct-deploy-another-btn').onclick = () => {
        _selectedTemplate = null;
        openDeployPanel();
      };

      resultBox.style.display = 'block';
      // Refresh container list to show the new one.
      setTimeout(() => loadContainers(), 1500);
      return;
    }

    if (item.event === 'error') {
      const errBox = document.getElementById('ct-deploy-error-box');
      if (item.partial) {
        // Bundle deploy failed mid-stream. Show what's running, what failed,
        // and offer destroy + redeploy as the recovery path.
        errBox.innerHTML = `
          <div style="font-weight:500;margin-bottom:4px">Bundle partially deployed</div>
          <div style="font-size:11px;margin-bottom:6px">${esc(item.message)}</div>
          <div style="font-size:11px;color:var(--text-dim);line-height:1.6">
            Bundle: <code>${esc(item.bundle_id || '')}</code><br>
            Started: ${(item.started || []).map(s => `<code>${esc(s)}</code>`).join(', ') || '(none)'}<br>
            Failed: <code>${esc(item.failed || '')}</code><br>
            Remaining: ${(item.remaining || []).map(s => `<code>${esc(s)}</code>`).join(', ') || '(none)'}
          </div>
          <div style="margin-top:8px;display:flex;gap:6px">
            <button class="btn btn-sm btn-ghost" id="ct-bundle-destroy-partial">Destroy partial bundle</button>
          </div>
        `;
        const destroyBtn = document.getElementById('ct-bundle-destroy-partial');
        if (destroyBtn) {
          destroyBtn.onclick = async () => {
            try {
              await apiFetch(hq(`/api/containers/bundle/${encodeURIComponent(item.bundle_id)}?remove_volumes=true`), { method: 'DELETE' });
              toast.success('Partial bundle destroyed');
              setTimeout(() => loadContainers(), 500);
              errBox.style.display = 'none';
            } catch (e) {
              toast.error(`Destroy failed: ${e.message}`);
            }
          };
        }
      } else {
        errBox.textContent = item.message;
      }
      errBox.style.display = 'block';
      _deploySource.close();
      _deploySource = null;
    }
  };

  _deploySource.onerror = () => {
    document.getElementById('ct-deploy-error-box').textContent = 'Connection to deploy stream lost.';
    document.getElementById('ct-deploy-error-box').style.display = 'block';
    _deploySource = null;
  };
}
