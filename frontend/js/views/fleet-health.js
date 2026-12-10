/**
 * Fleet — workflow health, errors and model spend across ALL n8n instances.
 *
 * Five tabs (Load, Spend and Models are at the end of this file):
 *  - Health: live parallel fan-out per instance (workflows, error rate, unhealthy
 *    workflows) with a combined roll-up. A degraded/unreachable instance is shown,
 *    not fatal.
 *  - Errors: every collected error across all instances in one list
 *    (GET /api/errors?instance_id=all), badged by client. The errors store is
 *    already cross-instance, so this is a unified view, not per-instance.
 *
 * Read-only operator convenience for the "one client becomes ten" case; the
 * per-client access/audit governance layer is an enterprise concern, not this.
 */

import { api, get, put, del, cachedGet, hasCached, mountFreshness } from '../api.js';
import { esc, attr, safeUrl } from '../lib/html.js';
import { filterBar, wireFilter, filterState, searchText, THRESHOLD } from '../lib/listfilter.js';
import { ageText, chart as queueChart, getWindow, latencyText, restartsText, setWindow, windowLabel, windowSelect, workersChart } from './queues.js';

let _tab = 'health';
let _instMap = {};
let _spendDays = 30;
const TILE_SPEND_DAYS = 30;

// ── Model spend (LLM Cost > Attributed, scoped to the workspace) ─────────────

const usd = n => (n >= 100 ? `$${Math.round(n).toLocaleString()}` : n >= 1 ? `$${n.toFixed(2)}` : n > 0 ? `$${n.toFixed(n < 0.01 ? 4 : 3)}` : '$0');
const compact = n => (n >= 1e6 ? `${(n / 1e6).toFixed(1)}M` : n >= 1e3 ? `${(n / 1e3).toFixed(1)}k` : `${Math.round(n || 0)}`);

// One figure for an instance tile. A billed figure from a linked spend source wins over the token estimate.
// Unpriced calls are never shown as $0.
function spendFigure(r, billed) {
  if (billed && billed.mtd !== null && billed.mtd !== undefined) {
    return { text: `${usd(billed.mtd)}${billed.estimated ? '<span style="font-size:10px;opacity:0.6;margin-left:3px">est</span>' : ''}`, dim: false, label: 'billed · this month',
             title: `Billed by ${billed.sources.map(s => s.name).join(', ')}: today ${usd(billed.today || 0)}, this week ${usd(billed.d7 || 0)}, this month ${usd(billed.mtd)}` };
  }
  if (!r || !r.calls) return { text: 'no data', dim: true, title: 'No model call was read for this window' };
  const local = r.localCalls || 0;
  if (local >= r.calls) return { text: 'local', dim: true, title: `${r.calls} calls on a local model, no charge` };
  if (r.unpricedCalls + local >= r.calls) return { text: 'unpriced', dim: true, title: `${r.unpricedCalls} calls on a model with no price in the price book${local ? `, ${local} on a local model` : ''}` };
  const part = `${r.unpricedCalls ? `, ${r.unpricedCalls} of ${r.calls} calls unpriced` : ''}${local ? `, ${local} on a local model at no charge` : ''}`;
  return { text: `${usd(r.cost)}${r.estimated ? '<span style="font-size:10px;opacity:0.6;margin-left:3px">est</span>' : ''}`, dim: false,
           title: `${r.calls} calls, tokens times the price book${r.estimated ? ', part estimated' : ''}${part}` };
}

async function loadSpend(days) {
  try {
    const d = await get(`/api/llm-cost/attributed?days=${days}&tz_offset_min=${-new Date().getTimezoneOffset()}`);
    return d.otel && d.otel.available ? { ...d.otel, billed: d.billedByInstance || [] } : null;
  } catch { return null; }
}

function rateColor(rate) {
  if (rate >= 20) return 'var(--error)';
  if (rate >= 5) return 'var(--warning)';
  return 'var(--success)';
}

// ── Health tab ────────────────────────────────────────────────────────────────

function instanceCard(inst, spend) {
  if (!inst.reachable) {
    return `
      <div style="background:var(--bg-panel);border:1px solid var(--border-dim);border-radius:var(--radius-lg);padding:16px">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px">
          <strong style="font-size:14px">${esc(inst.name || inst.id)}</strong>
          <span class="badge" style="background:var(--error-glow);color:var(--error);border:1px solid var(--error);font-size:11px">${esc(inst.error || 'unreachable')}</span>
        </div>
        <div style="font-size:12px;opacity:0.6;margin-top:6px">No data. Check this instance's URL and API key under Instances.</div>
      </div>`;
  }
  const color = inst.color || 'var(--text-dim)';
  const rc = rateColor(inst.error_rate);
  const unhealthy = (inst.unhealthy || []).map(w =>
    `<div style="display:flex;justify-content:space-between;gap:8px;font-size:12px;padding:2px 0">
       <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(w.name)}</span>
       <span style="color:var(--error);flex-shrink:0">${esc(w.errors)} err</span>
     </div>`).join('');
  return `
    <div style="background:var(--bg-panel);border:1px solid var(--border-dim);border-radius:var(--radius-lg);padding:16px">
      <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:10px">
        <strong style="font-size:14px;display:flex;align-items:center;gap:8px"><span class="status-dot" style="background:${attr(color)}" aria-hidden="true"></span>${esc(inst.name || inst.id)}${inst.active ? ' <span style="font-size:10px;opacity:0.55;font-weight:400">active</span>' : ''}</strong>
        ${inst.login_url ? `<a href="${attr(safeUrl(inst.login_url))}" target="_blank" style="font-size:11px;color:var(--accent-text)">open ↗</a>` : ''}
      </div>
      <div style="display:grid;grid-template-columns:repeat(${spend ? 4 : 3},1fr);gap:8px;text-align:center">
        <div><div style="font-size:20px;font-weight:500">${esc(inst.workflows_active)}/${esc(inst.workflows_total)}</div><div style="font-size:11px;opacity:0.6">active</div></div>
        <div><div style="font-size:20px;font-weight:500;color:${rc}">${esc(inst.error_rate)}%</div><div style="font-size:11px;opacity:0.6">error rate</div></div>
        <div><div style="font-size:20px;font-weight:500">${esc(inst.exec_total)}</div><div style="font-size:11px;opacity:0.6">recent runs</div></div>
        ${spend ? `<div title="${attr(spend.title)}"><div style="font-size:${spend.dim ? 13 : 20}px;line-height:24px;white-space:nowrap;font-weight:500;${spend.dim ? 'opacity:0.55' : ''}">${spend.text}</div><div style="font-size:11px;opacity:0.6;white-space:nowrap">${spend.label || `spend · ${TILE_SPEND_DAYS} d`}</div></div>` : ''}
      </div>
      ${unhealthy ? `<div style="border-top:1px solid var(--border-dim);margin-top:10px;padding-top:8px"><div style="font-size:10px;text-transform:uppercase;font-family:var(--font-mono);letter-spacing:0.5px;opacity:0.5;margin-bottom:4px">Unhealthy workflows</div>${unhealthy}</div>` : ''}
    </div>`;
}

// A row contributed by a community module (Proxmox cluster, etc). Same visual
// language as an instance card so the pane reads as one fleet, not two lists.
function moduleRowCard(row) {
  const name = row.label || row.id || row.module_name || row.module || 'unknown';
  const badge = row.module_name || row.module || '';
  if (row.reachable === false) {
    return `
      <div style="background:var(--bg-panel);border:1px solid var(--border-dim);border-radius:var(--radius-lg);padding:16px">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px">
          <strong style="font-size:14px">${esc(name)}</strong>
          <span class="badge" style="background:var(--error-glow);color:var(--error);border:1px solid var(--error);font-size:11px">${esc(row.error || 'unreachable')}</span>
        </div>
        ${badge ? `<div style="font-size:11px;opacity:0.5;margin-top:6px">${esc(badge)}</div>` : ''}
      </div>`;
  }
  const statusPill = { ok: 'pill-success', healthy: 'pill-success', warn: 'pill-warning', degraded: 'pill-warning', error: 'pill-error', down: 'pill-error' }[String(row.status || '').toLowerCase()] || 'pill-neutral';
  const metrics = (row.metrics || []).map(m =>
    `<div><div style="font-size:20px;font-weight:500">${esc(m.value)}</div><div style="font-size:11px;opacity:0.6">${esc(m.label)}</div></div>`).join('');
  return `
    <div style="background:var(--bg-panel);border:1px solid var(--border-dim);border-radius:var(--radius-lg);padding:16px">
      <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:10px">
        <strong style="font-size:14px">${esc(name)}${badge ? ` <span style="font-size:10px;opacity:0.55;font-weight:400">${esc(badge)}</span>` : ''}</strong>
        ${row.status ? `<span class="pill ${statusPill}">${esc(row.status)}</span>` : ''}
        ${row.detail_url ? `<a href="${attr(safeUrl(row.detail_url))}" target="_blank" style="font-size:11px;color:var(--accent-text)">open ↗</a>` : ''}
      </div>
      ${metrics ? `<div style="display:grid;grid-template-columns:repeat(${Math.min((row.metrics || []).length, 3)},1fr);gap:8px;text-align:center">${metrics}</div>` : ''}
    </div>`;
}

async function loadModuleContributions(content) {
  // Additive and non-fatal: the n8n fleet is the pane, module rows enrich it.
  let data;
  try {
    data = await get('/api/modules/fleet-health');
  } catch {
    return;
  }
  const rows = (data && data.rows) || [];
  if (!rows.length) return;
  const section = document.createElement('div');
  section.style.marginTop = '20px';
  section.innerHTML = `
    <div style="font-size:11px;text-transform:uppercase;font-family:var(--font-mono);letter-spacing:0.5px;opacity:0.5;margin-bottom:8px">Modules</div>
    <div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));gap:12px">${rows.map(moduleRowCard).join('')}</div>`;
  content.appendChild(section);
}

let _forceNext = false;

function fhTags(i) {
  if (!i.reachable) return 'unreachable';
  return (i.error_rate > 0 || (i.unhealthy || []).length) ? 'errors' : 'healthy';
}

// The first screen of a large fleet: this many instances are read before the full fan-out returns.
const FIRST_PAINT = 12;
let _healthRun = 0;

async function loadHealth(content) {
  const state = filterState(content, 'fh-inst');
  content.innerHTML = '<div class="spinner"></div>';
  const force = _forceNext;
  _forceNext = false;
  const run = ++_healthRun;
  const current = () => run === _healthRun && content.isConnected;
  try {
    // A revisit paints the last roll-up at once; the per-instance fan-out refreshes in the background.
    const health = cachedGet('/api/n8n/fleet/health', {
      force,
      onUpdate: () => loadHealth(content),
      live: () => content.isConnected && window.__currentView === 'fleet',
    });
    const spendP = loadSpend(TILE_SPEND_DAYS);
    // Set when the full health read answers, whatever the spend read is doing: a late first screen then stays away.
    let healthDone = false;
    health.then(() => { healthDone = true; }, () => {});
    // Nothing cached: paint the first instances while the whole fleet and the spend read are still loading.
    // Refresh asks the server to skip its health cache for these too (the loads are shared with the full read).
    if (force || !hasCached('/api/n8n/fleet/health')) {
      const firstUrl = `/api/n8n/fleet/health?limit=${FIRST_PAINT}`;
      (force ? api(firstUrl, { headers: { 'Cache-Control': 'no-cache' } }) : get(firstUrl)).then(first => {
        if (current() && first.partial && !healthDone) paintHealth(content, first, null, state);
      }).catch(() => {});
    }
    const [data, spend] = await Promise.all([health, spendP]);
    if (!current()) return;
    // A search typed into the first screen carries over to the full list.
    paintHealth(content, data, spend, filterState(content, 'fh-inst') || state);
    mountFreshness(document.getElementById('fleet-fresh'), '/api/n8n/fleet/health');
    await loadModuleContributions(content);
  } catch (e) {
    if (current()) content.innerHTML = `<div class="error-banner">Failed to load fleet health: ${esc(e.message)}</div>`;
  }
}

// One render of the Health tab. `data.partial` is the first screen: the first FIRST_PAINT instances, fleet totals pending.
function paintHealth(content, data, spend, state) {
  const partial = !!data.partial;
  const t = data.totals || {};
  const spendBy = spend ? Object.fromEntries(spend.byInstance.map(r => [r.key, r])) : null;
  const billedBy = spend ? Object.fromEntries(spend.billed.map(r => [r.instanceId, r])) : {};
  const insts = [...(data.instances || [])];
  // A fleet reads worst first: unreachable, then the highest error rate.
  if (insts.length >= THRESHOLD) {
    const rank = { unreachable: 0, errors: 1, healthy: 2 };
    insts.sort((a, b) => rank[fhTags(a)] - rank[fhTags(b)] || (b.error_rate || 0) - (a.error_rate || 0));
  }
  const tagCount = (tag) => insts.filter(i => fhTags(i) === tag).length;
  _instMap = Object.fromEntries(insts.map(i => [i.id, { name: i.name || i.id, color: i.color || 'var(--accent)' }]));
  if (!insts.length) {
    content.innerHTML = `<div style="opacity:0.6;font-size:13px">No instances configured. Add one under Instances.</div>`;
    return;
  }
  const trc = rateColor(t.error_rate || 0);
  const wait = '<span style="opacity:0.4">…</span>';
  const cells = partial ? [
    ['Instances', `${data.in_scope}`, 'loading health'],
    ['Workflows', wait, 'active'],
    ['Error rate', wait, 'recent runs'],
    ['Runs', wait, 'sampled'],
  ] : [
    ['Instances', `${t.reachable}/${t.instances}`, 'reachable'],
    ['Workflows', `${t.workflows_active}/${t.workflows_total}`, 'active'],
    ['Error rate', `<span style="color:${trc}">${t.error_rate}%</span>`, 'recent runs'],
    ['Runs', `${t.exec_total}`, 'sampled'],
  ];
  if (spend) {
    // Billed where a source is linked, the token estimate for the rest. Same rule as the tiles.
    const rest = spend.byInstance.filter(r => !billedBy[r.key]);
    const total = spend.billed.reduce((a, r) => a + (r.mtd || 0), 0) + rest.reduce((a, r) => a + r.cost, 0);
    const est = rest.some(r => r.estimated && r.cost > 0);
    cells.push(['Model spend', `${usd(total)}${est ? '<span style="font-size:10px;opacity:0.6;margin-left:3px">est</span>' : ''}`,
      spend.billed.length ? `billed this month + ${TILE_SPEND_DAYS} d read` : `${TILE_SPEND_DAYS} days`]);
  } else if (partial) {
    cells.push(['Model spend', wait, `${TILE_SPEND_DAYS} days`]);
  }
  const more = partial ? `<div style="font-size:12px;opacity:0.6;margin:10px 0 0;display:flex;gap:8px;align-items:center">
    <span class="spinner" style="width:12px;height:12px;margin:0"></span>Showing the first ${insts.length} of ${data.in_scope} instances. Loading the rest…</div>` : '';
  content.innerHTML = `
    <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin-bottom:16px">
      ${cells.map(([k, v, sub]) => `
        <div style="background:var(--bg-panel);border:1px solid var(--border-dim);border-radius:var(--radius);padding:12px;text-align:center">
          <div style="font-size:22px;font-weight:500">${v}</div>
          <div style="font-size:11px;opacity:0.6">${esc(k)} · ${esc(sub)}</div>
        </div>`).join('')}
    </div>
    ${filterBar('fh-inst', insts.length, { placeholder: 'Search instances', statuses: [['', 'Every instance'],
      ['unreachable', `Unreachable (${tagCount('unreachable')})`], ['errors', `With errors (${tagCount('errors')})`], ['healthy', `Healthy (${tagCount('healthy')})`]] })}
    <div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));gap:12px">${insts.map(i => `<div class="fh-card" data-search="${attr(searchText(i.name || i.id))}" data-status="${fhTags(i)}">${
      instanceCard(i, spendBy ? spendFigure(spendBy[i.id], billedBy[i.id]) : null)}</div>`).join('')}</div>${more}`;
  wireFilter(content, 'fh-inst', '.fh-card', { page: 48, state });
}

// ── Errors tab ────────────────────────────────────────────────────────────────

function errorRow(e) {
  const inst = _instMap[e.instance_id] || {};
  const base = (inst.n8nUrl || '').replace(/\/$/, '');
  const n8nUrl = e.execution_id && e.workflow_id && base
    ? `${base}/workflow/${encodeURIComponent(e.workflow_id)}/executions/${encodeURIComponent(e.execution_id)}` : '';
  const silent = e.error_type === 'Silent failure';
  const when = e.occurred_at ? new Date(String(e.occurred_at).replace(' ', 'T') + 'Z').toLocaleString() : '';
  return `
    <div style="background:var(--bg-panel);border:1px solid var(--border-dim);border-radius:var(--radius);padding:12px">
      <div style="display:flex;justify-content:space-between;gap:8px;align-items:center">
        <span style="display:flex;gap:8px;align-items:center;min-width:0">
          <span style="display:inline-flex;align-items:center;gap:6px;font-size:11px;padding:2px 8px;border-radius:var(--radius-sm);background:var(--bg-input);color:var(--text-secondary);font-family:var(--font-mono)"><span class="status-dot" style="width:6px;height:6px;background:${attr(inst.color || 'var(--text-dim)')}" aria-hidden="true"></span>${esc(inst.name || e.instance_id || 'no instance')}</span>
          ${silent ? '<span style="font-size:9px;font-weight:500;text-transform:uppercase;font-family:var(--font-mono);color:var(--warning)">Silent</span>' : ''}
          <strong style="font-size:13px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(e.workflow_name)}</strong>
        </span>
        <span style="font-size:11px;opacity:0.6;flex-shrink:0">${esc(when)}</span>
      </div>
      <div style="font-size:12px;opacity:0.8;margin-top:4px">${esc(e.node_name ? e.node_name + ': ' : '')}${esc(e.error_message)}</div>
      ${n8nUrl ? `<a href="${attr(safeUrl(n8nUrl))}" target="_blank" rel="noopener" style="font-size:11px;color:var(--accent-text)">Open in n8n ↗</a>` : ''}
    </div>`;
}

async function loadErrors(content) {
  content.innerHTML = '<div class="spinner"></div>';
  try {
    const inst = await get('/api/n8n/instances').catch(() => ({ instances: [] }));
    _instMap = Object.fromEntries((inst.instances || []).map(i =>
      [i.id, { name: i.name || i.id, color: i.color || 'var(--accent)', n8nUrl: i.login_url || i.url || '' }]));
    const data = await get('/api/errors?instance_id=all&limit=100');
    const errors = data.errors || [];
    const header = `<div style="font-size:12px;opacity:0.65;margin-bottom:10px">${errors.length} recent error${errors.length === 1 ? '' : 's'} across all instances · ${esc(data.count_24h || 0)} in the last 24h</div>`;
    if (!errors.length) {
      content.innerHTML = header + `<div style="opacity:0.6;font-size:13px">No errors collected. Errors flow in once an instance's global error handler is installed (Settings > Error Handler).</div>`;
      return;
    }
    content.innerHTML = header
      + `<div class="errors-list" style="display:flex;flex-direction:column;gap:8px">${errors.map(errorRow).join('')}</div>`;
  } catch (e) {
    content.innerHTML = `<div class="error-banner">Failed to load errors: ${esc(e.message)}</div>`;
  }
}

// ── Spend tab ─────────────────────────────────────────────────────────────────

const TH = 'text-align:left;font-size:10px;text-transform:uppercase;font-family:var(--font-mono);letter-spacing:0.5px;opacity:0.55;font-weight:500;padding:6px 10px;border-bottom:1px solid var(--border-dim);white-space:nowrap';
const TD = 'padding:7px 10px;border-bottom:1px solid var(--border-dim);font-size:12px;vertical-align:top';
const NUM = ';text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap';

function spendTable(title, note, heads, rows) {
  return `
    <div style="background:var(--bg-panel);border:1px solid var(--border-dim);border-radius:var(--radius);padding:14px;margin-top:12px;overflow-x:auto">
      <div style="display:flex;justify-content:space-between;align-items:baseline;gap:12px;margin-bottom:8px">
        <strong style="font-size:13px">${esc(title)}</strong><span style="font-size:11px;opacity:0.55">${esc(note)}</span>
      </div>
      ${rows.length ? `<table style="width:100%;border-collapse:collapse"><thead><tr>${heads.map(([h, right]) => `<th style="${TH}${right ? NUM : ''}">${esc(h)}</th>`).join('')}</tr></thead><tbody>${rows.join('')}</tbody></table>`
        : '<div style="font-size:12px;opacity:0.6">No model call was read for this window.</div>'}
    </div>`;
}

const numCells = r => `
  <td style="${TD}${NUM}">${esc(r.calls.toLocaleString())}</td>
  <td style="${TD}${NUM}">${esc(compact(r.tokensIn))}</td>
  <td style="${TD}${NUM}">${esc(compact(r.tokensOut))}</td>
  <td style="${TD}${NUM}" title="${attr(spendFigure(r).title)}">${spendFigure(r).text}</td>`;

async function loadSpendTab(content) {
  content.innerHTML = '<div class="spinner"></div>';
  const [spend, instData] = await Promise.all([loadSpend(_spendDays), get('/api/n8n/instances').catch(() => ({ instances: [] }))]);
  const picker = `<select id="fleet-spend-days" title="Window" style="width:auto;padding:4px 26px 4px 10px;font-size:12px">${[1, 7, 30, 90].map(d => `<option value="${d}"${d === _spendDays ? ' selected' : ''}>Last ${d === 1 ? '24 hours' : `${d} days`}</option>`).join('')}</select>`;
  if (!spend) {
    content.innerHTML = `<div style="opacity:0.7;font-size:13px">Model spend is not available. It needs LLM Cost and Observe switched on (Settings > Features).</div>`;
    return;
  }
  const insts = instData.instances || [];
  const seen = new Set(spend.byInstance.map(r => r.key));
  const billedBy = Object.fromEntries(spend.billed.map(r => [r.instanceId, r]));
  const billedMtd = spend.billed.reduce((a, r) => a + (r.mtd || 0), 0);
  const billedCell = id => {
    const b = billedBy[id];
    return b ? `<td style="${TD}${NUM}" title="${attr(`${b.sources.map(s => s.name).join(', ')}: today ${usd(b.today || 0)}, this week ${usd(b.d7 || 0)}, total ${usd(b.total || 0)}`)}">${usd(b.mtd || 0)}</td>` : `<td style="${TD}${NUM};opacity:0.45">no source</td>`;
  };
  const sum = k => spend.byInstance.reduce((a, r) => a + (r[k] || 0), 0);
  const unpriced = sum('unpricedCalls');
  const localCalls = sum('localCalls');
  const cells = [
    ['Billed', spend.billed.length ? usd(billedMtd) : 'no source', spend.billed.length ? `this month, ${spend.billed.length} of ${insts.length} instances linked` : 'link a spend source to an instance'],
    ['Read from executions', usd(spend.total), `last ${_spendDays === 1 ? '24 hours' : `${_spendDays} days`}`],
    ['Model calls', sum('calls').toLocaleString(), [unpriced ? `${unpriced.toLocaleString()} unpriced` : '', localCalls ? `${localCalls.toLocaleString()} local` : ''].filter(Boolean).join(' · ') || 'all priced'],
    ['Tokens in', compact(sum('tokensIn')), 'prompt'],
    ['Tokens out', compact(sum('tokensOut')), 'completion'],
    ['Instances', `${seen.size}/${insts.length}`, 'with model calls read'],
  ];
  const byInstance = [
    ...spend.byInstance.map(r => `<tr><td style="${TD}"><strong>${esc(r.name)}</strong></td>${numCells(r)}${billedCell(r.key)}</tr>`),
    ...insts.filter(i => !seen.has(i.id)).map(i => `<tr><td style="${TD}"><strong>${esc(i.name)}</strong></td><td style="${TD};opacity:0.55" colspan="4">no data: no model call read from this instance in the window</td>${billedCell(i.id)}</tr>`),
  ];
  const money = v => (v === null || v === undefined ? '<span style="opacity:0.45">--</span>' : usd(v));
  const billedRows = spend.billed.flatMap(b => [
    ...b.sources.map(s => `<tr><td style="${TD}"><strong>${esc(b.name)}</strong></td><td style="${TD}">${esc(s.name)} <span style="opacity:0.55">· ${esc(s.provider)}</span></td>
      <td style="${TD}${NUM}">${money(s.today)}</td><td style="${TD}${NUM}">${money(s.d7)}</td><td style="${TD}${NUM}">${money(s.mtd)}</td><td style="${TD}${NUM}">${money(s.total)}</td></tr>`),
    ...(b.sources.length > 1 ? [`<tr><td style="${TD}"></td><td style="${TD};opacity:0.7">${esc(b.name)} total, ${b.sources.length} sources</td>
      <td style="${TD}${NUM}"><strong>${money(b.today)}</strong></td><td style="${TD}${NUM}"><strong>${money(b.d7)}</strong></td><td style="${TD}${NUM}"><strong>${money(b.mtd)}</strong></td><td style="${TD}${NUM}"><strong>${money(b.total)}</strong></td></tr>`] : []),
    ...(b.unlinkedProviders.length ? [`<tr><td style="${TD}"></td><td style="${TD};color:var(--warning)" colspan="5">${esc(b.name)} also called ${esc(b.unlinkedProviders.join(', '))}, and no source for that is linked. The billed total above is partial.</td></tr>`] : []),
  ]);
  const byWorkflow = spend.byWorkflow.map(r => `<tr>
    <td style="${TD}"><strong>${esc(r.workflowName)}</strong><div style="font-size:11px;opacity:0.55">${esc(r.instanceName)}</div></td>
    <td style="${TD}">${(r.models || []).map(m => `<div style="font-family:var(--font-mono);font-size:11px;white-space:nowrap">${esc(m.model)} <span style="opacity:0.55">· ${esc(m.calls.toLocaleString())}</span></div>`).join('')}</td>
    ${numCells(r)}</tr>`);
  // Agency cannot tell a local model from its name: the operator marks it, once, for the whole install.
  const isLocal = r => r.calls > 0 && (r.localCalls || 0) >= r.calls;
  const localBtn = r => (isLocal(r)
    ? `<button class="btn btn-sm btn-ghost fleet-local" data-model="${attr(r.key)}" data-local="0" style="font-size:11px" title="Stop treating this model as local">not local</button>`
    : r.unpricedCalls > 0 ? `<button class="btn btn-sm btn-ghost fleet-local" data-model="${attr(r.key)}" data-local="1" style="font-size:11px" title="Served on your own hardware: no charge">mark local</button>` : '');
  const byModel = spend.byModel.map(r => `<tr><td style="${TD};font-family:var(--font-mono);font-size:11px">${esc(r.key)}</td>${numCells(r)}<td style="${TD}${NUM}">${localBtn(r)}</td></tr>`);
  const nums = [['Calls', 1], ['Tokens in', 1], ['Tokens out', 1], ['Spend', 1]];
  content.innerHTML = `
    <div style="display:flex;justify-content:space-between;align-items:center;gap:12px;margin-bottom:12px">
      <span style="font-size:12px;opacity:0.65">Billed is what the provider reports for a key linked to an instance. Read spend is tokens times the price book, per model call read from each instance; it is not an invoice, and "est" marks it as priced by Agency. Where n8n reports only a token estimate, output on tool-calling turns is undercounted.</span>
      ${picker}
    </div>
    <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px">
      ${cells.map(([k, v, sub]) => `
        <div style="background:var(--bg-panel);border:1px solid var(--border-dim);border-radius:var(--radius);padding:12px;text-align:center">
          <div style="font-size:22px;font-weight:500">${v}</div>
          <div style="font-size:11px;opacity:0.6">${esc(k)} · ${esc(sub)}</div>
        </div>`).join('')}
    </div>
    ${spendTable('By instance', 'billed comes from a spend source linked to the instance (LLM Cost > Sources)', [['Instance'], ...nums.slice(0, 3), ['Read spend', 1], ['Billed, this month', 1]], byInstance)}
    ${spend.billed.length ? spendTable('Billed by source', 'one row per provider key linked to an instance', [['Instance'], ['Source'], ['Today', 1], ['This week', 1], ['This month', 1], ['All time', 1]], billedRows) : ''}
    ${spendTable('By workflow', 'models each workflow called, with calls', [['Workflow'], ['Models'], ...nums], byWorkflow)}
    ${spendTable('By model', 'a model served on your own hardware can be marked local', [['Model'], ...nums, ['', 1]], byModel)}`;
  content.querySelectorAll('.fleet-local').forEach(b => {
    b.onclick = async () => {
      b.disabled = true;
      try {
        if (b.dataset.local === '1') await put('/api/llm-cost/pricing/overrides', { model: b.dataset.model, in: 0, out: 0, local: true });
        else await del(`/api/llm-cost/pricing/overrides/${encodeURIComponent(b.dataset.model)}`);
      } catch (e) { b.textContent = e.message || 'failed'; return; }
      loadSpendTab(content);
    };
  });
  content.querySelector('#fleet-spend-days').onchange = e => { _spendDays = Number(e.target.value); loadSpendTab(content); };
}

// ── Load tab (queues and workers across the fleet) ───────────────────────────

// Sum per-instance series into one fleet series: the last value each instance reported in a time bucket.
function fleetSeries(seriesList, since, key, fields) {
  const now = Date.now() / 1000;
  const n = 160;
  const step = Math.max(1, (now - since) / n);
  const perInst = seriesList.map(s => {
    const b = new Array(n).fill(null);
    for (const pt of s[key] || []) {
      const i = Math.min(n - 1, Math.max(0, Math.floor((pt.ts - since) / step)));
      b[i] = pt;
    }
    return b;
  });
  const out = [];
  const last = perInst.map(() => null);
  for (let i = 0; i < n; i++) {
    let any = false;
    perInst.forEach((b, j) => { if (b[i]) { last[j] = b[i]; any = true; } });
    if (!any || !last.some(Boolean)) continue;
    const row = { ts: since + (i + 0.5) * step };
    for (const f of fields) row[f] = last.reduce((a, v) => a + ((v && v[f]) || 0), 0);
    out.push(row);
  }
  return out;
}

const pill = (text, c) => `<span style="font-family:var(--font-mono);font-size:10px;text-transform:uppercase;letter-spacing:0.4px;padding:2px 6px;border-radius:var(--radius);border:1px solid ${c};color:${c};white-space:nowrap">${esc(text)}</span>`;

async function loadLoadTab(content) {
  content.innerHTML = '<div class="spinner"></div>';
  const hours = getWindow();
  const since = Date.now() / 1000 - hours * 3600;
  let cards, insts;
  try {
    const [q, i] = await Promise.all([get('/api/queues/instances'), get('/api/n8n/instances').catch(() => ({ instances: [] }))]);
    cards = q.instances || [];
    insts = i.instances || [];
  } catch (e) {
    content.innerHTML = `<div style="opacity:0.7;font-size:13px">Load is not available: ${esc(e.message)}. It needs Workers switched on (Settings > Features).</div>`;
    return;
  }
  const series = await Promise.all(cards.map(c =>
    get(`/api/queues/instances/${encodeURIComponent(c.instance_id)}/series?hours=${hours}`).catch(() => ({ points: [], workers: [], since }))));
  const val = (c, k) => c.counts?.[k]?.value;
  const pool = c => (c.workers || []).filter(w => w.role === 'worker');
  const ready = c => pool(c).filter(w => w.ready).length;
  const capacity = c => (c.worker_concurrency ? ready(c) * c.worker_concurrency : null);
  const sum = f => cards.reduce((a, c) => a + (f(c) || 0), 0);
  const totalReady = sum(ready), totalPool = sum(c => pool(c).length);
  const totalActive = sum(c => val(c, 'active')), totalWaiting = sum(c => val(c, 'waiting'));
  const totalCap = cards.every(c => capacity(c) !== null) ? sum(capacity) : null;
  const usePct = (a, cap) => (cap ? `${Math.min(999, Math.round((100 * (a || 0)) / cap))}%` : '--');
  const single = insts.filter(i => !cards.some(c => c.instance_id === i.id));
  const cells = [
    ['Queue-mode instances', `${cards.length}/${insts.length}`, `${single.length} run as a single process`],
    ['Workers', `<span style="color:${totalReady < totalPool ? 'var(--warning)' : 'var(--success)'}">${totalReady}/${totalPool}</span>`, 'ready'],
    ['Jobs running', `${totalActive}`, totalCap ? `of ${totalCap} slots · ${usePct(totalActive, totalCap)} used` : 'across the fleet'],
    ['Jobs waiting', `<span style="color:${totalWaiting ? 'var(--warning)' : 'inherit'}">${totalWaiting}</span>`, 'in every queue'],
    ['Failed', `${sum(c => val(c, 'failed'))}`, 'since each instance started'],
  ];
  const instRows = cards.map(c => {
    const cap = capacity(c);
    const alerts = (c.alerts || []).length;
    return `<tr>
      <td style="${TD}"><strong>${esc(c.instance_name)}</strong><div style="font-size:11px;opacity:0.55">${esc(c.topology_summary || c.runtime || '')}</div></td>
      <td style="${TD}">${pill(`${ready(c)}/${pool(c).length} ready`, ready(c) < pool(c).length ? 'var(--warning)' : 'var(--success)')}${alerts ? ` ${pill(`${alerts} alert${alerts > 1 ? 's' : ''}`, 'var(--error)')}` : ''}</td>
      <td style="${TD}${NUM}">${esc(val(c, 'waiting') ?? '--')}</td>
      <td style="${TD}${NUM}">${esc(val(c, 'active') ?? '--')}</td>
      <td style="${TD}${NUM}">${cap ? `${cap} · ${usePct(val(c, 'active'), cap)}` : '<span style="opacity:0.45">--</span>'}</td>
      <td style="${TD}${NUM}">${esc(val(c, 'failed') ?? '--')}</td>
      <td style="${TD}${NUM}">${esc((val(c, 'completed') ?? '--').toLocaleString())}</td></tr>`;
  });
  const workerRows = cards.flatMap(c => (c.workers || []).map(w => `<tr>
      <td style="${TD};font-family:var(--font-mono);font-size:11px">${esc(w.member)}</td>
      <td style="${TD}">${esc(c.instance_name)}</td>
      <td style="${TD}">${esc(w.role)}</td>
      <td style="${TD}">${pill(w.healthy ? 'up' : 'down', w.healthy ? 'var(--success)' : 'var(--error)')} ${pill(w.ready ? 'ready' : 'not ready', w.ready ? 'var(--success)' : 'var(--warning)')}</td>
      <td style="${TD}${NUM}">${latencyText(w)}</td>
      <td style="${TD}${NUM}">${restartsText(w)}</td>
      <td style="${TD}${NUM}">${esc(ageText(w.started_at)) || '<span style="opacity:0.45">--</span>'}</td>
      <td style="${TD};opacity:0.7">${esc(w.error || '')}</td></tr>`));
  const fleetPoints = fleetSeries(series, since, 'points', ['waiting', 'active']);
  const fleetWorkers = fleetSeries(series, since, 'workers', ['listed', 'ready']);
  content.innerHTML = `
    <div style="display:flex;justify-content:space-between;align-items:center;gap:12px;margin-bottom:12px">
      <span style="font-size:12px;opacity:0.65">Queues and worker pools of every queue-mode instance in this workspace. Slots are ready workers times the configured concurrency. Agency does not read CPU or memory per worker.</span>
      <span style="display:flex;gap:8px;align-items:center">${windowSelect('fleet-load-window')}<button class="btn btn-sm btn-ghost" id="fleet-load-detail" style="white-space:nowrap">Workers →</button></span>
    </div>
    <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px">
      ${cells.map(([k, v, sub]) => `
        <div style="background:var(--bg-panel);border:1px solid var(--border-dim);border-radius:var(--radius);padding:12px;text-align:center">
          <div style="font-size:22px;font-weight:500">${v}</div>
          <div style="font-size:11px;opacity:0.6">${esc(k)} · ${esc(sub)}</div>
        </div>`).join('')}
    </div>
    ${cards.length ? `<div style="background:var(--bg-panel);border:1px solid var(--border-dim);border-radius:var(--radius);padding:14px;margin-top:12px">
      <div style="display:flex;justify-content:space-between;align-items:baseline;margin-bottom:8px"><strong style="font-size:13px">Fleet load</strong><span style="font-size:11px;opacity:0.55">all queue-mode instances added together, last ${esc(windowLabel(hours))}</span></div>
      ${queueChart(fleetPoints, since)}${workersChart(fleetWorkers, since)}
    </div>` : ''}
    ${spendTable('By instance', 'now', [['Instance'], ['Pool'], ['Waiting', 1], ['Running', 1], ['Slots · used', 1], ['Failed', 1], ['Completed', 1]], instRows)}
    ${spendTable('Workers', `${workerRows.length} processes`, [['Member'], ['Instance'], ['Role'], ['State'], ['Latency', 1], ['Restarts', 1], ['Age', 1], ['Note']], workerRows)}
    ${single.length ? `<div style="font-size:12px;opacity:0.6;margin-top:12px">Single process, no queue or worker pool: ${esc(single.map(i => i.name).join(', '))}.</div>` : ''}`;
  content.querySelector('#fleet-load-window').onchange = e => { setWindow(Number(e.target.value)); loadLoadTab(content); };
  content.querySelector('#fleet-load-detail').onclick = () => window.__nav && window.__nav('queues');
}

// ── Models tab (model life cycle, from LLM Cost > Models) ────────────────────

const LEVEL_COLOR = { critical: 'var(--error)', error: 'var(--error)', warn: 'var(--warning)' };
const statusBadge = m => {
  const c = LEVEL_COLOR[m.level] || 'var(--text-muted)';
  return `<span style="font-family:var(--font-mono);font-size:10px;text-transform:uppercase;letter-spacing:0.4px;padding:2px 6px;border-radius:var(--radius);border:1px solid ${c};color:${c}">${esc(m.status)}</span>`;
};
const retires = m => {
  if (!m.retiresOn) return '<span style="opacity:0.45">--</span>';
  const d = m.daysLeft;
  const rel = d === null || d === undefined ? '' : d < 0 ? `${-d} days ago` : d === 0 ? 'today' : `in ${d} days`;
  return `${esc(m.retiresOn)}${rel ? ` <span style="opacity:0.6">· ${esc(rel)}</span>` : ''}`;
};

async function loadModelsTab(content) {
  content.innerHTML = '<div class="spinner"></div>';
  let v, instData;
  try {
    [v, instData] = await Promise.all([get('/api/llm-cost/lifecycle'), get('/api/n8n/instances').catch(() => ({ instances: [] }))]);
  } catch (e) {
    content.innerHTML = `<div style="opacity:0.7;font-size:13px">Model life cycle is not available: ${esc(e.message)}. It is part of LLM Cost (Settings > Features).</div>`;
    return;
  }
  // The address an operator's browser can open, not the one Agency reaches the instance on.
  const base = Object.fromEntries((instData.instances || []).map(i => [i.id, String(i.login_url || i.url || '').replace(/\/$/, '')]));
  const openLink = w => {
    const b = base[w.instanceId];
    const url = b && /^https?:/i.test(b) && !String(w.workflowId).includes(':') ? `${b}/workflow/${encodeURIComponent(w.workflowId)}` : '';
    return url ? `<a href="${attr(url)}" target="_blank" rel="noopener" style="font-size:11px;color:var(--accent-text);white-space:nowrap">Open in n8n ↗</a>` : '<span style="font-size:11px;opacity:0.45">no link</span>';
  };
  const risky = (v.models || []).filter(m => LEVEL_COLOR[m.level]).sort((a, b) => (a.daysLeft ?? 9e9) - (b.daysLeft ?? 9e9));
  const s = v.summary || {};
  const cells = [
    ['Workflows at risk', `<span style="color:${s.workflowsAtRisk ? 'var(--error)' : 'var(--success)'}">${s.workflowsAtRisk ?? 0}</span>`, `model retires within ${v.warnDays} days or already has`],
    ['Retired, still in use', `<span style="color:${s.retired ? 'var(--error)' : 'inherit'}">${s.retired ?? 0}</span>`, 'models'],
    ['Deprecated', `<span style="color:${s.deprecated ? 'var(--warning)' : 'inherit'}">${s.deprecated ?? 0}</span>`, 'models with a date'],
    ['Models in use', `${s.models ?? 0}`, `${s.active ?? 0} active · ${s.unknown ?? 0} unknown`],
    ['Untracked', `${s.untracked ?? 0}`, 'refs with no life cycle data'],
  ];
  const wfRows = risky.flatMap(m => m.workflows.map(w => `<tr>
      <td style="${TD}"><strong>${esc(w.workflowName || w.workflowId)}</strong>${w.active === false ? ' <span style="font-size:10px;opacity:0.55">inactive</span>' : ''}<div style="font-size:11px;opacity:0.55">${esc(w.instanceName || w.instanceId)}${(w.nodes || []).length ? ` · ${esc(w.nodes.join(', '))}` : ''}</div></td>
      <td style="${TD};font-family:var(--font-mono);font-size:11px">${esc(m.modelRaw)}<div style="opacity:0.55">${esc(m.platform)}</div></td>
      <td style="${TD}">${statusBadge(m)}</td>
      <td style="${TD};white-space:nowrap">${retires(m)}</td>
      <td style="${TD};font-family:var(--font-mono);font-size:11px">${m.replacement ? esc(m.replacement) : '<span style="opacity:0.45">none listed</span>'}</td>
      <td style="${TD}${NUM}">${w.calls ? esc(w.calls.toLocaleString()) : '<span style="opacity:0.45">not called</span>'}</td>
      <td style="${TD}${NUM}">${openLink(w)}</td></tr>`));
  const modelRows = risky.map(m => `<tr>
      <td style="${TD};font-family:var(--font-mono);font-size:11px">${esc(m.modelRaw)}</td>
      <td style="${TD}">${esc(m.platform)}</td>
      <td style="${TD}">${statusBadge(m)}</td>
      <td style="${TD};white-space:nowrap">${retires(m)}</td>
      <td style="${TD}${NUM}">${m.workflows.length}</td>
      <td style="${TD};font-family:var(--font-mono);font-size:11px">${m.replacement ? esc(m.replacement) : '<span style="opacity:0.45">none listed</span>'}</td>
      <td style="${TD}">${m.sourceUrl ? `<a href="${attr(safeUrl(m.sourceUrl))}" target="_blank" rel="noopener" style="font-size:11px;color:var(--accent-text)">notice ↗</a>` : ''}</td></tr>`);
  const scan = v.status?.scan || {};
  const when = scan.at ? new Date(scan.at * 1000).toLocaleString() : 'never';
  content.innerHTML = `
    <div style="display:flex;justify-content:space-between;align-items:center;gap:12px;margin-bottom:12px">
      <span style="font-size:12px;opacity:0.65">Every model the workflows in this workspace configure or call, checked against the providers' retirement dates. Last scan ${esc(when)}, ${scan.scanned ?? 0} of ${scan.instances ?? 0} instances.</span>
      <button class="btn btn-sm btn-ghost" id="fleet-models-detail" style="white-space:nowrap">Overrides and untracked in LLM Cost →</button>
    </div>
    <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px">
      ${cells.map(([k, val, sub]) => `
        <div style="background:var(--bg-panel);border:1px solid var(--border-dim);border-radius:var(--radius);padding:12px;text-align:center">
          <div style="font-size:22px;font-weight:500">${val}</div>
          <div style="font-size:11px;opacity:0.6">${esc(k)} · ${esc(sub)}</div>
        </div>`).join('')}
    </div>
    ${wfRows.length ? spendTable('Workflows at risk', 'soonest retirement first', [['Workflow'], ['Model'], ['Status'], ['Retires'], ['Move to'], ['Calls, 30 d', 1], ['', 1]], wfRows)
      : '<div style="background:var(--bg-panel);border:1px solid var(--border-dim);border-radius:var(--radius);padding:14px;margin-top:12px;font-size:12px;opacity:0.7">No workflow calls a model that is retired or retiring within the warning window.</div>'}
    ${modelRows.length ? spendTable('Models needing action', 'retired or deprecated, per platform', [['Model'], ['Platform'], ['Status'], ['Retires'], ['Workflows', 1], ['Move to'], ['']], modelRows) : ''}`;
  content.querySelector('#fleet-models-detail').onclick = () => window.__nav && window.__nav('llm-cost');
}

// ── View shell ─────────────────────────────────────────────────────────────────

export async function render(container) {
  container.innerHTML = `
    <div class="section-header">
      <div><h2 class="section-title">Fleet</h2><span style="font-size:12px;color:var(--text-secondary)">Workflow health, errors, load, model spend and model life cycle across every n8n instance in this workspace.</span></div>
      <div style="display:flex;gap:10px;align-items:center">
        <span id="fleet-fresh" style="font-size:12px;color:var(--text-muted)" aria-live="polite"></span>
        <button id="fleet-refresh" class="btn btn-sm">Refresh</button>
      </div>
    </div>
    <div style="display:flex;gap:6px;border-bottom:1px solid var(--border-dim);margin-bottom:14px">
      <button class="fleet-tab" data-tab="health" style="background:none;border:none;border-bottom:2px solid transparent;color:var(--text-muted);padding:8px 12px;font-size:13px;font-weight:500;cursor:pointer">Health</button>
      <button class="fleet-tab" data-tab="errors" style="background:none;border:none;border-bottom:2px solid transparent;color:var(--text-muted);padding:8px 12px;font-size:13px;font-weight:500;cursor:pointer">Errors</button>
      <button class="fleet-tab" data-tab="load" style="background:none;border:none;border-bottom:2px solid transparent;color:var(--text-muted);padding:8px 12px;font-size:13px;font-weight:500;cursor:pointer">Load</button>
      <button class="fleet-tab" data-tab="spend" style="background:none;border:none;border-bottom:2px solid transparent;color:var(--text-muted);padding:8px 12px;font-size:13px;font-weight:500;cursor:pointer">Spend</button>
      <button class="fleet-tab" data-tab="models" style="background:none;border:none;border-bottom:2px solid transparent;color:var(--text-muted);padding:8px 12px;font-size:13px;font-weight:500;cursor:pointer">Models</button>
    </div>
    <div id="fleet-content"><div class="spinner"></div></div>
  `;
  const content = container.querySelector('#fleet-content');

  const paint = () => {
    container.querySelectorAll('.fleet-tab').forEach(b => {
      const on = b.dataset.tab === _tab;
      b.style.borderBottomColor = on ? 'var(--accent)' : 'transparent';
      b.style.color = on ? 'var(--text-primary)' : 'var(--text-muted)';
    });
  };
  const LOADERS = { errors: loadErrors, load: loadLoadTab, spend: loadSpendTab, models: loadModelsTab };
  // Each load draws into its own box, so a slow tab that finishes late cannot overwrite the tab now showing.
  const load = () => {
    const box = document.createElement('div');
    content.replaceChildren(box);
    return (LOADERS[_tab] || loadHealth)(box);
  };

  container.querySelectorAll('.fleet-tab').forEach(b => {
    b.addEventListener('click', () => { _tab = b.dataset.tab; paint(); load(); });
  });
  // Refresh asks n8n again, past both the browser and the server cache.
  container.querySelector('#fleet-refresh').addEventListener('click', () => { _forceNext = !LOADERS[_tab]; load(); });

  paint();
  await load();
}
