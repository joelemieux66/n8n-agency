/**
 * Consumption meter: successful executions against an allowance, pooled over the
 * reporting instances in scope. Non-reporting instances show as unknown, never zero.
 */

import { get, put, del, post, getWorkspace } from '../api.js';
import * as toast from '../components/toast.js';
import { esc, attr } from '../lib/html.js';

function num(n) { return n === null || n === undefined ? '—' : Number(n).toLocaleString(); }
function pct(n) { return n === null || n === undefined ? '—' : `${(n * 100).toFixed(1)}%`; }
function day(sec) { return sec ? new Date(sec * 1000).toISOString().slice(0, 10) : '—'; }
function input(name, extra = '') {
  return `<input name="${name}" ${extra} style="background:var(--bg-input);border:1px solid var(--border-control);border-radius:var(--radius);padding:5px 8px;color:var(--text-primary);width:100%">`;
}

function scope() {
  const ws = getWorkspace();
  return ws && ws !== 'all' ? ['workspace', ws] : ['fleet', 'all'];
}

function meterBar(m, p) {
  if (!m || m.percent_used === null || m.percent_used === undefined) return '';
  const used = Math.min(100, m.percent_used * 100);
  const elapsed = p ? Math.min(100, Math.max(0, p.percent_elapsed * 100)) : null;
  const color = m.percent_used >= 1 ? 'var(--error)' : (p && m.percent_used > p.percent_elapsed + 0.1 ? 'var(--warning)' : 'var(--success)');
  return `
    <div style="position:relative;height:10px;background:var(--bg-hover);border-radius:5px;overflow:hidden;margin:10px 0 4px">
      <div style="width:${used.toFixed(1)}%;height:100%;background:${color}"></div>
      ${elapsed !== null ? `<div title="Ideal pace" style="position:absolute;top:0;left:${elapsed.toFixed(1)}%;width:2px;height:100%;background:var(--text-secondary)"></div>` : ''}
    </div>
    <div style="display:flex;justify-content:space-between;font-size:11px;color:var(--text-dim)">
      <span>${pct(m.percent_used)} used${m.baseline_applied ? ' (baseline applied)' : ''}</span>
      ${p ? `<span>${pct(p.percent_elapsed)} of the period elapsed</span>` : ''}
    </div>`;
}

function paceLine(p, m) {
  if (!p || m.used_successful === null) return '';
  const parts = [`Burn ${num(Math.round(p.burn_rate_per_day))}/day over ${p.burn_window_days} days`];
  if (p.projected_run_out) {
    const vs = p.projected_run_out_vs_renewal_days;
    parts.push(vs !== null && vs < 0
      ? `<span style="color:var(--error)">Projected to run out ${day(p.projected_run_out)}, ${Math.abs(Math.round(vs))} days before renewal</span>`
      : `Projected run-out ${day(p.projected_run_out)}, after renewal ${day(p.period_end)}`);
  } else {
    parts.push(`Renews ${day(p.period_end)}`);
  }
  return `<div style="font-size:12px;color:var(--text-secondary);margin-top:6px">${parts.join(' · ')}</div>`;
}

// The per-instance list folds away once it is longer than this; open or closed is remembered.
const FOLD_AT = 12;
const OPEN_KEY = 'ageniusdesk:consumption-instances-open';

function instanceChip(i) {
  return `<span title="${attr(i.message || i.path || '')}">${esc(i.instance_name)} ${statusChip(i.reporting_status)}${i.successful !== null && i.successful !== undefined ? ` <span style="color:var(--text-secondary)">${num(i.successful)}</span>` : ''}</span>`;
}

function instancesBlock(list) {
  if (!list.length) return '<div style="margin-top:10px;font-size:12px;color:var(--text-dim)">No instance has reported yet. Refresh now, or wait for the 15-minute poll.</div>';
  const row = items => `<div class="cons-inst" style="margin-top:10px;font-size:12px;display:flex;gap:10px;flex-wrap:wrap">${items.map(instanceChip).join('')}</div>`;
  if (list.length <= FOLD_AT) return row(list);
  // Instances that are not reporting first: they are the ones to look at.
  const sorted = [...list].sort((a, b) => (a.reporting_status === 'reporting') - (b.reporting_status === 'reporting'));
  const off = list.filter(i => i.reporting_status !== 'reporting').length;
  let open = false;
  try { open = localStorage.getItem(OPEN_KEY) === '1'; } catch { /* storage blocked: start closed */ }
  return `
    <div style="margin-top:10px;display:flex;align-items:center;gap:8px;font-size:12px">
      <button class="btn btn-sm btn-ghost" type="button" id="cons-fold" aria-expanded="${open}">${open ? 'Hide' : 'Show'} ${list.length} instances</button>
      <span style="color:var(--text-secondary)">${off ? `${off} not reporting` : 'all reporting'}</span>
    </div>
    <div id="cons-inst-wrap" style="max-height:240px;overflow:auto"${open ? '' : ' hidden'}>${row(sorted)}</div>`;
}

function statusChip(s) {
  const colors = { reporting: 'var(--success)', stale: 'var(--warning)', history_capped: 'var(--warning)' };
  return `<span style="font-size:11px;padding:1px 6px;border-radius:8px;border:1px solid ${colors[s] || 'var(--error)'};color:${colors[s] || 'var(--error)'}">${esc(s)}</span>`;
}

export async function mountConsumption(el) {
  if (!el) return;
  const [scopeType, scopeId] = scope();
  const q = `scope_type=${encodeURIComponent(scopeType)}&scope_id=${encodeURIComponent(scopeId)}`;
  let s;
  try { s = await get(`/api/insights/consumption/summary?${q}`); }
  catch (e) { el.innerHTML = `<div class="card"><div style="color:var(--text-dim);font-size:12px">Consumption unavailable: ${esc(e.message)}</div></div>`; return; }
  const m = s.meter || {};
  const p = s.pace;
  const a = s.allowance;
  const tiles = [
    ['Successful', num(m.used_successful), a ? `of ${num(m.allowance)}` : 'no allowance set'],
    ['Remaining', a ? num(m.remaining) : '—', a && p ? `${Math.max(0, Math.round(p.days_remaining))} days left` : ''],
    ['Failed', num(m.failed), m.total_activity ? `${pct(m.failure_rate)} of ${num(m.total_activity)} total` : ''],
    ['Instances', `${(s.instances || []).filter(i => i.reporting_status === 'reporting').length}/${(s.instances || []).length}`, 'reporting'],
  ];
  el.innerHTML = `
    <div class="card" style="margin-bottom:20px">
      <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap">
        <div>
          <div style="font-weight:500">Consumption <span style="font-size:11px;color:var(--text-dim);font-weight:400">estimate${m.stale ? ' · stale' : ''} · ${scopeType === 'fleet' ? 'whole fleet' : `workspace ${esc(scopeId)}`}</span></div>
          <div class="card-subtitle">Successful executions count against the allowance. Failed runs do not.</div>
        </div>
        <div style="display:flex;gap:6px">
          <button class="btn btn-sm btn-ghost" id="cons-refresh">Refresh now</button>
          <button class="btn btn-sm btn-ghost" id="cons-edit">${a ? 'Edit allowance' : 'Set allowance'}</button>
        </div>
      </div>
      <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin-top:12px">
        ${tiles.map(([l, v, sub]) => `<div><div style="font-size:11px;color:var(--text-dim);text-transform:uppercase;font-family:var(--font-mono)">${l}</div><div style="font-size:22px;font-weight:500">${v}</div><div style="font-size:11px;color:var(--text-secondary)">${sub}</div></div>`).join('')}
      </div>
      ${meterBar(m, p)}
      ${paceLine(p, m)}
      ${instancesBlock(s.instances || [])}
      <form id="cons-form" style="display:none;margin-top:12px;border-top:1px solid var(--border);padding-top:12px">
        <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:10px">
          <label style="font-size:12px">Allowance (executions)${input('allowance_executions', `type="number" min="1" required value="${a ? a.allowance_executions : ''}"`)}</label>
          <label style="font-size:12px">Period start${input('period_start', `type="date" required value="${a ? day(a.period_start) : ''}"`)}</label>
          <label style="font-size:12px">Period length (days)${input('period_days', `type="number" min="1" required value="${a ? a.period_days : 365}"`)}</label>
          <label style="font-size:12px">Baseline successful (optional)${input('baseline_successful', `type="number" min="0" value="${a && a.baseline_successful !== null && a.baseline_successful !== undefined ? a.baseline_successful : ''}"`)}</label>
          <label style="font-size:12px">Baseline as of${input('baseline_as_of', `type="date" value="${a && a.baseline_as_of ? day(a.baseline_as_of) : ''}"`)}</label>
        </div>
        <div style="display:flex;gap:6px;margin-top:10px">
          <button class="btn btn-sm btn-primary" type="submit">Save</button>
          <button class="btn btn-sm btn-ghost" type="button" id="cons-cancel">Cancel</button>
          ${a ? '<button class="btn btn-sm btn-ghost" type="button" id="cons-remove" style="margin-left:auto;color:var(--error)">Remove allowance</button>' : ''}
        </div>
      </form>
    </div>`;
  const form = el.querySelector('#cons-form');
  el.querySelector('#cons-fold')?.addEventListener('click', (e) => {
    const wrap = el.querySelector('#cons-inst-wrap');
    const open = wrap.hidden;
    wrap.hidden = !open;
    try { localStorage.setItem(OPEN_KEY, open ? '1' : '0'); } catch { /* storage blocked: not remembered */ }
    e.target.setAttribute('aria-expanded', String(open));
    e.target.textContent = `${open ? 'Hide' : 'Show'} ${(s.instances || []).length} instances`;
  });
  el.querySelector('#cons-edit').addEventListener('click', () => { form.style.display = form.style.display === 'none' ? '' : 'none'; });
  el.querySelector('#cons-cancel').addEventListener('click', () => { form.style.display = 'none'; });
  el.querySelector('#cons-refresh').addEventListener('click', async (e) => {
    e.target.disabled = true;
    try { await post('/api/insights/consumption/refresh', {}); toast.success('Consumption refreshed'); }
    catch (err) { toast.error(err.message); }
    mountConsumption(el);
  });
  el.querySelector('#cons-remove')?.addEventListener('click', async () => {
    try { await del(`/api/insights/consumption/allowances/${scopeType}/${encodeURIComponent(scopeId)}`); toast.success('Allowance removed'); mountConsumption(el); }
    catch (err) { toast.error(err.message); }
  });
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const fd = new FormData(form);
    const toEpoch = (v) => v ? Math.floor(Date.parse(`${v}T00:00:00Z`) / 1000) : null;
    const body = {
      allowance_executions: Number(fd.get('allowance_executions')),
      period_start: toEpoch(fd.get('period_start')),
      period_days: Number(fd.get('period_days')),
      baseline_successful: fd.get('baseline_successful') ? Number(fd.get('baseline_successful')) : null,
      baseline_as_of: toEpoch(fd.get('baseline_as_of')),
    };
    if ((body.baseline_successful === null) !== (body.baseline_as_of === null)) { toast.error('Baseline needs both a count and a date'); return; }
    try { await put(`/api/insights/consumption/allowances/${scopeType}/${encodeURIComponent(scopeId)}`, body); toast.success('Allowance saved'); mountConsumption(el); }
    catch (err) { toast.error(err.message); }
  });
}
