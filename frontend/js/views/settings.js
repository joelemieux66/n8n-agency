/**
 * Settings view — instance management, secrets store, themes, error handler.
 */

import { get, post, put, patch, del, apiFetch, eventStream } from '../api.js';
import * as toast from '../components/toast.js';
import { setActiveTheme, getCurrentTheme } from '../themes.js';
import { secretField, invalidateRefsCache } from '../components/secretfield.js';
import { renderTargets } from './targets.js';
import { renderModules } from './settings-modules.js';
import { renderWorkspacesCard, fetchWorkspaces } from './settings-workspaces.js';
import { renderAlerts } from './settings-alerts.js';
import { renderFeatures } from './settings-features.js';
import { renderAccount } from './settings-account.js';
import { renderOrganization } from './settings-org.js';
import { renderFleetModels } from '../components/fleet-models.js';
import { openModal } from '../components/modal.js';
import { getErrorLookback, setErrorLookback, lookbackOptionsHtml } from '../error-prefs.js';
import { esc, attr, jsStr } from '../lib/html.js';
import { openSignIn } from '../lib/n8n-signin.js';
import { filterBar, wireFilter, searchText, eachLimited } from '../lib/listfilter.js';

const COLORS = ['#FF91AC', '#60a5fa', '#34d399', '#fbbf24', '#a78bfa', '#f472b6', '#38bdf8', '#fb923c'];

export async function render(container) {
  container.innerHTML = `
    <div class="section-header">
      <h2 class="section-title">Settings</h2>
    </div>

    <!-- Tabs -->
    <div style="display:flex;gap:2px;margin-bottom:20px;border-bottom:1px solid var(--border-dim);flex-wrap:wrap">
      <button class="tab-btn active" data-tab="instances" onclick="window.__settingsTab('instances')">Instances</button>
      <button class="tab-btn" data-tab="targets" onclick="window.__settingsTab('targets')">Targets</button>
      <button class="tab-btn" data-tab="mcp" onclick="window.__settingsTab('mcp')">MCP Servers</button>
      <button class="tab-btn" data-tab="assistant" onclick="window.__settingsTab('assistant')">AI Settings</button>
      <button class="tab-btn" data-tab="secrets" onclick="window.__settingsTab('secrets')">Secrets</button>
      <button class="tab-btn" data-tab="themes" onclick="window.__settingsTab('themes')">Themes</button>
      <button class="tab-btn" data-tab="error-handler" onclick="window.__settingsTab('error-handler')">Error handler</button>
      <button class="tab-btn" data-tab="alerts" onclick="window.__settingsTab('alerts')">Alerts</button>
      <button class="tab-btn" data-tab="modules" onclick="window.__settingsTab('modules')">Modules</button>
      <button class="tab-btn" data-tab="features" onclick="window.__settingsTab('features')">Features</button>
      <button class="tab-btn" data-tab="platform" onclick="window.__settingsTab('platform')">Platform</button>
      <button class="tab-btn" data-tab="account" data-auth="accounts" onclick="window.__settingsTab('account')">Account</button>
      <button class="tab-btn" data-tab="organization" data-auth="accounts" onclick="window.__settingsTab('organization')">Organization</button>
      <button class="tab-btn" data-tab="help" onclick="window.__settingsTab('help')">Help &amp; Tips</button>
    </div>

    <div id="settings-tab-content"></div>
  `;

  window.__settingsTab = switchTab;
  applyTabFeatures(container);
  // Account and Organization exist only in accounts mode (AGD_AUTH_MODE local/cloud).
  const accountsMode = window.__auth && window.__auth.mode !== 'edge';
  container.querySelectorAll('.tab-btn[data-auth="accounts"]').forEach(b => { b.style.display = accountsMode ? '' : 'none'; });
  switchTab('instances');
}

// Tabs that belong to a switched-off feature are hidden (Settings › Features).
function applyTabFeatures(container) {
  const map = window.__features?.settings_tabs || {};
  container.querySelectorAll('.tab-btn[data-tab]').forEach(b => {
    const feature = map[b.dataset.tab];
    if (!feature) return;
    b.style.display = window.__featureOn && !window.__featureOn(feature) ? 'none' : '';
  });
}
window.__applySettingsTabFeatures = () => applyTabFeatures(document);

function switchTab(tab) {
  // Leaving the assistant tab should dismiss the stale-model notice.
  dismissStaleModelNotice();
  document.querySelectorAll('.tab-btn').forEach(b => b.classList.toggle('active', b.dataset.tab === tab));
  const el = document.getElementById('settings-tab-content');
  if (tab === 'instances') renderInstances(el);
  else if (tab === 'targets') renderTargets(el);
  else if (tab === 'mcp') renderMCP(el);
  else if (tab === 'assistant') renderAssistant(el);
  else if (tab === 'secrets') renderSecrets(el);
  else if (tab === 'themes') renderThemes(el);
  else if (tab === 'error-handler') renderErrorHandler(el);
  else if (tab === 'alerts') renderAlerts(el);
  else if (tab === 'modules') renderModules(el);
  else if (tab === 'features') renderFeatures(el);
  else if (tab === 'platform') renderPlatform(el);
  else if (tab === 'account') renderAccount(el);
  else if (tab === 'organization') renderOrganization(el);
  else if (tab === 'help') renderHelp(el);
}

// ── Help & Tips ───────────────────────────────────────────────────────────────

function renderHelp(el) {
  const tipsOn = window.__tipsEnabled ? window.__tipsEnabled() : true;
  el.innerHTML = `
    <div class="card" style="margin-bottom:16px">
      <div class="card-header"><span class="card-title">Page tips</span></div>
      <p style="font-size:13px;color:var(--text-secondary);margin-bottom:14px">
        Short coachmarks appear the first time you open each view, pointing out the
        key controls. Manage them here.
      </p>
      <label style="display:flex;align-items:center;gap:10px;font-size:13px;cursor:pointer;margin-bottom:16px">
        <input type="checkbox" id="help-tips-toggle" ${tipsOn ? 'checked' : ''}
               style="width:15px;height:15px;accent-color:var(--accent)">
        Show page tips
      </label>
      <div style="display:flex;gap:8px;flex-wrap:wrap">
        <button class="btn btn-sm" id="help-replay">Replay tips on this page</button>
        <button class="btn btn-sm btn-ghost" id="help-reset">Reset all tips</button>
      </div>
      <p style="font-size:11px;color:var(--text-dim);margin-top:10px">
        "Replay" opens the tour for the last view you visited before Settings.
      </p>
    </div>

    <div class="card">
      <div class="card-header"><span class="card-title">Setup</span></div>
      <p style="font-size:13px;color:var(--text-secondary);margin-bottom:14px">
        Reopen the guided setup if you dismissed it or want to revisit a step.
      </p>
      <div style="display:flex;gap:8px;flex-wrap:wrap">
        <button class="btn btn-sm" id="help-checklist">Reopen setup checklist</button>
        <button class="btn btn-sm btn-ghost" id="help-wizard">Reopen setup wizard</button>
      </div>
    </div>`;

  el.querySelector('#help-tips-toggle')?.addEventListener('change', (e) => {
    if (window.__setTipsEnabled) window.__setTipsEnabled(e.target.checked);
  });
  el.querySelector('#help-replay')?.addEventListener('click', () => {
    // window.__currentView is "settings" right now, so target the prior view.
    const prior = window.__priorView && window.__priorView !== 'settings' ? window.__priorView : 'settings';
    if (window.__replayTour) window.__replayTour(prior);
    if (prior !== 'settings' && window.__nav) window.__nav(prior);
  });
  el.querySelector('#help-reset')?.addEventListener('click', () => {
    if (window.__resetTips) window.__resetTips();
    toast.success('All tips reset. They will reappear as you visit views.');
  });
  el.querySelector('#help-checklist')?.addEventListener('click', () => {
    try { localStorage.removeItem('agd_getstarted_dismissed'); } catch { /* ignore */ }
    if (window.__nav) window.__nav('dashboard');
  });
  el.querySelector('#help-wizard')?.addEventListener('click', () => {
    if (window.__openWizard) window.__openWizard();
  });
}

// ── Instances ───────────────────────────────────────────────────────────────

async function renderInstances(el) {
  el.innerHTML = `
    <div id="ws-card"></div>
    <div class="card" style="margin-bottom:16px">
      <div class="card-header">
        <span class="card-title">n8n instances</span>
        <div id="inst-add-area" style="display:flex;align-items:center;gap:8px"></div>
      </div>
      <p style="font-size:12px;color:var(--text-secondary);margin-bottom:12px">
        Manage any n8n instance — self-hosted, DigitalOcean, Hostinger, Railway, Render, Hetzner, Coolify, or n8n Cloud. Just provide the URL and an API key.
      </p>
      <div id="inst-list"><div class="spinner"></div></div>
    </div>
  `;
  renderWorkspacesCard(document.getElementById('ws-card'));
  window.__refreshSettingsInstances = loadInstances;
  loadInstances();
}

async function loadInstances() {
  const el = document.getElementById('inst-list');
  const addArea = document.getElementById('inst-add-area');
  if (!el) return;
  try {
    // Fetch instances, containers, and host-aliases in parallel. Container and
    // alias fetches are best-effort (Docker may be unavailable).
    const [data, containersData, aliasData, workspaces] = await Promise.all([
      get('/api/n8n/instances'),
      get('/api/containers?all=true').catch(() => ({ containers: [] })),
      get('/api/containers/host-aliases').catch(() => ({ aliases: [] })),
      fetchWorkspaces(),
    ]);
    const instances = data.instances || [];
    const containers = containersData.containers || [];
    const hostAliases = new Set((aliasData.aliases || []).map(a => a.toLowerCase()));
    if (addArea) {
      addArea.innerHTML = `
        <span style="font-size:11px;color:var(--text-dim)">${instances.length} instances</span>
        <button class="btn btn-sm btn-primary" onclick="window.__addInstance()">+ Add instance</button>
      `;
    }

    if (!instances.length) {
      el.innerHTML = '<div class="empty-state"><p>No instances connected yet. Click <strong>+ Add instance</strong> to get started.</p></div>';
      return;
    }

    // A session picks its own instance; the installation default is a separate value an administrator sets.
    const sessionMode = !!(window.__auth && window.__auth.mode !== 'edge');
    const canSetDefault = sessionMode && !!window.__auth.install_admin;
    const wsName = Object.fromEntries((workspaces || []).map(w => [w.id, w.name]));
    const sims = instances.filter(i => i.simulated).length;
    el.innerHTML = `${filterBar('set-inst', instances.length, { placeholder: 'Search name, URL or workspace',
      statuses: sims ? [['', 'Every instance'], ['real', 'Connected instances'], ['simulated', `Simulated (${sims})`]] : [] })}
      <div class="table-wrap"><table>
      <thead><tr><th></th><th>Name</th><th>URL</th><th>API Key</th><th>Workspace</th><th></th></tr></thead>
      <tbody>${instances.map(inst => {
        const matched = _matchContainer(inst, containers, hostAliases);
        const containerId = matched ? matched.id_full : null;
        const updateCell = containerId
          ? `<button class="btn btn-sm btn-ghost" onclick="window.__instUpdate('${jsStr(inst.id)}','${jsStr(inst.name)}','${jsStr(containerId)}')">Update</button>`
          : `<span class="pill pill-neutral" style="font-size:9px" title="No managed container found for this instance">Not auto-updateable</span>`;
        return `
        <tr id="inst-row-${attr(inst.id)}" class="set-inst" data-id="${attr(inst.id)}" data-search="${attr(searchText(inst.name, inst.url, wsName[inst.workspace_id]))}" data-status="${inst.simulated ? 'simulated' : 'real'}">
          <td>
            <span class="instance-dot" style="background:${attr(inst.color || 'var(--accent)')};cursor:pointer" onclick="window.__activateInst('${jsStr(inst.id)}')" title="${inst.active ? 'Active' : 'Click to switch'}"></span>
          </td>
          <td style="font-weight:500">
            ${esc(inst.name)}${inst.simulated ? ' <span class="pill pill-neutral" style="font-size:9px" title="Synthetic instance served by the fleet simulator">SIM</span>' : ''}
            <button class="btn btn-sm btn-ghost" style="padding:0 4px;font-size:11px" title="Rename instance"
              onclick="window.__instRename('${jsStr(inst.id)}','${jsStr(inst.name)}')">&#9998;</button>
            ${inst.active ? '<span class="pill pill-success" style="font-size:9px;margin-left:4px">ACTIVE</span>' : ''}
            ${sessionMode && inst.default ? '<span class="pill pill-neutral" style="font-size:10px;margin-left:4px" title="API keys, the dashboard MCP token and error webhooks that name no instance use this one">Installation default</span>' : ''}
            ${_capabilityChip(inst)}
          </td>
          <td style="font-family:var(--font-mono);font-size:12px">${esc(inst.url)}
            <div class="inst-topology" id="inst-topo-${attr(inst.id)}" data-runtime="${attr(inst.runtime || 'external')}" style="font-family:var(--font-sans);font-size:11px;color:var(--text-dim);margin-top:2px">${_topologyLine(inst)}</div>
            <div class="inst-health" id="inst-health-${attr(inst.id)}" style="font-family:var(--font-sans);margin-top:3px"></div>
          </td>
          <td style="font-size:12px;color:var(--text-dim)">${esc(inst.key_hint || 'configured')}
            <button class="btn btn-sm btn-ghost" style="padding:0 4px;font-size:11px" title="Rotate API key"
              onclick="window.__instRotateKey('${jsStr(inst.id)}','${jsStr(inst.name)}')">Rotate</button>
            ${inst.agd_key_label ? `<div style="font-size:10px">minted: ${esc(inst.agd_key_label)}</div>` : ''}
            ${inst.has_login ? `<button class="btn btn-sm btn-ghost" style="padding:0 4px;font-size:11px" title="Mint a scoped API key for AGD over the stored owner login and store it here" onclick="window.__instMintKey('${jsStr(inst.id)}','${jsStr(inst.name)}')">Mint key</button>` : ''}
          </td>
          <td>
            <select class="workspace-select" style="min-width:120px"
                    onchange="window.__moveInst('${jsStr(inst.id)}', this.value)">
              ${workspaces.map(ws => `
                <option value="${attr(ws.id)}"${(inst.workspace_id || 'default') === ws.id ? ' selected' : ''}>
                  ${esc(ws.name)}
                </option>
              `).join('')}
            </select>
          </td>
          <td style="white-space:nowrap">
            ${updateCell}
            ${canSetDefault && !inst.default ? `<button class="btn btn-sm btn-ghost" onclick="window.__instMakeDefault('${jsStr(inst.id)}','${jsStr(inst.name)}')" title="API keys, the dashboard MCP token and error webhooks that name no instance will use this one. Your own selection does not change">Make default</button>` : ''}
            ${inst.has_login ? `<button class="btn btn-sm btn-ghost" onclick="window.__instLogin('${jsStr(inst.id)}','${jsStr(inst.login_url || inst.url)}')" title="Open n8n sign-in">Sign in to n8n</button>` : ''}
            <button class="btn btn-sm btn-ghost" onclick="window.__instCredentials('${jsStr(inst.id)}','${jsStr(inst.name)}','${jsStr(inst.url)}','${jsStr(inst.color || '')}')">Credentials</button>
            <button class="btn btn-sm btn-ghost" onclick="window.__instEvents('${jsStr(inst.id)}','${jsStr(inst.name)}','${jsStr(inst.color || '')}')" title="Push (licensed log streaming) or poll (Community)">Events${inst.event_source === 'push' ? ' · push' : ''}</button>
            <button class="btn btn-sm btn-ghost" onclick="window.__instVault('${jsStr(inst.id)}','${jsStr(inst.name)}','${jsStr(inst.color || '')}')" title="External Secrets provider connections on this n8n (licensed)">Vault</button>
            <button class="btn btn-sm btn-ghost" onclick="window.__instIdentity('${jsStr(inst.id)}','${jsStr(inst.name)}','${jsStr(inst.color || '')}')" title="OIDC / SAML login and MFA enforcement on this n8n (licensed)">Identity</button>
            <button class="btn btn-sm btn-ghost btn-danger" onclick="window.__removeInst('${jsStr(inst.id)}','${jsStr(inst.name)}')">Remove</button>
          </td>
        </tr>
        <tr id="inst-prog-${attr(inst.id)}" style="display:none">
          <td colspan="6" style="padding:0">
            <div style="padding:10px 14px;background:rgba(96,165,250,0.05);border-top:1px solid var(--border-dim)">
              <div id="inst-prog-header-${attr(inst.id)}" style="display:flex;align-items:center;gap:8px;margin-bottom:6px">
                <span class="spinner" style="width:12px;height:12px;border-width:2px;margin:0;flex-shrink:0" id="inst-prog-spinner-${attr(inst.id)}"></span>
                <span style="font-size:11px;font-weight:500;color:var(--text-secondary)">Updating ${esc(inst.name)}...</span>
              </div>
              <div id="inst-prog-log-${attr(inst.id)}"
                   style="font-family:var(--font-mono);font-size:11px;color:var(--text-secondary);
                          max-height:80px;overflow-y:auto;display:flex;flex-direction:column;gap:2px">
              </div>
            </div>
          </td>
        </tr>`;
      }).join('')}</tbody>
    </table></div>`;
    // Topology and health probes run for the rows on screen only, a few at a time.
    const byId = Object.fromEntries(instances.map(i => [i.id, i]));
    const probed = new Set();
    const probeShown = () => {
      const shown = [...el.querySelectorAll('tr.set-inst:not([hidden])')].map(r => byId[r.dataset.id])
        .filter(i => i && !probed.has(i.id));
      shown.forEach(i => probed.add(i.id));
      _fillTopologies(shown, containers, hostAliases);
      _fillHealth(shown);
    };
    // An update's progress row is a separate <tr>: it follows its instance row in and out of view.
    const syncProgress = () => el.querySelectorAll('tr.set-inst').forEach(r => {
      const prog = document.getElementById(`inst-prog-${r.dataset.id}`);
      if (prog) prog.hidden = r.hidden;
    });
    const onChange = () => { syncProgress(); probeShown(); };
    if (!wireFilter(el, 'set-inst', 'tr.set-inst', { onChange })) probeShown();
  } catch (e) {
    el.innerHTML = `<div class="empty-state"><p>Failed to load: ${esc(e.message)}</p></div>`;
  }
}

// Moving an instance is the only thing that reassigns its workspace: a silent
// reassignment is how one client's errors end up in another client's view.
window.__moveInst = async (id, workspaceId) => {
  try {
    await put(`/api/n8n/instances/${id}/workspace`, { workspace_id: workspaceId });
    toast.success('Moved');
    if (window.__refreshWorkspaces) await window.__refreshWorkspaces();
    if (window.__refreshInstances) await window.__refreshInstances();
    loadInstances();
  } catch (e) { toast.error(e.message); loadInstances(); }
};

// ── Container matching ───────────────────────────────────────────────────────

/**
 * Given an instance record, a list of containers from GET /api/containers,
 * and the set of host aliases from GET /api/containers/host-aliases,
 * return the first running container that appears to back this instance, or null.
 *
 * Matching strategy (first win):
 *  1. Instance URL hostname matches container's compose_service name and
 *     instance URL port matches a container-side port in the port bindings.
 *  2. Instance URL hostname is local (in hostAliases) AND a running container
 *     publishes the instance URL port on the host.
 *
 * "Local" means the hostname resolves to this Docker host — determined by the
 * /api/containers/host-aliases endpoint which includes loopback aliases,
 * host.docker.internal, and the Docker host's gateway/LAN IP.
 *
 * Restricted to containers whose image contains "n8n" or whose labels
 * mark them as an n8n deployment, so we don't accidentally match a Postgres
 * container that happens to share a port.
 *
 * Port string format from _normalize(): "5678→5678/tcp" (unicode arrow U+2192).
 */
// Runtime pill plus the topology summary ("queue · 2 workers · runners · postgres (private)").
function _topologyLine(inst) {
  const runtime = inst.runtime || 'external';
  const pill = `<span class="pill pill-neutral" style="font-size:9px;margin-right:4px">${esc(runtime)}</span>`;
  return inst.topology_summary ? pill + esc(inst.topology_summary) : pill;
}

// Instances without a stored topology get one derived by the backend (local
// bundle or compose project, or a registered remote Docker host), filled in
// after render; a 404 just leaves the runtime pill.
async function _fillTopologies(instances, containers, hostAliases) {
  for (const inst of instances) {
    if (inst.topology_summary) continue;
    if ((inst.runtime || 'external') === 'external' && !_matchContainer(inst, containers, hostAliases)
        && !_remoteHostsKnown) continue;
    try {
      const t = await get(`/api/n8n/instances/${encodeURIComponent(inst.id)}/topology`);
      const node = document.getElementById(`inst-topo-${inst.id}`);
      if (node && t.topology_summary) node.innerHTML = _topologyLine(t);
    } catch { /* no bundle answers this URL; leave the runtime pill */ }
  }
}

// Per-role readiness chips (main 1/1 · worker 2/2 ...), one request per instance.
export function healthChips(h) {
  if (!h || !h.roles || !h.roles.length) {
    return h && h.error ? `<span class="pill pill-neutral" style="font-size:9px" title="${attr(h.error)}">health unknown</span>` : '';
  }
  return h.roles.map(r => {
    const cls = r.ready >= r.desired && r.desired ? 'pill-success' : r.ready ? 'pill-warning' : 'pill-danger';
    const title = (r.members || []).map(m => `${m.name}: ${m.state || ''} ${m.health || ''}`.trim()).join('\n');
    return `<span class="pill ${cls}" style="font-size:9px;margin-right:3px" title="${attr(title)}">${esc(r.role)} ${r.ready}/${r.desired}</span>`;
  }).join('');
}

// Queue chip beside the readiness chips: "queue 12 waiting · 8 active", red while an incident is open.
export function queueChip(q) {
  if (!q || !q.queue_mode) return '';
  const w = q.counts?.waiting?.value, a = q.counts?.active?.value;
  if (w === null || w === undefined) {
    return `<span class="pill pill-neutral" style="font-size:9px" title="no queue sample yet">queue unknown</span>`;
  }
  const cls = (q.alerts || []).length ? 'pill-danger' : 'pill-success';
  const title = (q.alerts || []).map(x => x.title).join('\n') || `source ${q.counts?.waiting?.source || ''}`;
  return `<span class="pill ${cls}" style="font-size:9px;margin-right:3px" title="${attr(title)}">queue ${w} waiting · ${a ?? '--'} active</span>`;
}

/**
 * Per-role readiness for many instances, in batch reads of 25 sent together.
 * `onBatch(results)` runs as each batch answers, so slow instances do not hold up the rest.
 */
export async function fetchHealthBatched(ids, onBatch) {
  const chunks = [];
  for (let i = 0; i < ids.length; i += 25) chunks.push(ids.slice(i, i + 25));
  await Promise.all(chunks.map(async chunk => {
    try {
      const r = await get(`/api/n8n/instances-health?ids=${chunk.map(encodeURIComponent).join(',')}`);
      onBatch(r.results || {});
    } catch { /* those rows stay without chips */ }
  }));
}

async function _fillHealth(instances) {
  await fetchHealthBatched(instances.map(i => i.id), results => {
    for (const [id, h] of Object.entries(results)) {
      const node = document.getElementById(`inst-health-${id}`);
      if (node) node.innerHTML = healthChips(h);
    }
  });
  // Queue chips: only queue-mode instances, a handful at most.
  await eachLimited(instances.filter(i => (i.topology || {}).mode === 'queue'), 6, async inst => {
    const node = document.getElementById(`inst-health-${inst.id}`);
    if (!node) return;
    try { node.insertAdjacentHTML('beforeend', queueChip(await get(`/api/queues/instances/${encodeURIComponent(inst.id)}`))); }
    catch { /* no queue sample yet */ }
  });
}

let _remoteHostsKnown = false;
get('/api/containers/hosts').then(d => { _remoteHostsKnown = ((d.hosts || []).length > 1); }).catch(() => {});

function _matchContainer(inst, containers, hostAliases) {
  if (!inst || !containers || !containers.length) return null;

  const n8nContainers = containers.filter(c => {
    const labels = c.labels || {};
    if (labels['ageniusdesk.template'] === 'n8n') return true;
    if (labels['agd.type'] === 'n8n') return true;
    return (c.image || '').toLowerCase().includes('n8n');
  });
  if (!n8nContainers.length) return null;

  // Parse a URL safely, return {hostname, port} or null.
  const parseUrl = (raw) => {
    if (!raw) return null;
    try {
      const u = new URL(raw);
      const port = u.port || (u.protocol === 'https:' ? '443' : '80');
      return { hostname: u.hostname.toLowerCase(), port };
    } catch { return null; }
  };

  // Extract the published (host-side) port from a normalized port string.
  // Handles both "5678→5678/tcp" (unicode arrow) and legacy "5678->5678/tcp".
  const hostPort = (p) => {
    const m = p.match(/^(\d+)[→>-]/);
    return m ? m[1] : null;
  };

  // Extract the container-side (internal) port from a normalized port string.
  const containerPort = (p) => {
    const m = p.match(/\d+[→>-]+(\d+)/);
    return m ? m[1] : null;
  };

  const instUrl  = parseUrl(inst.url);
  const loginUrl = parseUrl(inst.login_url);

  for (const c of n8nContainers) {
    // Strategy 1: compose service name match + internal port match.
    // Only applies when the instance URL uses the service name as hostname.
    if (c.compose_service && instUrl && c.compose_service === instUrl.hostname) {
      const hasInternalPort = (c.ports || []).some(p => containerPort(p) === instUrl.port);
      if (hasInternalPort || !(c.ports || []).length) return c;
    }

    // Strategy 2: host port match — but only when the instance URL hostname
    // resolves to THIS Docker host (i.e. it's in the hostAliases set).
    // This prevents falsely matching a container when the instance points to a
    // different physical host (e.g. 10.99.0.80 vs the local 10.99.0.15).
    const aliases = hostAliases instanceof Set ? hostAliases : new Set(hostAliases || []);
    for (const candidateUrl of [instUrl, loginUrl]) {
      if (!candidateUrl) continue;
      if (!aliases.has(candidateUrl.hostname)) continue;
      const hasHostPort = (c.ports || []).some(p => hostPort(p) === candidateUrl.port);
      if (hasHostPort) return c;
    }
  }

  return null;
}

// ── Instance update (n8n version push) ───────────────────────────────────────

window.__instUpdate = async (instId, name, containerId) => {
  const confirmed = await openModal({
    title: 'Update n8n instance',
    body: 'This will stop the container, pull the latest n8n image, and restart it. There will be brief downtime.',
    confirmLabel: 'Update',
    cancelLabel: 'Cancel',
    danger: true,
  });
  if (!confirmed) return;

  _instUpdateSSE(instId, name, containerId);
};

async function _instUpdateSSE(instId, name, containerId) {
  const progRow  = document.getElementById(`inst-prog-${instId}`);
  const logEl    = document.getElementById(`inst-prog-log-${instId}`);
  const spinner  = document.getElementById(`inst-prog-spinner-${instId}`);
  const headerEl = document.getElementById(`inst-prog-header-${instId}`);

  if (!progRow || !logEl) return;

  progRow.style.display = '';
  logEl.innerHTML = '';

  const appendLine = (text, color = '') => {
    const line = document.createElement('span');
    if (color) line.style.color = color;
    line.textContent = text;
    logEl.appendChild(line);
    logEl.scrollTop = logEl.scrollHeight;
  };

  const setStatus = (text) => {
    if (!headerEl) return;
    const statusSpan = headerEl.querySelector('span:last-child');
    if (statusSpan) statusSpan.textContent = text;
  };

  let deployId;
  try {
    const res = await post(`/api/containers/${encodeURIComponent(containerId)}/recreate`, {});
    deployId = res.deploy_id;
  } catch (err) {
    appendLine(`Update failed: ${err.message}`, 'var(--error)');
    if (spinner) spinner.style.display = 'none';
    setStatus(`Update failed: ${name}`);
    return;
  }

  const es = eventStream(`/api/containers/deploy/${deployId}/progress`);

  es.onmessage = (e) => {
    let item;
    try { item = JSON.parse(e.data); } catch { return; }
    if (item === null) { es.close(); return; }

    if (item.event === 'step') {
      appendLine(item.message);
      return;
    }

    if (item.event === 'done') {
      es.close();
      appendLine(`${name} updated and restarted.`, 'var(--success)');
      if (spinner) spinner.style.display = 'none';
      setStatus(`${name} updated successfully.`);
      setTimeout(() => loadInstances(), 2000);
      return;
    }

    if (item.event === 'error') {
      es.close();
      appendLine(item.message || 'Update failed.', 'var(--error)');
      if (spinner) spinner.style.display = 'none';
      setStatus(`Update failed for ${name}.`);
    }
  };

  es.onerror = () => {
    appendLine('Lost connection to update stream.', 'var(--error)');
    if (spinner) spinner.style.display = 'none';
    es.close();
  };
}

window.__activateInst = async (id) => {
  try {
    await post(`/api/n8n/instances/${id}/activate`);
    toast.success('Switched instance');
    loadInstances();
    if (window.__refreshInstances) window.__refreshInstances();
  } catch (e) { toast.error(e.message); }
};

// Installation administrators only: the default for callers without a session.
window.__instMakeDefault = async (id, name) => {
  if (!confirm(`Make "${name}" the installation default? API keys, the dashboard MCP token and error webhooks that name no instance will use it.`)) return;
  try {
    await post(`/api/n8n/instances/${encodeURIComponent(id)}/default`);
    toast.success(`"${name}" is the installation default`);
    loadInstances();
  } catch (e) { toast.error(e.message); }
};

window.__removeInst = async (id, name) => {
  if (!confirm(`Remove "${name}"? This won't affect the n8n server itself.`)) return;
  try {
    await del(`/api/n8n/instances/${id}`);
    toast.success(`Removed "${name}"`);
    loadInstances();
    if (window.__refreshInstances) window.__refreshInstances();
  } catch (e) { toast.error(e.message); }
};

// Users authenticate directly with their own n8n account.
window.__instLogin = async (id, address) => {
  try {
    await openSignIn(id, address, { get, win: window });
  } catch (error) {
    toast.error(error.message || 'Could not open n8n');
  }
};

// Events modal: choose push (n8n log streaming, licensed) or poll (Community) per instance.
window.__instRename = async (id, currentName) => {
  const body = document.createElement('div');
  body.innerHTML = `
    <label style="display:block;font-size:12px;color:var(--text-secondary);margin-bottom:6px">Instance name</label>
    <input type="text" id="inst-rename-input" class="input" style="width:100%" maxlength="120">
  `;
  body.querySelector('#inst-rename-input').value = currentName;
  setTimeout(() => body.querySelector('#inst-rename-input')?.select(), 0);
  const confirmed = await openModal({
    title: 'Rename instance',
    body,
    confirmLabel: 'Rename',
    cancelLabel: 'Cancel',
  });
  if (!confirmed) return;
  const name = body.querySelector('#inst-rename-input').value.trim();
  if (!name || name === currentName) return;
  try {
    await patch(`/api/n8n/instances/${id}`, { name });
    toast.success(`Renamed to "${name}"`);
    loadInstances();
    if (window.__refreshInstances) window.__refreshInstances();
  } catch (e) { toast.error(e.message); }
};

window.__instRotateKey = async (id, name) => {
  const body = document.createElement('div');
  body.innerHTML = `
    <p style="font-size:12px;color:var(--text-secondary);margin:0 0 10px">
      Create a new API key in n8n (<strong>Settings &gt; n8n API</strong>) and paste it below.
      The new key is tested against the instance before anything is saved; the old key
      stays valid in n8n until you revoke it there.
    </p>
    <label style="display:block;font-size:12px;color:var(--text-secondary);margin-bottom:6px">New API key</label>
    <input type="password" id="inst-rotate-input" class="input" style="width:100%" autocomplete="off" spellcheck="false">
  `;
  setTimeout(() => body.querySelector('#inst-rotate-input')?.focus(), 0);
  const confirmed = await openModal({
    title: `Rotate API key: ${name}`,
    body,
    confirmLabel: 'Test & Save',
    cancelLabel: 'Cancel',
  });
  if (!confirmed) return;
  const apiKey = body.querySelector('#inst-rotate-input').value.trim();
  if (!apiKey) { toast.error('No key entered; nothing changed.'); return; }
  try {
    await post(`/api/n8n/instances/${id}/rotate-key`, { api_key: apiKey });
    toast.success(`API key rotated for "${name}"`);
    loadInstances();
  } catch (e) {
    toast.error(e.message || 'Rotation failed; the stored key was not changed.');
  }
};

window.__instMintKey = async (id, name) => {
  if (!confirm(`Mint a new scoped API key for "${name}" and use it from now on? The current key stays valid in n8n until you delete it there.`)) return;
  try {
    const r = await post(`/api/n8n/instances/${id}/api-key/mint`, {});
    toast.success(`Key ${r.key_hint} minted with ${r.scopes} scopes` + (r.skipped.length ? ` (${r.skipped.length} not offered by this n8n)` : ''));
    loadInstances();
  } catch (e) {
    toast.error(e.message || 'Mint failed.');
  }
};

window.__instRefreshCaps = async (id, name) => {
  try {
    const r = await post(`/api/n8n/instances/${id}/capabilities/refresh`, {});
    const caps = r.capabilities || {};
    toast.success(`${caps.licensed ? 'Enterprise' : 'Community'} capabilities recorded for "${name}"`);
    loadInstances();
  } catch (e) {
    toast.error(e.message || 'Capability probe failed.');
  }
};

window.__instIdentity = async (id, name, color) => {
  const existing = document.getElementById('identity-modal');
  if (existing) existing.remove();
  const modal = document.createElement('div');
  modal.id = 'identity-modal';
  modal.className = 'modal';
  modal.onclick = (e) => { if (e.target === modal) modal.remove(); };
  modal.innerHTML = `
    <div class="modal-content" style="max-width:640px">
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:12px">
        <h2 style="margin:0;display:flex;align-items:center;gap:8px">
          <span class="instance-dot" style="background:${attr(color || 'var(--accent)')}"></span>
          ${esc(name)} &ndash; Identity
        </h2>
        <button class="btn btn-sm btn-ghost" onclick="this.closest('.modal').remove()" style="font-size:18px">&times;</button>
      </div>
      <p id="idn-status" style="font-size:12px;color:var(--text-dim)">Reading SSO settings…</p>
      <div id="idn-body" style="display:none">
        <div id="idn-urls" style="font-size:12px;margin-bottom:10px"></div>
        <form id="idn-oidc" style="border-top:1px solid var(--border-dim);padding-top:10px">
          <div style="font-weight:500;font-size:13px;margin-bottom:6px">OIDC (Cloudflare Access for SaaS, Entra, Okta, ...)</div>
          <label>Discovery endpoint <input id="idn-discovery" type="url" placeholder="https://<team>.cloudflareaccess.com/cdn-cgi/access/sso/oidc/<app>/.well-known/openid-configuration" required></label>
          <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-top:8px">
            <label>Client ID <input id="idn-client" required></label>
            <label>Client secret <input id="idn-secret" placeholder="$OIDC_CLIENT_SECRET or paste (blank keeps stored)" autocomplete="off"></label>
            <label>Prompt <select id="idn-prompt"><option value="select_account">select_account</option><option value="login">login</option><option value="consent">consent</option><option value="none">none</option></select></label>
            <label>Extra scopes <input id="idn-scopes" placeholder="groups profile"></label>
          </div>
          <label style="display:block;margin-top:8px"><input type="checkbox" id="idn-logout"> RP-initiated logout</label>
          <label style="display:block;margin-top:4px"><input type="checkbox" id="idn-oidc-on"> <b>Enable OIDC login</b> <small style="color:var(--text-dim)">Users still keep email/password until you enforce SSO in n8n.</small></label>
          <div style="display:flex;gap:8px;margin-top:8px"><button type="submit" class="btn btn-primary">Save OIDC</button></div>
          <p id="idn-oidc-result" style="margin-top:6px;font-size:12px"></p>
        </form>
        <form id="idn-saml" style="border-top:1px solid var(--border-dim);padding-top:10px;margin-top:12px">
          <div style="font-weight:500;font-size:13px;margin-bottom:6px">SAML</div>
          <label>IdP metadata URL <input id="idn-saml-url" type="url" placeholder="https://idp.example.com/metadata.xml"></label>
          <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-top:8px">
            <label>Login button label <input id="idn-saml-label" placeholder="Sign in with SSO"></label>
            <label style="align-self:end"><input type="checkbox" id="idn-saml-on"> <b>Enable SAML login</b></label>
          </div>
          <div style="display:flex;gap:8px;margin-top:8px">
            <button type="submit" class="btn btn-primary">Save SAML</button>
            <button type="button" class="btn" id="idn-saml-test">Test</button>
          </div>
          <p id="idn-saml-result" style="margin-top:6px;font-size:12px"></p>
        </form>
        <div style="border-top:1px solid var(--border-dim);padding-top:10px;margin-top:12px">
          <div style="font-weight:500;font-size:13px;margin-bottom:6px">MFA</div>
          <label><input type="checkbox" id="idn-mfa"> <b>Enforce MFA for every user</b> <small id="idn-mfa-note" style="color:var(--text-dim)"></small></label>
          <div style="margin-top:8px"><button type="button" class="btn" id="idn-mfa-save">Save MFA</button></div>
          <p id="idn-mfa-result" style="margin-top:6px;font-size:12px"></p>
        </div>
      </div>
    </div>`;
  document.body.appendChild(modal);
  const q = (sel) => modal.querySelector(sel);
  const status = q('#idn-status');
  let data;
  try { data = await get(`/api/n8n/identity/instances/${id}`); }
  catch (e) { status.textContent = `Could not read identity settings: ${e.message}`; return; }
  if (!data.available) { status.textContent = `Not available: ${data.reason || ''}`; return; }
  status.innerHTML = `OIDC <b>${data.oidc && data.oidc.loginEnabled ? 'on' : 'off'}</b> &middot; SAML <b>${data.saml && data.saml.loginEnabled ? 'on' : 'off'}</b> &middot; MFA ${data.mfa.enforced ? '<b>enforced</b>' : 'optional'}${data.managed_by_env ? ' &middot; <span class="pill pill-warning" style="font-size:9px">managed by env</span>' : ''}`;
  q('#idn-body').style.display = '';
  q('#idn-urls').innerHTML = `Give the IdP this callback URL: <code>${esc(data.urls.callback || '')}</code><br>Login URL: <code>${esc(data.urls.login || '')}</code>`;
  const o = data.oidc || {};
  q('#idn-discovery').value = o.discoveryEndpoint && !o.discoveryEndpoint.includes('not-set') ? o.discoveryEndpoint : '';
  q('#idn-client').value = o.clientId || '';
  q('#idn-secret').placeholder = o.has_secret ? 'stored (blank keeps it) or $REF' : '$OIDC_CLIENT_SECRET or paste';
  q('#idn-prompt').value = o.prompt || 'select_account';
  q('#idn-scopes').value = o.additionalScopes || '';
  q('#idn-logout').checked = !!o.rpInitiatedLogoutEnabled;
  q('#idn-oidc-on').checked = !!o.loginEnabled;
  const sm = data.saml || {};
  q('#idn-saml-url').value = sm.metadataUrl || '';
  q('#idn-saml-label').value = sm.loginLabel || '';
  q('#idn-saml-on').checked = !!sm.loginEnabled;
  q('#idn-mfa').checked = !!data.mfa.enforced;
  q('#idn-mfa-note').textContent = data.mfa.enabled ? '' : 'MFA is disabled on this instance (N8N_MFA_ENABLED); enforcement needs it on.';
  const show = (sel, msg, ok) => { const el = q(sel); el.textContent = msg; el.style.color = ok ? 'var(--success)' : 'var(--error)'; };
  q('#idn-oidc').addEventListener('submit', async (e) => {
    e.preventDefault();
    const body = {
      clientId: q('#idn-client').value.trim(), clientSecret: q('#idn-secret').value.trim() || null,
      discoveryEndpoint: q('#idn-discovery').value.trim(), loginEnabled: q('#idn-oidc-on').checked,
      prompt: q('#idn-prompt').value, additionalScopes: q('#idn-scopes').value.trim(), rpInitiatedLogoutEnabled: q('#idn-logout').checked,
    };
    if (body.loginEnabled && !confirm(`Enable OIDC login on ${name}? Make sure the IdP app is live and your own account can sign in through it, or keep an owner password handy.`)) return;
    show('#idn-oidc-result', 'Saving…', true);
    try { const r = await put(`/api/n8n/identity/instances/${id}/oidc`, body); show('#idn-oidc-result', `Saved. OIDC login ${r.oidc.loginEnabled ? 'enabled' : 'disabled'}.`, true); q('#idn-secret').value = ''; }
    catch (err) { show('#idn-oidc-result', err.message, false); }
  });
  q('#idn-saml').addEventListener('submit', async (e) => {
    e.preventDefault();
    const body = { metadataUrl: q('#idn-saml-url').value.trim() || null, loginLabel: q('#idn-saml-label').value.trim(), loginEnabled: q('#idn-saml-on').checked };
    if (body.loginEnabled && !confirm(`Enable SAML login on ${name}?`)) return;
    show('#idn-saml-result', 'Saving…', true);
    try { const r = await put(`/api/n8n/identity/instances/${id}/saml`, body); show('#idn-saml-result', `Saved. SAML login ${r.saml.loginEnabled ? 'enabled' : 'disabled'}.`, true); }
    catch (err) { show('#idn-saml-result', err.message, false); }
  });
  q('#idn-saml-test').addEventListener('click', async () => {
    try { const r = await post(`/api/n8n/identity/instances/${id}/saml/test`, {}); show('#idn-saml-result', `IdP redirect: ${typeof r.redirect === 'string' ? r.redirect : JSON.stringify(r.redirect)}`, true); }
    catch (err) { show('#idn-saml-result', err.message, false); }
  });
  q('#idn-mfa-save').addEventListener('click', async () => {
    const enforced = q('#idn-mfa').checked;
    if (enforced && !confirm(`Enforce MFA for every user on ${name}? Users without MFA will be asked to set it up at next login.`)) return;
    try { await put(`/api/n8n/identity/instances/${id}/mfa`, { enforced }); show('#idn-mfa-result', enforced ? 'MFA enforced.' : 'MFA optional.', true); }
    catch (err) { show('#idn-mfa-result', err.message, false); }
  });
};

window.__instVault = async (id, name, color) => {
  const existing = document.getElementById('vault-modal');
  if (existing) existing.remove();
  const modal = document.createElement('div');
  modal.id = 'vault-modal';
  modal.className = 'modal';
  modal.onclick = (e) => { if (e.target === modal) modal.remove(); };
  modal.innerHTML = `
    <div class="modal-content" style="max-width:640px">
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:12px">
        <h2 style="margin:0;display:flex;align-items:center;gap:8px">
          <span class="instance-dot" style="background:${attr(color || 'var(--accent)')}"></span>
          ${esc(name)} &ndash; External Secrets
        </h2>
        <button class="btn btn-sm btn-ghost" onclick="this.closest('.modal').remove()" style="font-size:18px">&times;</button>
      </div>
      <p id="vault-status" style="font-size:12px;color:var(--text-dim)">Reading provider connections…</p>
      <div id="vault-list"></div>
      <form id="vault-form" style="display:none;margin-top:12px;border-top:1px solid var(--border-dim);padding-top:10px">
        <div style="font-weight:500;font-size:13px;margin-bottom:6px">Add a connection</div>
        <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px">
          <label>Name <input id="vault-name" placeholder="infisical" required pattern="[A-Za-z0-9_-]+"></label>
          <label>Provider <select id="vault-type"></select></label>
        </div>
        <div id="vault-fields" style="display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-top:8px"></div>
        <small style="display:block;color:var(--text-dim);margin-top:6px">Secret fields take a <code>$NAME</code> reference into the AGD secrets store; AGD never stores provider settings itself.</small>
        <div style="display:flex;gap:8px;margin-top:10px">
          <button type="submit" class="btn btn-primary">Create, test and reload</button>
          <button type="button" class="btn" onclick="this.closest('.modal').remove()">Close</button>
        </div>
        <p id="vault-result" style="margin-top:8px;font-size:12px"></p>
      </form>
    </div>`;
  document.body.appendChild(modal);
  const status = modal.querySelector('#vault-status');
  const list = modal.querySelector('#vault-list');
  const form = modal.querySelector('#vault-form');
  let data;
  const load = async () => {
    data = await get(`/api/n8n/secret-providers/instances/${id}`);
    if (!data.available) {
      status.textContent = `Not available: ${data.reason || ''}`;
      list.innerHTML = '';
      form.style.display = 'none';
      return;
    }
    status.textContent = data.connections.length ? `${data.connections.length} connection(s)` : 'No provider connections yet.';
    list.innerHTML = data.connections.length ? `<div class="table-wrap"><table>
      <thead><tr><th>Name</th><th>Type</th><th>State</th><th>Secrets</th><th></th></tr></thead>
      <tbody>${data.connections.map(c => `<tr>
        <td style="font-family:var(--font-mono);font-size:12px">${esc(c.name)}</td>
        <td>${esc(c.type)}</td>
        <td><span class="pill ${c.state === 'connected' ? 'pill-success' : 'pill-warning'}" style="font-size:9px">${esc(c.state || 'unknown')}</span></td>
        <td>${c.secretsCount ?? ''}</td>
        <td style="white-space:nowrap">
          <button class="btn btn-sm btn-ghost" data-act="test" data-name="${attr(c.name)}">Test</button>
          <button class="btn btn-sm btn-ghost" data-act="reload" data-name="${attr(c.name)}">Reload</button>
          <button class="btn btn-sm btn-ghost btn-danger" data-act="delete" data-name="${attr(c.name)}">Delete</button>
        </td></tr>`).join('')}</tbody></table></div>` : '';
    form.style.display = '';
    const typeSel = modal.querySelector('#vault-type');
    typeSel.innerHTML = data.types.map(t => `<option value="${attr(t.type)}">${esc(t.displayName)}</option>`).join('');
    renderFields();
  };
  const renderFields = () => {
    const t = (data.types || []).find(x => x.type === modal.querySelector('#vault-type').value);
    const fields = modal.querySelector('#vault-fields');
    fields.innerHTML = (t ? t.properties : []).map(p => {
      if (p.options && p.options.length) {
        return `<label>${esc(p.displayName)} <select data-field="${attr(p.name)}">${p.options.map(o => `<option value="${attr(o)}"${o === p.default ? ' selected' : ''}>${esc(o)}</option>`).join('')}</select></label>`;
      }
      const ph = p.secret ? '$SECRET_NAME' : (p.default != null ? String(p.default) : '');
      return `<label>${esc(p.displayName)}${p.secret ? ' (secret)' : ''} <input data-field="${attr(p.name)}" placeholder="${attr(ph)}" ${p.required ? 'required' : ''} ${p.secret ? 'autocomplete="off"' : ''}></label>`;
    }).join('');
  };
  modal.querySelector('#vault-type').addEventListener('change', renderFields);
  list.addEventListener('click', async (e) => {
    const btn = e.target.closest('button[data-act]');
    if (!btn) return;
    const cname = btn.dataset.name;
    try {
      if (btn.dataset.act === 'delete') {
        if (!confirm(`Delete provider connection "${cname}" on ${name}? Credentials referencing its secrets will stop resolving.`)) return;
        await del(`/api/n8n/secret-providers/instances/${id}/${encodeURIComponent(cname)}`);
        toast.success(`Deleted ${cname}`);
      } else if (btn.dataset.act === 'test') {
        const r = await post(`/api/n8n/secret-providers/instances/${id}/${encodeURIComponent(cname)}/test`, {});
        r.success ? toast.success(`${cname}: ${r.state || 'ok'}`) : toast.error(`${cname}: ${r.error || r.state || 'test failed'}`);
      } else {
        const r = await post(`/api/n8n/secret-providers/instances/${id}/${encodeURIComponent(cname)}/reload`, {});
        toast.success(`${cname} reloaded${r.secretsCount != null ? ` (${r.secretsCount} secrets)` : ''}`);
      }
      await load();
    } catch (err) { toast.error(err.message); }
  });
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const result = modal.querySelector('#vault-result');
    const settings = {};
    modal.querySelectorAll('#vault-fields [data-field]').forEach(el => { if (el.value !== '') settings[el.dataset.field] = el.value; });
    const body = { name: modal.querySelector('#vault-name').value.trim(), type: modal.querySelector('#vault-type').value, settings, is_global: true, project_ids: [] };
    result.textContent = 'Creating…';
    result.style.color = '';
    try {
      const r = await post(`/api/n8n/secret-providers/instances/${id}`, body);
      result.textContent = r.test.success ? `Connected: ${r.connection.secretsCount ?? '?'} secrets` : `Created but the test failed: ${r.test.error || r.test.state}`;
      result.style.color = r.test.success ? 'var(--success)' : 'var(--error)';
      modal.querySelectorAll('#vault-fields [data-field]').forEach(el => { el.value = ''; });
      await load();
    } catch (err) {
      result.textContent = err.message;
      result.style.color = 'var(--error)';
    }
  });
  try { await load(); } catch (err) { status.textContent = `Could not read provider connections: ${err.message}`; }
};

window.__instEvents = async (id, name, color) => {
  const existing = document.getElementById('events-modal');
  if (existing) existing.remove();
  const modal = document.createElement('div');
  modal.id = 'events-modal';
  modal.className = 'modal';
  modal.onclick = (e) => { if (e.target === modal) modal.remove(); };
  modal.innerHTML = `
    <div class="modal-content" style="max-width:560px">
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:12px">
        <h2 style="margin:0;display:flex;align-items:center;gap:8px">
          <span class="instance-dot" style="background:${attr(color || 'var(--accent)')}"></span>
          ${esc(name)} &ndash; Events
        </h2>
        <button class="btn btn-sm btn-ghost" onclick="this.closest('.modal').remove()" style="font-size:18px">&times;</button>
      </div>
      <p id="ev-status" style="font-size:12px;color:var(--text-dim)">Checking what this instance supports…</p>
      <form id="ev-form" style="display:none">
        <label style="display:block;margin:8px 0">
          <input type="radio" name="ev-source" value="poll"> <b>Poll executions</b>
          <small style="display:block;color:var(--text-dim);margin-left:20px">Works on every n8n edition. Failures are discovered when AGD syncs executions or when the global error handler posts.</small>
        </label>
        <label style="display:block;margin:8px 0">
          <input type="radio" name="ev-source" value="push" id="ev-push"> <b>Push via log streaming</b>
          <small id="ev-push-note" style="display:block;color:var(--text-dim);margin-left:20px">n8n streams workflow and audit events to AGD as they happen. Needs a licensed instance and a key minted after licensing.</small>
        </label>
        <div id="ev-push-opts" style="display:none;margin:8px 0 8px 20px">
          <label>Callback URL (how n8n reaches this AGD)
            <input type="url" id="ev-callback" placeholder="http://agd-host:3000">
          </label>
          <div style="margin-top:8px;font-size:12px">Event groups</div>
          <div id="ev-groups" style="display:flex;gap:10px;flex-wrap:wrap;margin-top:4px"></div>
        </div>
        <div style="display:flex;gap:8px;margin-top:12px">
          <button type="submit" class="btn btn-primary">Save</button>
          <button type="button" class="btn" onclick="this.closest('.modal').remove()">Cancel</button>
        </div>
        <p id="ev-result" style="margin-top:8px;font-size:12px"></p>
      </form>
    </div>`;
  document.body.appendChild(modal);

  let src;
  try {
    src = await get(`/api/n8n/events/instances/${id}/source`);
  } catch (e) {
    modal.querySelector('#ev-status').textContent = `Could not read event source: ${e.message}`;
    return;
  }
  const form = modal.querySelector('#ev-form');
  const status = modal.querySelector('#ev-status');
  const last = src.last_event_at ? `last event ${esc(src.last_event_at)} UTC, ${src.count_24h} in 24h (${src.failed_24h} failed)` : 'no events received yet';
  status.innerHTML = `Current: <b>${esc(src.event_source)}</b> &middot; ${last}`;
  form.style.display = '';
  form.querySelector(`input[name="ev-source"][value="${src.event_source}"]`).checked = true;
  const pushRadio = modal.querySelector('#ev-push');
  if (!src.push_available) {
    pushRadio.disabled = true;
    modal.querySelector('#ev-push-note').innerHTML = `Not available: ${esc(src.push_reason || 'log streaming unavailable')}`;
  }
  modal.querySelector('#ev-callback').value = src.callback_url || src.default_callback_url || window.location.origin;
  const groupsEl = modal.querySelector('#ev-groups');
  (src.available_groups || []).forEach(g => {
    const on = (src.groups || []).includes(g);
    groupsEl.insertAdjacentHTML('beforeend', `<label style="font-size:12px"><input type="checkbox" value="${attr(g)}" ${on ? 'checked' : ''}> ${esc(g.replace('n8n.', ''))}</label>`);
  });
  const opts = modal.querySelector('#ev-push-opts');
  const syncOpts = () => { opts.style.display = pushRadio.checked ? '' : 'none'; };
  form.querySelectorAll('input[name="ev-source"]').forEach(r => r.addEventListener('change', syncOpts));
  syncOpts();

  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const result = modal.querySelector('#ev-result');
    const body = { event_source: pushRadio.checked ? 'push' : 'poll' };
    if (body.event_source === 'push') {
      body.callback_url = modal.querySelector('#ev-callback').value.trim();
      body.groups = [...groupsEl.querySelectorAll('input:checked')].map(i => i.value);
    }
    result.textContent = 'Saving…';
    try {
      const r = await put(`/api/n8n/events/instances/${id}/source`, body);
      toast.success(body.event_source === 'push' ? `Push enabled: n8n destination ${r.destination_id}` : 'Back to polling');
      modal.remove();
      loadInstances();
    } catch (err) {
      result.textContent = err.message;
      result.style.color = 'var(--error)';
    }
  });
};

// Credentials modal for an instance
window.__instCredentials = (id, name, url, color) => {
  const existing = document.getElementById('cred-modal');
  if (existing) existing.remove();

  const modal = document.createElement('div');
  modal.id = 'cred-modal';
  modal.className = 'modal';
  modal.onclick = (e) => { if (e.target === modal) modal.remove(); };
  modal.innerHTML = `
    <div class="modal-content" style="max-width:520px">
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:16px">
        <h2 style="margin:0;display:flex;align-items:center;gap:8px">
          <span class="instance-dot" style="background:${attr(color || 'var(--accent)')}"></span>
          ${esc(name)} &ndash; Credentials
        </h2>
        <button class="btn btn-sm btn-ghost" onclick="this.closest('.modal').remove()" style="font-size:18px">&times;</button>
      </div>
      <form id="cred-form">
        <label>
          Instance Name
          <input type="text" id="cred-name" value="${attr(name)}">
        </label>
        <label>
          n8n URL
          <input type="url" id="cred-url" value="${attr(url)}">
        </label>
        <div style="margin-top:10px;margin-bottom:8px">
          <div id="cred-key-field"></div>
          <small style="display:block;margin-top:4px;color:var(--text-dim)">Leave blank to keep the existing key. Paste a raw key (it will be saved to the secrets store) or pick an existing <code>$SECRET_NAME</code>.</small>
        </div>
        <label>
          Color
          <div id="cred-color-picker" style="display:flex;gap:6px;margin-top:6px"></div>
          <input type="hidden" id="cred-color" value="${attr(color || '#FF91AC')}">
        </label>
        <div style="display:flex;gap:8px">
          <button type="submit" class="btn btn-primary">Save</button>
          <button type="button" class="btn" onclick="this.closest('.modal').remove()">Cancel</button>
          <button type="button" class="btn" id="cred-test-btn">Test connection</button>
        </div>
        <p id="cred-status" style="margin-top:8px;font-size:12px"></p>
      </form>
    </div>
  `;
  document.body.appendChild(modal);

  // Credential field (SecretField)
  const credField = secretField({
    container: modal.querySelector('#cred-key-field'),
    label: 'API Key',
    prefix: 'N8N_KEY',
    context: name,
    initialValue: '',
    placeholder: 'Enter new key to update, or leave blank to keep current',
  });

  // Color picker
  const picker = document.getElementById('cred-color-picker');
  COLORS.forEach(c => {
    const s = document.createElement('div');
    s.style.cssText = `width:24px;height:24px;border-radius:6px;background:${c};cursor:pointer;border:2px solid ${c === (color || '#FF91AC') ? 'var(--text-primary)' : 'transparent'};transition:border-color 0.15s`;
    s.addEventListener('click', () => {
      document.getElementById('cred-color').value = c;
      picker.querySelectorAll('div').forEach(d => d.style.borderColor = 'transparent');
      s.style.borderColor = 'var(--text-primary)';
    });
    picker.appendChild(s);
  });

  document.getElementById('cred-name').addEventListener('input', (e) => {
    credField.setContext(e.target.value.trim());
  });

  document.getElementById('cred-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    let api_key = credField.getValue();
    const newName = document.getElementById('cred-name').value.trim();

    // Promote raw key to secrets store if provided.
    if (api_key && !api_key.startsWith('$')) {
      try {
        const r = await post('/api/admin/secrets/promote', {
          value: api_key,
          prefix: 'N8N_KEY',
          context: newName,
        });
        if (r && r.ref) {
          api_key = r.ref;
          invalidateRefsCache();
        }
      } catch (err) {
        toast.error(`Could not save key to secrets: ${err.message}`);
        return;
      }
    }

    const updates = {
      name: newName,
      url: document.getElementById('cred-url').value.trim(),
      api_key,
      color: document.getElementById('cred-color').value,
    };
    try {
      const resp = await apiFetch(`/api/n8n/instances/${id}`, {
        method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(updates)
      });
      if (!resp.ok) throw new Error('Update failed');
      toast.success(`Updated "${updates.name}"`);
      modal.remove();
      loadInstances();
      if (window.__refreshInstances) window.__refreshInstances();
    } catch (err) { toast.error(err.message); }
  });

  document.getElementById('cred-test-btn').addEventListener('click', async () => {
    const statusEl = document.getElementById('cred-status');
    statusEl.textContent = 'Testing…';
    statusEl.style.color = 'var(--text-secondary)';
    try {
      const result = await get('/api/n8n/test');
      statusEl.textContent = result.connected ? 'Connection successful!' : 'Connection failed';
      statusEl.style.color = result.connected ? 'var(--success)' : 'var(--error)';
    } catch (e) {
      statusEl.textContent = 'Connection failed: ' + e.message;
      statusEl.style.color = 'var(--error)';
    }
  });
};

// ── MCP Servers ─────────────────────────────────────────────────────────────

async function renderMCP(el) {
  el.innerHTML = `
    <div class="card" style="margin-bottom:16px">
      <div class="card-header">
        <span class="card-title">MCP Servers</span>
        <button class="btn btn-sm btn-primary" id="add-mcp-btn">+ Add server</button>
      </div>
      <p style="font-size:12px;color:var(--text-secondary);margin-bottom:12px">
        Connect MCP servers to give the AI assistant access to external tools — databases, APIs, knowledge bases, and more.
        Assign servers to specific n8n instances or make them available globally.
      </p>
      <div id="mcp-list"><div class="spinner"></div></div>
    </div>

    <div class="card hidden" id="add-mcp-card">
      <div class="card-header">
        <span class="card-title">Add MCP Server</span>
        <button class="btn btn-sm btn-ghost" onclick="document.getElementById('add-mcp-card').classList.add('hidden')">&times;</button>
      </div>
      <form id="add-mcp-form" style="max-width:500px">
        <label>
          Name
          <input type="text" id="mcp-name" placeholder="e.g. Qdrant Knowledge Base" required>
        </label>
        <label>
          Server URL
          <input type="text" id="mcp-url" placeholder="http://localhost:8091 or $VAR" required>
          <small>The MCP server's HTTP endpoint</small>
        </label>
        <div style="margin-top:10px;margin-bottom:10px">
          <div id="mcp-token-field"></div>
          <small style="display:block;margin-top:4px;color:var(--text-dim)">Optional. Bearer token saved to the secrets store.</small>
        </div>
        <label>
          Description <span style="font-size:11px;color:var(--text-dim)">(optional)</span>
          <input type="text" id="mcp-desc" placeholder="What tools does this server provide?">
        </label>
        <label>
          Available to instances
          <div id="mcp-instances" style="margin-top:4px"></div>
          <small>Leave unchecked for all instances</small>
        </label>
        <button type="submit" class="btn btn-primary">Add &amp; test connection</button>
      </form>
    </div>

    <!-- All Tools -->
    <div class="card">
      <div class="card-header">
        <span class="card-title">Available tools</span>
        <span class="card-subtitle" id="tools-count"></span>
      </div>
      <div id="all-tools-list"><div class="spinner"></div></div>
    </div>
  `;

  let mcpTokenField = null;
  document.getElementById('add-mcp-btn').addEventListener('click', async () => {
    document.getElementById('add-mcp-card').classList.remove('hidden');
    // Mount SecretField for the auth token.
    const tokenContainer = document.getElementById('mcp-token-field');
    if (tokenContainer) {
      if (mcpTokenField) mcpTokenField.destroy();
      mcpTokenField = secretField({
        container: tokenContainer,
        label: 'Auth Token (optional)',
        prefix: 'MCP_TOKEN',
        context: document.getElementById('mcp-name')?.value.trim() || '',
        initialValue: '',
        placeholder: 'Bearer token',
      });
      // Live-update context as the server name is typed.
      const nameEl = document.getElementById('mcp-name');
      if (nameEl) {
        nameEl.addEventListener('input', () => {
          mcpTokenField && mcpTokenField.setContext(nameEl.value.trim());
        });
      }
    }
    // Load instances for checkboxes
    try {
      const data = await get('/api/n8n/instances');
      document.getElementById('mcp-instances').innerHTML = (data.instances || []).map(inst =>
        `<label style="display:flex;align-items:center;gap:6px;margin:2px 0;font-size:12px;cursor:pointer">
          <input type="checkbox" class="mcp-inst-check" value="${inst.id}">
          <span class="instance-dot" style="background:${attr(inst.color || 'var(--accent)')}"></span> ${esc(inst.name)}
        </label>`
      ).join('') || '<span style="font-size:11px;color:var(--text-dim)">No instances configured</span>';
    } catch { /* ignore */ }
  });

  document.getElementById('add-mcp-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const instances = [...document.querySelectorAll('.mcp-inst-check:checked')].map(c => c.value);
    const name = document.getElementById('mcp-name').value.trim();
    let token = mcpTokenField ? mcpTokenField.getValue() : '';

    // Promote raw token to secrets store.
    if (token && !token.startsWith('$')) {
      try {
        const r = await post('/api/admin/secrets/promote', {
          value: token,
          prefix: 'MCP_TOKEN',
          context: name,
        });
        if (r && r.ref) {
          token = r.ref;
          invalidateRefsCache();
        }
      } catch (err) {
        toast.error(`Could not save token to secrets: ${err.message}. Storing inline.`);
      }
    }

    try {
      const result = await post('/api/mcp/servers', {
        name,
        url: document.getElementById('mcp-url').value.trim(),
        token,
        description: document.getElementById('mcp-desc').value.trim(),
        instances,
      });
      toast.success(`Connected! ${result.tools_count} tools discovered.`);
      document.getElementById('add-mcp-card').classList.add('hidden');
      document.getElementById('add-mcp-form').reset();
      if (mcpTokenField) { mcpTokenField.destroy(); mcpTokenField = null; }
      loadMCPList();
      loadAllTools();
    } catch (e) { toast.error(e.message); }
  });

  loadMCPList();
  loadAllTools();
}

async function loadMCPList() {
  const el = document.getElementById('mcp-list');
  if (!el) return;
  try {
    const data = await get('/api/mcp/servers');
    const servers = data.servers || [];
    if (!servers.length) {
      el.innerHTML = '<div class="empty-state"><p>No MCP servers connected. Add one to extend the AI assistant.</p></div>';
      return;
    }
    el.innerHTML = `<div class="table-wrap"><table>
      <thead><tr><th>Name</th><th>URL</th><th>Auth</th><th>Instances</th><th></th></tr></thead>
      <tbody>${servers.map(s => `
        <tr>
          <td style="font-weight:500">${esc(s.name)}</td>
          <td style="font-family:var(--font-mono);font-size:11px">${esc(s.url)}</td>
          <td><span class="pill pill-${s.token_hint ? 'success' : 'neutral'}" style="font-size:10px">${s.token_hint || 'none'}</span></td>
          <td style="font-size:11px">${s.instances.length ? s.instances.length + ' assigned' : '<span style="color:var(--text-dim)">all</span>'}</td>
          <td style="white-space:nowrap">
            <button class="btn btn-sm btn-ghost" onclick="window.__testMCP('${jsStr(s.id)}')">Test</button>
            <button class="btn btn-sm btn-ghost" onclick="window.__mcpTools('${jsStr(s.id)}','${jsStr(s.name)}')">Tools</button>
            <button class="btn btn-sm btn-ghost btn-danger" onclick="window.__removeMCP('${jsStr(s.id)}','${jsStr(s.name)}')">Remove</button>
          </td>
        </tr>
      `).join('')}</tbody>
    </table></div>`;
  } catch { el.innerHTML = '<div class="empty-state"><p>Failed to load</p></div>'; }
}

async function loadAllTools() {
  const el = document.getElementById('all-tools-list');
  const countEl = document.getElementById('tools-count');
  if (!el) return;
  try {
    const data = await get('/api/mcp/tools');
    if (countEl) countEl.textContent = `${data.builtin_count} built-in + ${data.mcp_count} MCP`;
    const tools = data.tools || [];
    if (!tools.length) {
      el.innerHTML = '<div class="empty-state"><p>No tools available</p></div>';
      return;
    }
    el.innerHTML = tools.map(t => `
      <div style="display:flex;align-items:flex-start;gap:8px;padding:5px 0;border-bottom:1px solid var(--border-dim);font-size:12px;overflow:hidden">
        <span class="pill pill-${t.source === 'built-in' ? 'info' : 'success'}" style="font-size:9px;flex-shrink:0">${t.source !== 'built-in' ? 'MCP' : (t.name.startsWith('workspace_') ? 'harness' : 'n8n')}</span>
        <code style="font-size:11px;flex-shrink:0;max-width:180px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(t.name)}</code>
        <span style="color:var(--text-secondary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0">${esc(t.description)}</span>
      </div>
    `).join('');
  } catch { el.innerHTML = ''; }
}

window.__testMCP = async (id) => {
  try {
    const result = await post(`/api/mcp/servers/${id}/test`);
    if (result.connected) toast.success(`Connected! ${result.tools_count} tools, protocol: ${result.protocol}`);
    else toast.error(result.error || 'Failed');
  } catch (e) { toast.error(e.message); }
};

window.__mcpTools = async (id, name) => {
  try {
    const data = await get(`/api/mcp/servers/${id}/tools`);
    const tools = data.tools || [];
    alert(`${name} — ${tools.length} tools:\n\n${tools.map(t => `• ${t.name}`).join('\n')}`);
  } catch (e) { toast.error(e.message); }
};

window.__removeMCP = async (id, name) => {
  if (!confirm(`Remove MCP server "${name}"?`)) return;
  try {
    await del(`/api/mcp/servers/${id}`);
    toast.success('Removed');
    loadMCPList();
    loadAllTools();
  } catch (e) { toast.error(e.message); }
};

// ── Secrets Store ───────────────────────────────────────────────────────────

const _STAB_ACTIVE = 'background:var(--bg-input);color:var(--text-primary);border-bottom:2px solid var(--accent)';
const _STAB_IDLE   = 'background:transparent;color:var(--text-secondary);border-bottom:2px solid transparent';
let _sInfStatus = null;
let _sInfEnv = '';
let _sInfPath = '';

async function renderSecrets(el) {
  el.innerHTML = `
    <div style="display:flex;gap:0;border-bottom:1px solid var(--border-dim);margin-bottom:20px">
      <button class="stab-btn" data-tab="local"
              style="padding:8px 18px;border:none;cursor:pointer;font-size:13px;transition:color .15s;${_STAB_ACTIVE}">
        Local Store
      </button>
      <button class="stab-btn" data-tab="infisical"
              style="padding:8px 18px;border:none;cursor:pointer;font-size:13px;transition:color .15s;${_STAB_IDLE}">
        Infisical
      </button>
    </div>

    <!-- Local Store tab -->
    <div id="stab-local">
      <div class="grid-2">
        <div class="card">
          <div class="card-header">
            <span class="card-title">Stored secrets</span>
          </div>
          <p style="font-size:12px;color:var(--text-secondary);margin-bottom:12px">
            Store API keys and tokens securely. Reference them in instance settings using <code>$SECRET_NAME</code>.
            Values are encrypted at rest.
          </p>
          <div id="secrets-list"><div class="spinner"></div></div>
        </div>

        <div class="card">
          <div class="card-header">
            <span class="card-title">Add secret</span>
          </div>
          <form id="add-secret-form">
            <label>
              Name
              <input type="text" id="secret-name" placeholder="e.g. N8N_PROD_KEY" required pattern="[A-Za-z_][A-Za-z0-9_]*" title="Letters, numbers, underscores. No spaces.">
              <small>This becomes the <code>$NAME</code> you reference in instance API Key fields</small>
            </label>
            <label>
              Value
              <input type="password" id="secret-value" placeholder="Paste your API key or token" required>
            </label>
            <button type="submit" class="btn btn-primary">Save secret</button>
          </form>
        </div>
      </div>
    </div>

    <!-- Infisical tab -->
    <div id="stab-infisical" hidden>
      <div id="sinf-status-bar" style="margin-bottom:12px"></div>

      <div id="sinf-controls" style="display:none;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:16px">
        <input id="sinf-env-input" placeholder="env (prod)"
               style="width:110px;background:var(--bg-input);border:1px solid var(--border-control);border-radius:var(--radius);padding:5px 8px;color:var(--text-primary);font-size:12px">
        <div id="sinf-breadcrumb" style="display:flex;align-items:center;gap:4px;flex-wrap:wrap;font-size:12px;font-family:var(--font-mono);flex:1;min-width:200px"></div>
        <button id="sinf-refresh" class="btn btn-sm btn-ghost">Refresh</button>
      </div>

      <div id="sinf-main" hidden class="grid-2">
        <div class="card">
          <div class="card-header">
            <span class="card-title">Vault contents</span>
            <span id="sinf-count" style="font-size:11px;color:var(--text-dim)"></span>
          </div>
          <div id="sinf-folders"></div>
          <div id="sinf-list"><div class="spinner"></div></div>
        </div>

        <div class="card">
          <div class="card-header">
            <span class="card-title">Add to Vault</span>
            <span style="font-size:11px;color:var(--text-dim)">Adding to <code id="sinf-add-target" style="color:var(--text-secondary);font-family:var(--font-mono)">/</code></span>
          </div>
          <form id="sinf-add-form">
            <label>
              Name
              <input id="sinf-add-name" placeholder="GOOGLE_CLIENT_ID" required
                     pattern="[A-Za-z_][A-Za-z0-9_]*" title="Letters, numbers, underscores. No spaces."
                     style="text-transform:uppercase;font-family:var(--font-mono)">
              <small>Uppercased automatically.</small>
            </label>
            <label>
              Value
              <input type="password" id="sinf-add-value" placeholder="Paste secret value" required>
            </label>
            <label>
              Comment <span style="color:var(--text-dim);font-size:11px">(optional)</span>
              <input id="sinf-add-comment" placeholder="What this is used for">
            </label>
            <button type="submit" class="btn btn-primary">Add to Infisical</button>
          </form>
        </div>
      </div>
    </div>
  `;

  // Tab switching
  el.querySelectorAll('.stab-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
      el.querySelectorAll('.stab-btn').forEach((b) => (b.style.cssText = `padding:8px 18px;border:none;cursor:pointer;font-size:13px;transition:color .15s;${_STAB_IDLE}`));
      btn.style.cssText = `padding:8px 18px;border:none;cursor:pointer;font-size:13px;transition:color .15s;${_STAB_ACTIVE}`;
      const tab = btn.dataset.tab;
      document.getElementById('stab-local').hidden = tab !== 'local';
      document.getElementById('stab-infisical').hidden = tab !== 'infisical';
      if (tab === 'infisical' && !_sInfStatus) _sLoadInfisical();
    });
  });

  document.getElementById('sinf-add-form')?.addEventListener('submit', _sHandleInfisicalAdd);

  document.getElementById('add-secret-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const name = document.getElementById('secret-name').value.trim().toUpperCase().replace(/[^A-Z0-9_]/g, '_');
    const value = document.getElementById('secret-value').value;
    try {
      await post('/api/admin/secrets', { name, value });
      toast.success(`Secret "$${name}" saved. Use $${name} as your API key.`);
      document.getElementById('add-secret-form').reset();
      loadSecrets();
    } catch (e) { toast.error(e.message); }
  });

  loadSecrets();
}

async function _sLoadInfisical() {
  const statusBar = document.getElementById('sinf-status-bar');
  const controls = document.getElementById('sinf-controls');
  const main = document.getElementById('sinf-main');
  if (!statusBar) return;
  statusBar.innerHTML = '<div class="spinner"></div>';
  try {
    _sInfStatus = await get('/api/admin/infisical/status');
  } catch (e) {
    statusBar.innerHTML = `<div style="padding:10px 14px;background:var(--bg-panel);border:1px solid var(--error);border-radius:var(--radius);font-size:12px;color:var(--error)">Could not reach backend: ${esc(e.message)}</div>`;
    return;
  }
  if (!_sInfStatus.configured) {
    statusBar.innerHTML = `
      <div style="padding:14px 16px;background:var(--bg-panel);border:1px solid var(--border-dim);border-radius:var(--radius)">
        <div style="font-size:13px;font-weight:500;color:var(--text-primary);margin-bottom:6px">Infisical not configured</div>
        <div style="font-size:12px;color:var(--text-secondary);line-height:1.6">
          Add these to your <code>.env</code> file and restart the dashboard container:
        </div>
        <pre style="margin-top:10px;padding:10px 12px;background:var(--bg-void);border-radius:var(--radius);font-size:11px;line-height:1.7">INFISICAL_HOST=http://10.99.0.68:8080
INFISICAL_TOKEN=&lt;machine-identity-token&gt;
INFISICAL_PROJECT_ID=&lt;project-id&gt;
INFISICAL_ENV=prod
INFISICAL_PATH=/agenius</pre>
      </div>
    `;
    return;
  }
  if (_sInfStatus.error) {
    statusBar.innerHTML = `
      <div style="padding:10px 14px;background:var(--bg-panel);border:1px solid var(--error);border-radius:var(--radius);font-size:12px">
        <span style="color:var(--error);font-weight:500">Connection error:</span>
        <span style="color:var(--text-secondary);margin-left:6px">${esc(_sInfStatus.error)}</span>
      </div>
    `;
    return;
  }
  statusBar.innerHTML = `
    <div style="display:flex;align-items:center;gap:8px;padding:8px 12px;background:var(--bg-panel);border:1px solid var(--border-dim);border-radius:var(--radius);font-size:12px">
      <span style="width:8px;height:8px;border-radius:50%;background:var(--success);flex-shrink:0"></span>
      <span style="color:var(--text-secondary)">Connected to</span>
      <code style="color:var(--text-primary)">${esc(_sInfStatus.host)}</code>
      <span style="color:var(--text-dim)">·</span>
      <span style="color:var(--text-dim)">project <code>${esc(_sInfStatus.project_id)}</code></span>
    </div>
  `;
  _sInfEnv = _sInfStatus.env || 'prod';
  _sInfPath = '/';
  const envInput = document.getElementById('sinf-env-input');
  if (envInput) envInput.value = _sInfEnv;
  controls.style.display = 'flex';
  main.hidden = false;
  _sRenderBreadcrumb();
  document.getElementById('sinf-refresh')?.addEventListener('click', () => {
    _sInfEnv = envInput?.value.trim() || _sInfEnv;
    _sLoadInfisicalSecrets();
  });
  envInput?.addEventListener('change', () => {
    _sInfEnv = envInput.value.trim() || _sInfEnv;
    _sLoadInfisicalSecrets();
  });
  _sLoadInfisicalSecrets();
}

function _sNormalizePath(p) {
  if (!p || p === '/') return '/';
  const parts = p.split('/').filter(Boolean);
  return '/' + parts.join('/');
}

function _sNavigateTo(path) {
  _sInfPath = _sNormalizePath(path);
  _sRenderBreadcrumb();
  _sLoadInfisicalSecrets();
}

function _sRenderBreadcrumb() {
  const bc = document.getElementById('sinf-breadcrumb');
  const target = document.getElementById('sinf-add-target');
  if (target) target.textContent = _sInfPath;
  if (!bc) return;
  const parts = _sInfPath.split('/').filter(Boolean);
  const root = `<a href="#" data-path="/" class="sinf-crumb" style="color:var(--text-secondary);text-decoration:none">/</a>`;
  const segs = parts.map((seg, i) => {
    const full = '/' + parts.slice(0, i + 1).join('/');
    const isLast = i === parts.length - 1;
    const color = isLast ? 'var(--text-primary)' : 'var(--text-secondary)';
    const weight = isLast ? '500' : '400';
    return `
      <span style="color:var(--text-dim)">&rsaquo;</span>
      <a href="#" data-path="${attr(full)}" class="sinf-crumb" style="color:${color};font-weight:${weight};text-decoration:none">${esc(seg)}</a>
    `;
  }).join('');
  bc.innerHTML = root + segs;
  bc.querySelectorAll('.sinf-crumb').forEach((a) => {
    a.addEventListener('click', (e) => {
      e.preventDefault();
      _sNavigateTo(a.dataset.path);
    });
  });
}

async function _sLoadInfisicalSecrets() {
  const folders = document.getElementById('sinf-folders');
  const list = document.getElementById('sinf-list');
  const count = document.getElementById('sinf-count');
  if (!list || !folders) return;
  folders.innerHTML = '';
  list.innerHTML = '<div class="spinner"></div>';
  try {
    const qs = new URLSearchParams({ env: _sInfEnv, path: _sInfPath }).toString();
    const [folderData, secretData] = await Promise.all([
      get(`/api/admin/infisical/folders?${qs}`).catch(() => ({ folders: [] })),
      get(`/api/admin/infisical/secrets?${qs}`),
    ]);
    const folderNames = folderData.folders || [];
    const secrets = secretData.secrets || [];

    if (count) {
      const fCount = folderNames.length;
      const sCount = secrets.length;
      count.textContent = `${fCount} folder${fCount !== 1 ? 's' : ''} · ${sCount} secret${sCount !== 1 ? 's' : ''}`;
    }

    if (folderNames.length) {
      folders.innerHTML = folderNames.map((name) => `
        <div class="sinf-folder-row" data-name="${attr(name)}"
             style="display:flex;align-items:center;gap:10px;padding:8px 0;border-bottom:1px solid var(--border-dim);cursor:pointer"
             title="Open ${attr(name)}/">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" style="color:var(--text-dim);flex-shrink:0">
            <path d="M22 19a2 2 0 01-2 2H4a2 2 0 01-2-2V5a2 2 0 012-2h5l2 3h9a2 2 0 012 2z"/>
          </svg>
          <code style="flex:1;font-size:13px;color:var(--text-primary)">${esc(name)}/</code>
          <span style="font-size:10px;color:var(--text-dim)">Open &rsaquo;</span>
        </div>
      `).join('');
      folders.querySelectorAll('.sinf-folder-row').forEach((row) => {
        row.addEventListener('click', () => {
          const child = row.dataset.name;
          const next = _sInfPath === '/' ? `/${child}` : `${_sInfPath}/${child}`;
          _sNavigateTo(next);
        });
      });
    }

    if (!secrets.length) {
      list.innerHTML = folderNames.length
        ? ''
        : '<div class="empty-state"><p>No secrets or folders at this path.</p></div>';
      return;
    }
    list.innerHTML = secrets.map(s => {
      const updated = s.updated_at ? new Date(s.updated_at).toLocaleDateString() : '';
      return `
        <div class="sinf-row" data-name="${attr(s.name)}" style="border-bottom:1px solid var(--border-dim)">
          <div style="display:flex;align-items:center;gap:10px;padding:8px 0;flex-wrap:wrap">
            <code style="flex:1;min-width:120px;font-size:13px">${esc(s.name)}</code>
            ${s.comment ? `<span style="font-size:11px;color:var(--text-dim);flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${attr(s.comment)}">${esc(s.comment)}</span>` : '<span style="flex:1"></span>'}
            ${updated ? `<span style="font-size:10px;color:var(--text-dim);white-space:nowrap">v${s.version} · ${esc(updated)}</span>` : ''}
            <button class="btn btn-sm btn-ghost sinf-edit-btn" data-name="${attr(s.name)}">Edit</button>
            <button class="btn btn-sm btn-ghost sinf-rotate-btn" data-name="${attr(s.name)}" title="Generate a new random token and store it">Rotate</button>
            <button class="btn btn-sm btn-ghost btn-danger sinf-delete-btn" data-name="${attr(s.name)}">Delete</button>
          </div>
          <div class="sinf-edit-panel" data-name="${attr(s.name)}" hidden
               style="padding:10px 12px;background:var(--bg-void);border:1px solid var(--border-dim);border-radius:var(--radius);margin:0 0 8px">
            <form class="sinf-edit-form" data-name="${attr(s.name)}" style="display:flex;gap:8px;align-items:flex-end;flex-wrap:wrap">
              <label style="flex:1;min-width:200px;margin:0">
                <span style="font-size:11px;color:var(--text-dim)">New value for <code>${esc(s.name)}</code></span>
                <input type="password" class="sinf-edit-value"
                       style="margin-top:4px;background:var(--bg-input);border:1px solid var(--border-control);border-radius:var(--radius);padding:6px 8px;color:var(--text-primary);font-size:12px;width:100%"
                       placeholder="Paste new value" required>
              </label>
              <button type="submit" class="btn btn-sm btn-primary">Save</button>
              <button type="button" class="btn btn-sm btn-ghost sinf-edit-cancel" data-name="${attr(s.name)}">Cancel</button>
            </form>
          </div>
          <div class="sinf-rotate-result" data-name="${attr(s.name)}" hidden
               style="padding:10px 12px;background:var(--bg-void);border:1px solid color-mix(in oklab, var(--success) 40%, var(--border-dim));border-radius:var(--radius);margin:0 0 8px">
          </div>
        </div>
      `;
    }).join('');
    _wireSInfHandlers(list);
  } catch (e) {
    list.innerHTML = `<div class="empty-state"><p style="color:var(--error)">${esc(e.message)}</p></div>`;
  }
}

function _wireSInfHandlers(root) {
  root.querySelectorAll('.sinf-edit-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
      const panel = root.querySelector(`.sinf-edit-panel[data-name="${CSS.escape(btn.dataset.name)}"]`);
      if (!panel) return;
      panel.hidden = !panel.hidden;
      btn.textContent = panel.hidden ? 'Edit' : 'Close';
    });
  });
  root.querySelectorAll('.sinf-edit-cancel').forEach((btn) => {
    btn.addEventListener('click', () => {
      const panel = root.querySelector(`.sinf-edit-panel[data-name="${CSS.escape(btn.dataset.name)}"]`);
      if (panel) panel.hidden = true;
      const editBtn = root.querySelector(`.sinf-edit-btn[data-name="${CSS.escape(btn.dataset.name)}"]`);
      if (editBtn) editBtn.textContent = 'Edit';
    });
  });
  root.querySelectorAll('.sinf-edit-form').forEach((form) => {
    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      const name = form.dataset.name;
      const value = form.querySelector('.sinf-edit-value')?.value || '';
      if (!value) { toast.error('Value is required'); return; }
      const btn = form.querySelector('[type="submit"]');
      btn.disabled = true; btn.textContent = 'Saving…';
      try {
        await patch(`/api/admin/infisical/secrets/${encodeURIComponent(name)}`, { value, env: _sInfEnv, path: _sInfPath });
        toast.success(`Updated ${name}`);
        _sLoadInfisicalSecrets();
      } catch (err) {
        toast.error(err.message);
        btn.disabled = false; btn.textContent = 'Save';
      }
    });
  });
  root.querySelectorAll('.sinf-rotate-btn').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const name = btn.dataset.name;
      if (!confirm(`Generate a new random token for ${name}? The old value will be overwritten.`)) return;
      btn.disabled = true; btn.textContent = 'Rotating…';
      try {
        const r = await post(`/api/admin/infisical/secrets/${encodeURIComponent(name)}/rotate`, { env: _sInfEnv, path: _sInfPath });
        const resultEl = root.querySelector(`.sinf-rotate-result[data-name="${CSS.escape(name)}"]`);
        if (resultEl) {
          resultEl.hidden = false;
          resultEl.innerHTML = `
            <div style="font-size:11px;color:var(--success);margin-bottom:6px">Rotated. Copy the new value now — it will not be shown again.</div>
            <div style="display:flex;gap:8px;align-items:center">
              <code id="srot-val-${attr(name)}" style="font-size:11px;flex:1;word-break:break-all;color:var(--text-primary)">${esc(r.new_value)}</code>
              <button class="btn btn-sm btn-ghost" onclick="navigator.clipboard.writeText(this.previousElementSibling.textContent)">Copy</button>
              <button class="btn btn-sm btn-ghost" onclick="this.closest('.sinf-rotate-result').hidden=true">Dismiss</button>
            </div>
          `;
        }
        btn.textContent = 'Rotate';
      } catch (err) {
        toast.error(err.message); btn.textContent = 'Rotate';
      } finally { btn.disabled = false; }
    });
  });
  root.querySelectorAll('.sinf-delete-btn').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const name = btn.dataset.name;
      if (!confirm(`Delete "${name}" from Infisical? This cannot be undone.`)) return;
      btn.disabled = true;
      try {
        await del(`/api/admin/infisical/secrets/${encodeURIComponent(name)}?env=${encodeURIComponent(_sInfEnv)}&path=${encodeURIComponent(_sInfPath)}`);
        toast.success(`Deleted ${name}`);
        _sLoadInfisicalSecrets();
      } catch (err) { toast.error(err.message); btn.disabled = false; }
    });
  });
}

async function _sHandleInfisicalAdd(e) {
  e.preventDefault();
  if (!_sInfStatus?.configured) { toast.error('Infisical is not configured.'); return; }
  const name = (document.getElementById('sinf-add-name')?.value || '').trim().toUpperCase().replace(/[^A-Z0-9_]/g, '_');
  const value = document.getElementById('sinf-add-value')?.value || '';
  const comment = document.getElementById('sinf-add-comment')?.value || '';
  if (!name) { toast.error('Name is required'); return; }
  if (!value) { toast.error('Value is required'); return; }
  const btn = e.target.querySelector('[type="submit"]');
  btn.disabled = true; btn.textContent = 'Adding…';
  try {
    await post('/api/admin/infisical/secrets', { name, value, comment, env: _sInfEnv, path: _sInfPath });
    toast.success(`Added ${name} to Infisical`);
    e.target.reset();
    _sLoadInfisicalSecrets();
  } catch (err) {
    toast.error(err.message);
  } finally {
    btn.disabled = false; btn.textContent = 'Add to Infisical';
  }
}

async function loadSecrets() {
  const el = document.getElementById('secrets-list');
  if (!el) return;
  try {
    const data = await get('/api/admin/secrets');
    const secrets = data.secrets || [];

    if (!secrets.length) {
      el.innerHTML = '<div class="empty-state"><p>No secrets stored yet. Add one to get started.</p></div>';
      return;
    }

    el.innerHTML = secrets.map(s => `
      <div style="display:flex;align-items:center;gap:10px;padding:8px 0;border-bottom:1px solid var(--border-dim)">
        <code style="flex:1;font-size:13px">$${esc(s.name)}</code>
        <span style="font-size:11px;color:var(--text-dim);font-family:var(--font-mono)">${s.hint || (s.kind === 'compound' ? `${(s.fields || []).length} fields` : '')}</span>
        <button class="btn btn-sm btn-ghost" onclick="window.__copyRef('${jsStr(s.name)}', this)" title="Copy $${attr(s.name)} to clipboard">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 01-2-2V4a2 2 0 012-2h9a2 2 0 012 2v1"/></svg>
          Copy
        </button>
        <button class="btn btn-sm btn-ghost btn-danger" onclick="window.__deleteSecret('${jsStr(s.name)}')">Remove</button>
      </div>
    `).join('');
  } catch {
    el.innerHTML = '<div class="empty-state"><p>Could not load secrets</p></div>';
  }
}

window.__copyRef = (name, btn) => {
  navigator.clipboard.writeText(`$${name}`).then(() => {
    const original = btn.innerHTML;
    btn.innerHTML = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="var(--success)" stroke-width="2"><polyline points="20 6 9 17 4 12"/></svg> Copied';
    setTimeout(() => { btn.innerHTML = original; }, 1500);
  });
};

window.__deleteSecret = async (name) => {
  if (!confirm(`Delete secret "$${name}"? Instances using it will stop working.`)) return;
  try {
    await del(`/api/admin/secrets/${name}`);
    toast.success(`Deleted "$${name}"`);
    loadSecrets();
  } catch (e) { toast.error(e.message); }
};

// ── Themes ──────────────────────────────────────────────────────────────────

// ── AI Settings (provider config, instructions, knowledge files) ────────────

let aiProviderState = { provider: 'openrouter', model: '', api_key: '', ollama_url: '' };
let aiKeyField = null;
let fbKeyField = null;
// Cache of provider -> [{id, name, provider}], from /api/assistant/models. The server
// owns the suggestion lists; when the call fails the picker offers the custom field.
const assistantModelCache = {};
// provider -> "live" | "cached" | "fallback", from the same response.
const assistantModelSource = {};

// Provider -> convention secret NAME (no leading $). Used to auto-fill the
// API Key field on provider change. If the secret already exists in the
// store, we pre-populate the SecretField with $NAME so the user doesn't
// carry over a stale key from the previous provider.
const PROVIDER_CONVENTION_NAME = {
  anthropic: 'ANTHROPIC_KEY',
  openai: 'OPEN_AI_KEY',
  openrouter: 'OPEN_ROUTER_KEY',
};

let settingsKnownRefs = new Set();

async function refreshSettingsKnownRefs() {
  try {
    const data = await get('/api/admin/secrets/refs');
    const refs = data.refs || [];
    settingsKnownRefs = new Set(refs.map(r => r.ref.replace(/^\$/, '')));
  } catch {
    settingsKnownRefs = new Set();
  }
}

function conventionRefForSettings(provider) {
  const name = PROVIDER_CONVENTION_NAME[provider];
  if (!name) return { name: null, ref: '', exists: false };
  const exists = settingsKnownRefs.has(name);
  return { name, ref: exists ? `$${name}` : '', exists };
}

async function fetchAssistantModels(provider, ollamaUrl = '') {
  const cached = assistantModelCache[provider];
  if (cached && provider !== 'ollama') return cached;
  try {
    const qs = new URLSearchParams({ provider });
    if (provider === 'ollama' && ollamaUrl) qs.set('ollama_url', ollamaUrl);
    const data = await get(`/api/assistant/models?${qs.toString()}`);
    const models = Array.isArray(data.models) ? data.models : [];
    assistantModelSource[provider] = data.source || 'fallback';
    if (models.length) assistantModelCache[provider] = models;
    return models;
  } catch {
    assistantModelSource[provider] = 'fallback';
    return [];
  }
}

// ── Stale-model auto-repair notice ──────────────────────────────────────────
//
// Rendered above the Provider card when we detect a saved `model` that is not
// in the loaded models list for the saved `provider`. The notice explains we
// auto-coerced to a valid option and prompts Save. It auto-dismisses after
// 30s, when the user clicks Save, or when the user navigates away.

let _staleNoticeTimer = null;

function dismissStaleModelNotice() {
  if (_staleNoticeTimer) {
    clearTimeout(_staleNoticeTimer);
    _staleNoticeTimer = null;
  }
  const existing = document.getElementById('stale-model-notice');
  if (existing) existing.remove();
}

function showStaleModelNotice(oldModel, provider, newModel) {
  const host = document.getElementById('settings-tab-content');
  if (!host) return;
  // Remove any prior notice first so we render a single fresh one.
  dismissStaleModelNotice();
  const n = document.createElement('div');
  n.id = 'stale-model-notice';
  n.style.cssText = [
    'background:var(--warning-glow)',
    'border:1px solid var(--warning)',
    'color:var(--warning)',
    'border-radius:var(--radius)',
    'padding:10px 14px',
    'margin-bottom:12px',
    'font-size:13px',
    'display:flex',
    'align-items:flex-start',
    'gap:10px',
  ].join(';');
  n.innerHTML = `
    <span style="flex-shrink:0;font-size:15px;line-height:1">&#9888;</span>
    <div style="flex:1;line-height:1.4">
      <strong>Saved model &lsquo;${esc(oldModel)}&rsquo; is not available for ${esc(provider)}.</strong>
      Updated to &lsquo;${esc(newModel)}&rsquo;. Click Save to confirm.
    </div>
    <button type="button" class="btn btn-sm btn-ghost" style="flex-shrink:0;font-size:11px;padding:2px 8px;color:var(--warning)" onclick="window.__dismissStaleModelNotice && window.__dismissStaleModelNotice()">Dismiss</button>
  `;
  host.prepend(n);
  _staleNoticeTimer = setTimeout(dismissStaleModelNotice, 30000);
}

// Expose dismissal for the inline button and the chat/codelab right-panel
// callers that import this module.
window.__dismissStaleModelNotice = dismissStaleModelNotice;

async function renderAssistant(el) {
  el.innerHTML = `
    <div class="card" style="margin-bottom:16px">
      <div class="card-header"><span class="card-title">Provider</span></div>
      <p style="font-size:13px;color:var(--text-secondary);margin-bottom:12px">
        LLM provider + model + credentials. Keys are saved to the encrypted secrets store and
        referenced by <code>$VAR</code>. Change anytime.
      </p>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-bottom:10px">
        <label>
          Provider
          <select id="ai-provider">
            <option value="openrouter">OpenRouter</option>
            <option value="openai">OpenAI</option>
            <option value="anthropic">Anthropic</option>
            <option value="ollama">Ollama</option>
          </select>
        </label>
        <label>
          Model
          <select id="ai-model"></select>
          <input type="text" id="ai-model-custom" placeholder="Enter a custom model id" style="display:none;margin-top:6px">
        </label>
      </div>
      <div id="ai-key-row" style="margin-bottom:10px">
        <div id="ai-key-field"></div>
      </div>
      <div id="ai-ollama-row" style="display:none;margin-bottom:10px">
        <label>
          Ollama URL
          <input type="url" id="ai-ollama-url" placeholder="http://localhost:11434">
        </label>
      </div>
      <div style="display:flex;gap:8px;align-items:center">
        <button class="btn btn-primary" id="ai-provider-save">Save</button>
        <button class="btn" id="ai-provider-test" type="button">Test connection</button>
        <span id="ai-provider-test-result" style="font-size:12px;margin-left:8px"></span>
      </div>
    </div>

    <div class="card" style="margin-bottom:16px">
      <div class="card-header"><span class="card-title">Fallback model</span></div>
      <p style="font-size:13px;color:var(--text-secondary);margin-bottom:12px">
        Used when the primary model returns 5xx, 429, or times out. A warning toast is shown when the
        fallback serves a response. Leave as "None (disabled)" to preserve current behavior.
      </p>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-bottom:10px">
        <label>
          Fallback provider
          <select id="ai-fallback-provider">
            <option value="">None (disabled)</option>
            <option value="openrouter">OpenRouter</option>
            <option value="openai">OpenAI</option>
            <option value="anthropic">Anthropic</option>
            <option value="ollama">Ollama</option>
          </select>
        </label>
        <label>
          Fallback model
          <select id="ai-fallback-model">
            <option value="">None (disabled)</option>
          </select>
        </label>
      </div>
      <div id="ai-fb-key-row" style="display:none;margin-bottom:10px">
        <div id="ai-fb-key-field"></div>
      </div>
      <div style="display:flex;gap:8px;align-items:center">
        <button class="btn btn-primary" id="ai-fallback-save">Save</button>
        <button class="btn" id="ai-fallback-test" type="button">Test connection</button>
        <span id="ai-fallback-test-result" style="font-size:12px;margin-left:8px"></span>
        <span id="ai-fallback-save-result" style="font-size:12px;margin-left:8px"></span>
      </div>
    </div>

    <div id="fleet-models-card"></div>

    <div class="card" style="margin-bottom:16px">
      <div class="card-header"><span class="card-title">Instructions</span></div>
      <p style="font-size:13px;color:var(--text-secondary);margin-bottom:12px">
        Each surface has its own system prompt: the General Assistant, Code Lab, and Error Triage.
        The Harness <code>AGENTS.md</code> constitution is prepended to all of them.
      </p>
      <div style="display:flex;gap:8px;align-items:center;margin-bottom:10px">
        <select id="ai-instructions-surface" style="width:auto"></select>
        <a href="#" id="ai-instructions-reset" style="font-size:12px;color:var(--accent-text)">Reset to default</a>
      </div>
      <textarea id="ai-instructions" rows="10" style="width:100%;box-sizing:border-box;background:var(--bg-input);border:1px solid var(--border-control);border-radius:var(--radius);padding:10px;color:var(--text-primary);font-family:var(--font-mono);font-size:12px;resize:vertical;line-height:1.5" placeholder="You are an AI assistant for…"></textarea>
      <div style="display:flex;justify-content:flex-end;margin-top:10px">
        <button class="btn btn-primary" onclick="window.__saveInstructions()">Save instructions</button>
      </div>
    </div>

  `;

  // Load existing config to populate provider card + instructions
  let cfg = {};
  try { cfg = await get('/api/assistant/config'); } catch {}
  await refreshSettingsKnownRefs();

  const _savedProvider = cfg.provider || 'openrouter';
  const _savedKey = cfg.api_key_display && cfg.api_key_display.startsWith('$') ? cfg.api_key_display : '';
  const { ref: _conventionRef, exists: _conventionExists } = conventionRefForSettings(_savedProvider);
  aiProviderState = {
    provider: _savedProvider,
    model: cfg.model || '',
    api_key: (_conventionExists && _conventionRef && _savedKey !== _conventionRef)
      ? _conventionRef
      : (_savedKey || _conventionRef || ''),
    ollama_url: cfg.ollama_url || 'http://localhost:11434',
  };

  const providerSel = document.getElementById('ai-provider');
  const modelSel = document.getElementById('ai-model');
  const modelCustom = document.getElementById('ai-model-custom');
  const keyRow = document.getElementById('ai-key-row');
  const ollamaRow = document.getElementById('ai-ollama-row');
  const ollamaInput = document.getElementById('ai-ollama-url');
  providerSel.value = aiProviderState.provider;

  async function rebuildModelOptions({ coerceInvalid = false } = {}) {
    const prov = providerSel.value;
    const ollamaUrl = prov === 'ollama' ? (ollamaInput?.value || aiProviderState.ollama_url) : '';
    const models = await fetchAssistantModels(prov, ollamaUrl);
    const cur = aiProviderState.model || '';
    const inList = cur && models.some(m => m.id === cur);

    if (prov === 'ollama' && !models.length) {
      modelSel.innerHTML = `
        <option value="">Start Ollama and refresh</option>
        <option value="__custom__">&mdash; custom model &mdash;</option>
      `;
      if (modelCustom) modelCustom.style.display = 'none';
      aiProviderState.model = '';
      return;
    }

    // Auto-repair path: if the saved model is not in the provider's own list,
    // coerce to the first option and flash an amber notice above the Provider
    // card. User must click Save to persist the repair. The server's suggestion
    // list (source "fallback") proves nothing about a saved model, so it never
    // triggers the repair.
    const fromProvider = assistantModelSource[prov] !== 'fallback';
    if (coerceInvalid && cur && !inList && models.length && fromProvider) {
      const newModel = models[0].id;
      const newName = models[0].name || newModel;
      aiProviderState.model = newModel;
      const options = models.map(m =>
        `<option value="${attr(m.id)}" ${m.id === newModel ? 'selected' : ''}>${esc(m.name || m.id)}</option>`
      );
      options.push('<option value="__custom__">&mdash; custom model &mdash;</option>');
      modelSel.innerHTML = options.join('');
      modelSel.value = newModel;
      if (modelCustom) {
        modelCustom.value = '';
        modelCustom.style.display = 'none';
      }
      showStaleModelNotice(cur, prov, newName);
      return;
    }

    const options = models.map(m =>
      `<option value="${attr(m.id)}" ${m.id === cur ? 'selected' : ''}>${esc(m.name || m.id)}</option>`
    );
    options.push(`<option value="__custom__" ${cur && !inList ? 'selected' : ''}>&mdash; custom model &mdash;</option>`);
    modelSel.innerHTML = options.join('');

    if (cur && !inList) {
      modelSel.value = '__custom__';
      if (modelCustom) {
        modelCustom.style.display = '';
        modelCustom.value = cur;
      }
      aiProviderState.model = cur;
    } else if (!cur && models.length) {
      modelSel.value = models[0].id;
      if (modelCustom) modelCustom.style.display = 'none';
      aiProviderState.model = models[0].id;
    } else {
      if (modelCustom) modelCustom.style.display = 'none';
      aiProviderState.model = modelSel.value;
    }
  }

  function effectiveModel() {
    if (modelSel.value === '__custom__') return (modelCustom?.value || '').trim();
    return modelSel.value;
  }

  function rebuildKeyField(initialOverride = null) {
    const prov = providerSel.value;
    const isOllama = prov === 'ollama';
    keyRow.style.display = isOllama ? 'none' : '';
    ollamaRow.style.display = isOllama ? '' : 'none';
    if (!isOllama) {
      const keyContainer = document.getElementById('ai-key-field');
      if (aiKeyField) aiKeyField.destroy();
      const initial = initialOverride != null ? initialOverride : (aiProviderState.api_key || '');
      aiKeyField = secretField({
        container: keyContainer,
        label: 'API Key',
        prefix: `${prov.toUpperCase()}_KEY`,
        context: '',
        initialValue: initial,
        placeholder: 'sk-...',
      });
      // Show a small hint below the field when the convention secret is missing.
      renderKeyMissingHint(prov);
    } else {
      // Clean up the hint when switching to Ollama.
      renderKeyMissingHint(prov);
    }
  }

  function renderKeyMissingHint(prov) {
    const keyContainer = document.getElementById('ai-key-field');
    if (!keyContainer) return;
    // Remove any previous hint.
    const prev = document.getElementById('ai-key-convention-hint');
    if (prev) prev.remove();
    if (prov === 'ollama') return;
    const { name, exists } = conventionRefForSettings(prov);
    if (!name || exists) return;
    const hint = document.createElement('div');
    hint.id = 'ai-key-convention-hint';
    hint.style.cssText = 'font-size:11px;color:var(--text-dim);margin-top:4px';
    // Inline callout only — no "Add in Secrets" link. The API Key input + Use
    // existing secret picker right above this hint handle the add path in-place.
    hint.innerHTML = `No <code>$${name}</code> configured.`;
    keyContainer.parentElement?.appendChild(hint);
  }

  // On initial mount, coerce any invalid saved model to a valid one so the
  // user isn't stuck on the "custom model" option with a stale id (e.g. saved
  // provider=anthropic + model=gpt-4o from a pre-fix config).
  rebuildModelOptions({ coerceInvalid: true }).catch(() => {});
  rebuildKeyField();
  if (ollamaInput) ollamaInput.value = aiProviderState.ollama_url;

  providerSel.addEventListener('change', () => {
    aiProviderState.provider = providerSel.value;
    // Clear the model so rebuildModelOptions picks the first option of the new provider.
    aiProviderState.model = '';
    // Clear + hide the custom-model text input. Without this, a stale custom id
    // (e.g. "gpt-4o" typed for OpenAI) would linger in the hidden input and
    // sneak back into the save payload the next time the user picks "custom".
    if (modelCustom) {
      modelCustom.value = '';
      modelCustom.style.display = 'none';
    }
    // Reset the visible Model select so the picker never shows a stale option
    // from the previous provider during the async refetch.
    modelSel.value = '';
    modelSel.innerHTML = '<option>Loading…</option>';
    rebuildModelOptions().catch(() => {});
    // Auto-fill API Key with the convention $VAR ref if it exists, else clear.
    // Prevents stale keys (e.g. $OPEN_ROUTER_KEY) from hanging around when the
    // user switches to OpenAI or Anthropic.
    const { ref } = conventionRefForSettings(providerSel.value);
    aiProviderState.api_key = ref || '';
    rebuildKeyField(ref || '');
  });
  modelSel.addEventListener('change', () => {
    if (modelSel.value === '__custom__') {
      if (modelCustom) {
        modelCustom.style.display = '';
        modelCustom.focus();
        aiProviderState.model = modelCustom.value || '';
      }
    } else {
      if (modelCustom) modelCustom.style.display = 'none';
      aiProviderState.model = modelSel.value;
    }
  });
  if (modelCustom) {
    modelCustom.addEventListener('input', () => {
      if (modelSel.value === '__custom__') aiProviderState.model = modelCustom.value;
    });
  }
  if (ollamaInput) {
    ollamaInput.addEventListener('input', () => { aiProviderState.ollama_url = ollamaInput.value; });
    // Refresh models when the Ollama URL changes (lets the user point at a different host).
    ollamaInput.addEventListener('blur', () => {
      if (providerSel.value === 'ollama') {
        delete assistantModelCache.ollama;
        rebuildModelOptions().catch(() => {});
      }
    });
  }

  document.getElementById('ai-provider-test').addEventListener('click', async () => {
    const result = document.getElementById('ai-provider-test-result');
    result.innerHTML = '<span style="color:var(--text-dim)">Testing…</span>';
    const prov = providerSel.value;
    const body = { provider: prov, model: effectiveModel() };
    if (prov === 'ollama') {
      body.ollama_url = ollamaInput?.value || 'http://localhost:11434';
    } else {
      body.api_key = aiKeyField ? aiKeyField.getValue() : '';
    }
    try {
      const r = await post('/api/admin/assistant/test', body);
      if (r.ok) {
        result.innerHTML = `<span style="color:var(--success)">Connected${r.model ? ` (${esc(r.model)})` : ''}</span>`;
      } else {
        result.innerHTML = `<span style="color:var(--error)">${esc(r.error || 'Test failed')}</span>`;
      }
    } catch (e) {
      result.innerHTML = `<span style="color:var(--error)">${esc(e.message)}</span>`;
    }
  });

  document.getElementById('ai-provider-save').addEventListener('click', async () => {
    const prov = providerSel.value;
    let api_key = '';
    if (prov !== 'ollama' && aiKeyField) {
      api_key = aiKeyField.getValue();
      // Promote raw key.
      if (api_key && !api_key.startsWith('$')) {
        try {
          const r = await post('/api/admin/secrets/promote', {
            value: api_key,
            prefix: `${prov.toUpperCase()}_KEY`,
            context: '',
          });
          if (r && r.ref) {
            api_key = r.ref;
            invalidateRefsCache();
            await refreshSettingsKnownRefs();
            aiKeyField.setValue(api_key);
          }
        } catch (e) {
          toast.error(`Could not save to secrets: ${e.message}. Storing inline.`);
        }
      }
    }

    // Validate provider+key before persist. Catches the common wizard-era bug
    // where a secret from a different provider (e.g. $OPEN_ROUTER_KEY) gets
    // paired with provider=OpenAI — the save "succeeds" but the first chat
    // fails with 401. Cheaper to block here than to leave the user confused.
    const testResult = document.getElementById('ai-provider-test-result');
    if (testResult) testResult.innerHTML = '<span style="color:var(--text-dim)">Validating before save…</span>';
    try {
      const testBody = { provider: prov, model: effectiveModel() };
      if (prov === 'ollama') {
        testBody.ollama_url = ollamaInput?.value || 'http://localhost:11434';
      } else {
        testBody.api_key = api_key;
      }
      const tr = await post('/api/admin/assistant/test', testBody);
      if (!tr.ok) {
        const msg = (tr.error || 'failed').toString().slice(0, 200);
        if (testResult) {
          testResult.innerHTML = `<span style="color:var(--error)">Failed: ${esc(msg)}</span> <a href="#" id="ai-save-anyway" style="color:var(--accent-text);margin-left:6px">Save anyway</a>`;
          document.getElementById('ai-save-anyway')?.addEventListener('click', async (ev) => {
            ev.preventDefault();
            await persistProviderConfig(prov, api_key);
          });
        }
        toast.error(`Not saved: ${msg.slice(0, 80)}`);
        return;
      }
    } catch (e) {
      if (testResult) testResult.innerHTML = `<span style="color:var(--warning)">Could not validate: ${esc(e.message)} — saving anyway</span>`;
      // Network-level failures shouldn't block save — user likely offline; fall through.
    }

    await persistProviderConfig(prov, api_key);
  });

  async function persistProviderConfig(prov, api_key) {
    try {
      const current = await get('/api/assistant/config');
      // Save the model exactly as the user has it selected right now. Do NOT
      // fall back to current.model on an empty string when the provider has
      // changed — that would carry the previous provider's model id across
      // (e.g. saving "gpt-4o" under provider=anthropic, which then 404s).
      const selectedModel = effectiveModel();
      const providerChanged = prov !== current.provider;
      const modelToSave = selectedModel || (providerChanged ? '' : (current.model || ''));
      await post('/api/assistant/config', {
        provider: prov,
        model: modelToSave,
        api_key,
        ollama_url: ollamaInput?.value || current.ollama_url || 'http://localhost:11434',
        qdrant_url: current.qdrant_url || '',
        qdrant_collection: current.qdrant_collection || '',
        system_prompt: current.system_prompt || '',
        // Preserve fallback settings persisted by the AI Assistant widget — if
        // we didn't include these, the backend would overwrite them with the
        // ConfigRequest defaults (empty strings) and wipe the user's fallback.
        fallback_provider: current.fallback_provider || '',
        fallback_model: current.fallback_model || '',
      });
      await refreshSettingsKnownRefs();
      // Re-render the missing-hint in case the save just added the convention ref.
      const prevHint = document.getElementById('ai-key-convention-hint');
      if (prevHint) prevHint.remove();
      // Dismiss the stale-model notice if it was showing; user just confirmed.
      dismissStaleModelNotice();
      toast.success('Provider saved');
      // Notify other open views (e.g. Code Lab) that AI config changed so
      // they can re-probe key availability without a hard reload.
      window.dispatchEvent(new CustomEvent('agd:config-changed', { detail: { provider: prov } }));
    } catch (e) {
      toast.error(e.message);
    }
  }

  // ── Fallback model card ─────────────────────────────────────────────────────

  const fallbackProviderSel = document.getElementById('ai-fallback-provider');
  const fallbackModelSel = document.getElementById('ai-fallback-model');
  const fallbackSaveBtn = document.getElementById('ai-fallback-save');
  const fallbackResult = document.getElementById('ai-fallback-save-result');

  const fbKeyRow = document.getElementById('ai-fb-key-row');

  function rebuildFbKeyField(provider, initialKey) {
    const container = document.getElementById('ai-fb-key-field');
    if (!container) return;
    if (fbKeyField) { fbKeyField.destroy(); fbKeyField = null; }
    if (!provider || provider === 'ollama') {
      fbKeyRow.style.display = 'none';
      return;
    }
    fbKeyRow.style.display = '';
    fbKeyField = secretField({
      container,
      label: 'Fallback API Key',
      prefix: `${provider.toUpperCase()}_FALLBACK_KEY`,
      context: '',
      initialValue: initialKey || '',
      placeholder: 'sk-...',
    });
  }

  // Populate the fallback model list based on the selected fallback provider.
  async function rebuildFallbackModelOptions(provider, currentModel) {
    if (!provider) {
      fallbackModelSel.innerHTML = '<option value="">None (disabled)</option>';
      return;
    }
    const ollamaUrl = provider === 'ollama' ? (ollamaInput?.value || aiProviderState.ollama_url) : '';
    const models = await fetchAssistantModels(provider, ollamaUrl);
    const options = ['<option value="">None (disabled)</option>'];
    for (const m of models) {
      const sel = m.id === currentModel ? ' selected' : '';
      options.push(`<option value="${attr(m.id)}"${sel}>${esc(m.name || m.id)}</option>`);
    }
    // If saved model is not in list (custom or stale), append it so it stays selected.
    if (currentModel && !models.some(m => m.id === currentModel)) {
      options.push(`<option value="${attr(currentModel)}" selected>${esc(currentModel)}</option>`);
    }
    fallbackModelSel.innerHTML = options.join('');
    if (currentModel) fallbackModelSel.value = currentModel;
  }

  // Initialise from saved config.
  const _savedFbProvider = cfg.fallback_provider || '';
  const _savedFbModel = cfg.fallback_model || '';
  const _savedFbKey = cfg.fallback_api_key_display || '';
  if (_savedFbProvider) fallbackProviderSel.value = _savedFbProvider;
  await rebuildFallbackModelOptions(_savedFbProvider, _savedFbModel);
  rebuildFbKeyField(_savedFbProvider, _savedFbKey);

  fallbackProviderSel.addEventListener('change', async () => {
    await rebuildFallbackModelOptions(fallbackProviderSel.value, '');
    rebuildFbKeyField(fallbackProviderSel.value, '');
  });

  fallbackSaveBtn.addEventListener('click', async () => {
    const fbProvider = fallbackProviderSel.value;
    const fbModel = fallbackModelSel.value;
    fallbackResult.innerHTML = '<span style="color:var(--text-dim)">Saving…</span>';
    try {
      const current = await get('/api/assistant/config');
      await post('/api/assistant/config', {
        provider: current.provider || 'openrouter',
        model: current.model || '',
        api_key: '',
        ollama_url: current.ollama_url || 'http://localhost:11434',
        qdrant_url: current.qdrant_url || '',
        qdrant_collection: current.qdrant_collection || '',
        system_prompt: current.system_prompt || '',
        fallback_provider: fbProvider,
        fallback_model: fbModel,
        fallback_api_key: fbKeyField ? fbKeyField.getValue() : '',
      });
      fallbackResult.innerHTML = '<span style="color:var(--success)">Saved</span>';
      setTimeout(() => { if (fallbackResult) fallbackResult.innerHTML = ''; }, 3000);
    } catch (e) {
      fallbackResult.innerHTML = `<span style="color:var(--error)">${esc(e.message)}</span>`;
    }
  });

  document.getElementById('ai-fallback-test').addEventListener('click', async () => {
    const result = document.getElementById('ai-fallback-test-result');
    const fbProvider = fallbackProviderSel.value;
    const fbModel = fallbackModelSel.value;
    if (!fbProvider || !fbModel) {
      result.innerHTML = '<span style="color:var(--text-dim)">Select a provider and model first</span>';
      return;
    }
    result.innerHTML = '<span style="color:var(--text-dim)">Testing…</span>';
    const body = { provider: fbProvider, model: fbModel };
    if (fbProvider === 'ollama') {
      body.ollama_url = ollamaInput?.value || 'http://localhost:11434';
    } else {
      body.api_key = fbKeyField ? fbKeyField.getValue() : '';
    }
    try {
      const r = await post('/api/admin/assistant/test', body);
      if (r.ok) {
        result.innerHTML = `<span style="color:var(--success)">Connected${r.model ? ` (${esc(r.model)})` : ''}</span>`;
      } else {
        result.innerHTML = `<span style="color:var(--error)">${esc(r.error || 'Test failed')}</span>`;
      }
    } catch (e) {
      result.innerHTML = `<span style="color:var(--error)">${esc(e.message)}</span>`;
    }
    setTimeout(() => { if (result) result.innerHTML = ''; }, 5000);
  });

  // Per-surface instructions: the selector swaps the textarea between jobs.
  _jobsState = {
    jobs: cfg.jobs || {},
    defaults: cfg.instruction_defaults || {},
    labels: cfg.job_labels || { assistant: 'General Assistant', codelab: 'Code Lab', triage: 'Error Triage' },
    current: 'assistant',
  };
  const surfaceSel = document.getElementById('ai-instructions-surface');
  const instrEl = document.getElementById('ai-instructions');
  surfaceSel.innerHTML = ['assistant', 'codelab', 'triage']
    .map(k => `<option value="${k}">${esc(_jobsState.labels[k] || k)}</option>`).join('');
  const showSurface = (k) => {
    _jobsState.current = k;
    instrEl.value = (_jobsState.jobs[k] || {}).instructions || '';
  };
  surfaceSel.addEventListener('change', () => showSurface(surfaceSel.value));
  document.getElementById('ai-instructions-reset')?.addEventListener('click', (e) => {
    e.preventDefault();
    instrEl.value = _jobsState.defaults[_jobsState.current] || '';
  });
  showSurface('assistant');

  // Agents: which provider and models the LangGraph fleet runs on.
  const fleetCard = document.getElementById('fleet-models-card');
  if (fleetCard) {
    if (window.__agentsEnabled === false || (window.__featureOn && !window.__featureOn('agents'))) fleetCard.remove();
    else renderFleetModels(fleetCard, {
      apiBase: '/api/langgraph',
      fetchModels: (provider) => fetchAssistantModels(provider, ''),
    }).catch(() => {});
  }
}

let _jobsState = { jobs: {}, defaults: {}, labels: {}, current: 'assistant' };

window.__saveInstructions = async () => {
  const prompt = document.getElementById('ai-instructions')?.value || '';
  const key = _jobsState.current || 'assistant';
  try {
    // /jobs merges a partial payload, so the other surfaces are left untouched.
    const res = await post('/api/assistant/jobs', { jobs: { [key]: { instructions: prompt } } });
    _jobsState.jobs = res.jobs || _jobsState.jobs;
    toast.success(`${_jobsState.labels[key] || key} instructions saved`);
  } catch(e) { toast.error(e.message); }
};

async function renderThemes(el) {
  el.innerHTML = `
    <div class="card">
      <div class="card-header"><span class="card-title">Theme</span></div>
      <div id="theme-picker"><div class="spinner"></div></div>
    </div>
  `;
  try {
    const data = await get('/api/themes');
    const active = getCurrentTheme();
    const blurb = (t) => t.author === 'n8n' ? 'n8n brand, Baumer type' : 'Plain, system type';
    // A miniature of the theme: page, one card with a title line, a text line and an accent chip.
    const preview = (c) => `
      <span class="theme-preview" aria-hidden="true" style="background:${attr(c['bg-void'])}">
        <span class="theme-preview-card" style="background:${attr(c['bg-panel'])};border-color:${attr(c['border-mid'])}">
          <span class="theme-preview-line" style="background:${attr(c['text-primary'])};width:60%"></span>
          <span class="theme-preview-line" style="background:${attr(c['text-dim'])};width:85%"></span>
          <span class="theme-preview-chip" style="background:${attr(c['accent'])}"></span>
        </span>
      </span>`;
    document.getElementById('theme-picker').innerHTML = `<div class="theme-grid" role="radiogroup" aria-label="Theme">${(data.themes || []).map(t => `
      <button type="button" class="theme-card${t.id === active ? ' active' : ''}" role="radio" aria-checked="${t.id === active}"
              onclick="window.__setTheme('${jsStr(t.id)}')">
        ${preview(t.colors || {})}
        <span class="theme-card-name">${esc(t.name)}</span>
        <span class="theme-card-desc">${blurb(t)}</span>
      </button>
    `).join('')}</div>`;
  } catch { document.getElementById('theme-picker').innerHTML = ''; }
}

window.__setTheme = async (id) => {
  try { await setActiveTheme(id); toast.success('Theme applied'); renderThemes(document.getElementById('settings-tab-content')); } catch(e) { toast.error(e.message); }
};

// ── Error Handler ───────────────────────────────────────────────────────────

function renderErrorHandler(el) {
  const webhookUrl = `${location.origin}/api/errors/webhook`;
  el.innerHTML = `
    <div class="card">
      <div class="card-header">
        <span class="card-title">Error handler setup</span>
      </div>
      <p style="font-size:13px;color:var(--text-secondary);margin-bottom:12px">
        Install the global error handler into your active n8n instance to get real-time errors in this dashboard.
        It catches failures from every workflow and posts them here. New instances get it automatically on connect.
      </p>
      <div id="eh-status" style="font-size:12px;margin-bottom:10px;min-height:14px"></div>
      <div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:10px">
        <button class="btn btn-primary" id="eh-install-btn">Install to active instance</button>
        <button class="btn btn-ghost" id="eh-download-btn">Download workflow JSON</button>
      </div>
      <div id="eh-result" style="font-size:12px;margin-bottom:12px;min-height:14px"></div>
      <div style="background:var(--bg-input);border-radius:var(--radius);padding:16px;font-size:13px">
        <p style="margin-bottom:8px"><strong>Webhook URL</strong> (where n8n posts errors):</p>
        <code style="display:block;padding:8px;background:var(--bg-void);border-radius:4px;word-break:break-all;margin-bottom:16px">${esc(webhookUrl)}</code>
        <div style="color:var(--text-secondary);line-height:1.8">
          <strong>After installing, one step in n8n:</strong><br>
          open n8n, then <strong>Settings, Workflows, Error Workflow</strong>, and select
          <em>"Global Error Handler → AgeniusDesk"</em>. That tells n8n to run it on every failure.
          <br><br>
          <span style="color:var(--text-dim)">If your n8n cannot reach <code>${esc(location.origin)}</code>, edit the imported
          workflow's HTTP node URL or set <code>FLOW_DASHBOARD_URL</code> in n8n's environment. The webhook refuses a call
          without a token: set <code>AGD_WEBHOOK_TOKEN</code> here and the same value as <code>AGD_WEBHOOK_TOKEN</code> in n8n's
          environment. On a trusted network <code>AGD_OPEN_INGEST=true</code> accepts calls without one.</span>
        </div>
      </div>
    </div>

    <div class="card">
      <div class="card-header">
        <span class="card-title">Error reporting window</span>
      </div>
      <p style="font-size:13px;color:var(--text-secondary);margin-bottom:12px">
        How far back error reporting looks: the Overview Recent Errors widget, the Failure Rate card,
        and the Errors view. Saved in this browser.
      </p>
      <label style="display:flex;align-items:center;gap:8px;margin:0;font-size:13px">
        <span>Report errors from the</span>
        <select id="error-lookback-select" style="width:auto;margin:0;padding:6px 10px;font-size:12px">
          ${lookbackOptionsHtml(getErrorLookback())}
        </select>
      </label>
    </div>
  `;

  document.getElementById('error-lookback-select')?.addEventListener('change', (e) => {
    setErrorLookback(e.target.value);
    toast.success('Error reporting window updated');
  });

  const status = document.getElementById('eh-status');
  get('/api/errors/handler-status').then(st => {
    if (!st.configured) status.innerHTML = '<span style="color:var(--text-dim)">No active n8n instance.</span>';
    else if (st.installed) status.innerHTML = `<span style="color:var(--success)">Installed on the active instance${st.active ? ' and active' : ' (inactive)'}.</span>`;
    else status.innerHTML = '<span style="color:var(--warning)">Not installed on the active instance.</span>';
  }).catch(() => { status.textContent = ''; });

  document.getElementById('eh-download-btn').addEventListener('click', async () => {
    try {
      const wf = await get(`/api/errors/handler-template?dashboard_url=${encodeURIComponent(location.origin)}`);
      const blob = new Blob([JSON.stringify(wf, null, 2)], { type: 'application/json' });
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = 'global-error-handler.json';
      a.click();
      URL.revokeObjectURL(a.href);
    } catch (e) { toast.error(e.message); }
  });

  const btn = document.getElementById('eh-install-btn');
  const res = document.getElementById('eh-result');
  btn.addEventListener('click', async () => {
    btn.disabled = true;
    const orig = btn.textContent;
    btn.textContent = 'Installing…';
    res.innerHTML = '';
    try {
      const r = await post('/api/errors/install-handler', { dashboard_url: location.origin, activate: true });
      const verb = r.already_existed ? 'already present' : (r.activated ? 'imported and activated' : 'imported');
      res.innerHTML = `<span style="color:var(--success)">Error handler ${verb} as "${esc(r.name || 'workflow')}". Now select it as the Error Workflow in n8n (see below).</span>`;
      if (!r.activated && r.activation_error) {
        res.innerHTML += `<br><span style="color:var(--text-dim)">Auto-activate failed (${esc(r.activation_error)}); activate it manually in n8n.</span>`;
      }
      toast.success('Error handler installed');
    } catch (e) {
      res.innerHTML = `<span style="color:var(--error)">${esc(e.message || 'Install failed')}</span>`;
      toast.error(e.message || 'Install failed');
    } finally {
      btn.disabled = false;
      btn.textContent = orig;
    }
  });
}

// ── Platform (Modules entry point) ───────────────────────────────────────────

function renderPlatform(el) {
  el.innerHTML = `
    <div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(280px,1fr));gap:14px">
      <div class="card" style="cursor:pointer" onclick="window.__nav('plugins')">
        <div class="card-header">
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" style="color:var(--accent-text)"><path d="M14 7V3a1 1 0 00-1-1h-2a1 1 0 00-1 1v4H6a1 1 0 00-1 1v2a3 3 0 003 3h0a3 3 0 01-3 3v4a1 1 0 001 1h3v-4a3 3 0 013 3h0a3 3 0 003-3V8a1 1 0 00-1-1z"/></svg>
          <span class="card-title" style="margin-left:8px">Modules</span>
          <span style="margin-left:auto;font-size:11px;color:var(--text-dim)">Open →</span>
        </div>
        <p style="font-size:12px;color:var(--text-secondary);margin:0">
          Install and manage n8n Agency community modules. Extend the platform with new views, integrations, and tools.
        </p>
      </div>
    </div>
  `;
}

// Edition chip from the stored capability record, plus a Refresh action.
function _capabilityChip(inst) {
  const caps = inst.capabilities;
  const refresh = `<button class="btn btn-sm btn-ghost" style="padding:0 4px;font-size:11px" title="Re-probe edition, key scopes and licensed endpoints"
      onclick="window.__instRefreshCaps('${jsStr(inst.id)}','${jsStr(inst.name)}')">Refresh</button>`;
  if (!caps) {
    return `<span class="pill pill-neutral" style="font-size:9px;margin-left:4px" title="Capabilities not probed yet">Unprobed</span>${refresh}`;
  }
  const features = Object.entries(caps.features || {}).filter(([, on]) => on).map(([k]) => k.replace(/_/g, ' '));
  const lines = [
    caps.version ? `n8n ${caps.version}` : 'n8n version unknown',
    features.length ? `Native: ${features.join(', ')}` : 'No licensed endpoints reachable',
    ...(caps.notes || []),
    caps.probed_at ? `Probed ${caps.probed_at}` : '',
  ].filter(Boolean);
  const cls = caps.licensed ? 'pill-info' : 'pill-neutral';
  const label = caps.licensed ? 'Enterprise' : 'Community';
  return `<span class="pill ${cls}" style="font-size:9px;margin-left:4px" title="${attr(lines.join('\n'))}">${label}</span>${refresh}`;
}

// Expose so other views can navigate to a settings tab via window.__goSettings.
window.__goSettings = window.__goSettings || ((tab) => {
  if (window.__nav) window.__nav('settings');
  setTimeout(() => { if (window.__settingsTab) window.__settingsTab(tab); }, 100);
});
