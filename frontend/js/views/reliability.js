/**
 * Reliability view: findings that one workflow's behaviour changed against its own
 * past (Stopped running, Failing more, Running hot) or that it keeps failing.
 * Evidence is shown; the human acts in n8n. Nothing here writes to n8n.
 */

import { get, post, del } from '../api.js';
import * as toast from '../components/toast.js';
import { esc, attr, jsStr } from '../lib/html.js';

let _tab = 'changed';
let _kind = '';
let _severity = '';

const SEV_COLOR = { high: 'error', medium: 'warning', low: 'info' };
const REASONS = { expected: 'Expected', fix_planned: 'Fix planned', not_important: 'Not important' };

function pct(x, d = 1) { return x === null || x === undefined ? '--' : `${(x * 100).toFixed(d)} %`; }
function num(x, d = 0) { return x === null || x === undefined ? '--' : Number(x).toFixed(d); }
function dayLabel(n) { if (n === null || n === undefined) return '--'; const d = new Date(n * 86400000); return d.toISOString().slice(0, 10); }
function ts(sec) { return sec ? new Date(sec * 1000).toLocaleString() : '--'; }

function sevChip(sev) {
  return `<span style="display:inline-block;padding:1px 8px;border-radius:10px;font-size:11px;font-weight:500;color:var(--${SEV_COLOR[sev] || 'info'});background:var(--${SEV_COLOR[sev] || 'info'}-glow);border:1px solid var(--${SEV_COLOR[sev] || 'info'})">${esc(sev)}</span>`;
}

function evidenceSentence(f) {
  const e = f.evidence || {};
  try {
    switch (f.kind) {
      case 'volume_drop': {
        const days = e.days || [];
        const d = days[days.length - 1] || {};
        return `${d.runs ?? 0} runs yesterday against ${num(d.expected)} expected (typical ${num(e.baseline_median)}, usual ${num(e.usual_range?.low)} to ${num(e.usual_range?.high)}). ${days.length} quiet day${days.length === 1 ? '' : 's'}.${e.last_run_day ? ` Last ran ${dayLabel(e.last_run_day)}.` : ''}`;
      }
      case 'failure_rate_shift':
        return `${pct(e.rate)} of ${e.runs} runs failed over ${e.days?.length || 3} days, against ${pct(e.baseline_rate)} typical (bar ${pct(e.threshold)}). ${e.failures} failures.`;
      case 'volume_spike':
        return `${e.day?.runs} runs yesterday, ${num(e.multiple, 1)}x the typical ${num(e.expected)}.${e.failure_rate_moved ? ` Failure rate moved to ${pct(e.failure_rate)} from ${pct(e.baseline_failure_rate)}.` : ''}`;
      case 'chronic_failures':
        return `${pct(e.rate)} of ${e.runs} runs failed over 7 days (${e.failures} failures, ${e.rate_days} days at 10 % or more). ${e.since_day === null ? 'For at least 28 days.' : `Since ${dayLabel(e.since_day)}.`}${e.estate_share ? ` ${pct(e.estate_share, 0)} of the instance's failures.` : ''}`;
      default:
        return '';
    }
  } catch { return ''; }
}

function sparkline(days) {
  if (!days || !days.length) return '';
  const max = Math.max(1, ...days.map(d => d.runs || 0));
  return `<div style="display:flex;align-items:flex-end;gap:2px;height:36px">${days.map(d => {
    const h = Math.max(2, Math.round(((d.runs || 0) / max) * 34));
    const fh = d.runs ? Math.round((d.failures / d.runs) * h) : 0;
    return `<div title="${attr(d.utc_day)}: ${d.runs} runs, ${d.failures} failed" style="width:8px;height:${h}px;background:var(--success);position:relative;border-radius:1px"><div style="position:absolute;bottom:0;left:0;right:0;height:${fh}px;background:var(--error)"></div></div>`;
  }).join('')}</div>`;
}

function errorKeys(list) {
  if (!list || !list.length) return '';
  return `<div style="font-size:12px;color:var(--text-secondary);margin-top:4px">What is failing: ${list.map(k => `${esc(k.error_type)}${k.node_name ? ` at ${esc(k.node_name)}` : ''} (${k.count})`).join(', ')}</div>`;
}

function findingCard(f) {
  const dismissed = f.dismissed;
  const chronic = f.kind === 'chronic_failures';
  const actions = dismissed
    ? `<button class="btn btn-sm btn-ghost" onclick="window.__relUndismiss(${f.id})">Undo</button>`
    : chronic
      ? `<button class="btn btn-sm btn-ghost" onclick="window.__relSnooze(${f.id})">Snooze</button>`
      : `<button class="btn btn-sm btn-ghost" onclick="window.__relDismiss(${f.id})">Dismiss</button>`;
  return `
    <div class="card" style="padding:14px;margin-bottom:10px">
      <div style="display:flex;justify-content:space-between;gap:12px;align-items:flex-start">
        <div style="min-width:0">
          <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
            ${sevChip(f.severity)}
            <span style="font-weight:500">${esc(f.label)}</span>
            <a href="#" style="font-weight:500" onclick="event.preventDefault();window.__nav('workflows',{selectId:'${jsStr(f.workflow_id)}'})">${esc(f.workflow_name || f.workflow_id)}</a>
            <span style="font-size:12px;color:var(--text-secondary)">${esc(f.instance_name || f.instance_id)}</span>
          </div>
          <div style="font-size:13px;margin-top:6px">${evidenceSentence(f)}</div>
          ${errorKeys(f.evidence?.top_error_keys)}
          <div style="font-size:11px;color:var(--text-dim);margin-top:6px">
            First seen ${ts(f.first_seen_at)} · window ${esc(f.window_start)} to ${esc(f.window_end)}
            ${dismissed ? ` · ${f.dismiss_expires_at ? `snoozed until ${ts(f.dismiss_expires_at)}` : 'dismissed'}${f.dismiss_reason ? ` (${esc(REASONS[f.dismiss_reason] || f.dismiss_reason)})` : ''}` : ''}
          </div>
        </div>
        <div style="display:flex;flex-direction:column;gap:6px;align-items:flex-end">
          ${actions}
          <button class="btn btn-sm btn-ghost" onclick="window.__relActivity('${jsStr(f.instance_id)}','${jsStr(f.workflow_id)}','${jsStr(f.workflow_name || f.workflow_id)}')">Activity</button>
        </div>
      </div>
    </div>`;
}

async function loadSummary() {
  const el = document.getElementById('rel-summary');
  if (!el) return;
  try {
    const s = await get('/api/reliability/summary');
    const last = s.last_scan;
    const held = (last?.summary?.held || []);
    const warns = (last?.summary?.coverage_warnings || []);
    const unreachable = (last?.summary?.unreachable || []);
    el.innerHTML = `
      <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin-bottom:14px">
        ${['high', 'medium', 'low'].map(sev => `<div class="card" style="padding:14px"><div style="font-size:11px;text-transform:uppercase;font-family:var(--font-mono);letter-spacing:.08em;color:var(--text-secondary)">Open · ${sev}</div><div style="font-size:26px;font-weight:500;color:var(--${SEV_COLOR[sev]})">${s.open?.[sev] ?? 0}</div></div>`).join('')}
        <div class="card" style="padding:14px"><div style="font-size:11px;text-transform:uppercase;font-family:var(--font-mono);letter-spacing:.08em;color:var(--text-secondary)">Dismissed</div><div style="font-size:26px;font-weight:500">${s.dismissed ?? 0}</div></div>
        <div class="card" style="padding:14px"><div style="font-size:11px;text-transform:uppercase;font-family:var(--font-mono);letter-spacing:.08em;color:var(--text-secondary)">Last scan</div><div style="font-size:13px;margin-top:6px">${last ? `${esc(last.status)} · ${ts(last.finished_at)}<br><span style="color:var(--text-secondary)">${last.summary?.workflows ?? 0} workflows on ${last.summary?.instances ?? 0} instances</span>` : 'never'}${s.running ? '<br><span style="color:var(--accent-text)">running now</span>' : ''}</div></div>
      </div>
      ${warns.length ? `<div class="card" style="padding:10px 14px;margin-bottom:12px;border-color:var(--warning)"><b>Coverage warning.</b> ${warns.map(w => `Instance ${esc(w.instance_id)} delivered ${w.counted_runs} runs on ${dayLabel(w.utc_day)} against ${num(w.expected)} expected; Stopped running is suppressed there until the instance reports normally.`).join(' ')}</div>` : ''}
      ${unreachable.length ? `<div class="card" style="padding:10px 14px;margin-bottom:12px;border-color:var(--warning)"><b>Not read on the last scan.</b> ${unreachable.map(u => `${esc(u.instance_name || u.instance_id)} (${esc(u.error || 'unreachable')})`).join(', ')}. Their findings were kept as they were, not refreshed.</div>` : ''}
      ${held.length ? `<div style="font-size:12px;color:var(--text-secondary);margin-bottom:12px">Held (too little covered history to judge): ${held.map(h => `${esc(h.instance_name || h.instance_id)} (${h.covered_days} days, ${esc(h.kinds)})`).join(', ')}. Baselines need ${s.thresholds?.min_covered_baseline_days} covered days; Keeps failing needs ${s.thresholds?.chronic_window_days}.</div>` : ''}
    `;
  } catch (e) {
    el.innerHTML = `<div class="card" style="padding:12px;color:var(--error)">Summary failed: ${esc(e.message)}</div>`;
  }
}

async function loadFindings() {
  const el = document.getElementById('rel-list');
  if (!el) return;
  el.innerHTML = `<div style="padding:20px;color:var(--text-secondary)">Loading…</div>`;
  try {
    const q = new URLSearchParams({ tab: _tab });
    if (_kind) q.set('kind', _kind);
    if (_severity) q.set('severity', _severity);
    const r = await get(`/api/reliability/findings?${q}`);
    if (!r.findings.length) {
      el.innerHTML = `<div class="empty-state" style="padding:30px"><h3>Nothing here</h3><p>${_tab === 'dismissed' ? 'No dismissed findings.' : 'No workflow has changed against its own past, or there is not enough covered history yet.'}</p></div>`;
      return;
    }
    el.innerHTML = r.findings.map(findingCard).join('');
  } catch (e) {
    el.innerHTML = `<div class="card" style="padding:12px;color:var(--error)">Failed: ${esc(e.message)}</div>`;
  }
}

async function reload() { await Promise.all([loadSummary(), loadFindings()]); }

window.__relDismiss = async (id) => {
  const reason = prompt('Why is this not a problem? (optional)') ?? null;
  if (reason === null) return;
  try { await post(`/api/reliability/findings/${id}/dismiss`, { reason }); toast.success('Dismissed for this episode'); await reload(); }
  catch (e) { toast.error(e.message); }
};

window.__relSnooze = async (id) => {
  const days = parseInt(prompt('Snooze for how many days? (1 to 30)', '7') || '', 10);
  if (!days) return;
  const reason = prompt('Reason: expected, fix_planned or not_important', 'fix_planned');
  if (!reason) return;
  try { const r = await post(`/api/reliability/findings/${id}/dismiss`, { reason, days }); toast.success(`Snoozed until ${ts(r.expires_at)}`); await reload(); }
  catch (e) { toast.error(e.message); }
};

window.__relUndismiss = async (id) => {
  try { await del(`/api/reliability/findings/${id}/dismiss`); toast.success('Finding is back'); await reload(); }
  catch (e) { toast.error(e.message); }
};

window.__relActivity = async (instanceId, workflowId, name) => {
  const el = document.getElementById('rel-activity');
  if (!el) return;
  el.innerHTML = `<div class="card" style="padding:14px;margin-bottom:12px">Loading activity for ${esc(name)}…</div>`;
  try {
    const a = await get(`/api/reliability/workflows/${encodeURIComponent(instanceId)}/${encodeURIComponent(workflowId)}/activity?weeks=4`);
    const rows = a.days.map(d => `<tr><td style="padding:4px 8px">${esc(d.utc_day)}</td><td style="text-align:right;padding:4px 8px">${d.runs}</td><td style="text-align:right;padding:4px 8px;color:${d.failures ? 'var(--error)' : 'inherit'}">${d.failures}</td><td style="text-align:right;padding:4px 8px">${d.runs ? pct(d.failures / d.runs) : '--'}</td><td style="text-align:right;padding:4px 8px;color:var(--text-secondary)">${d.sub_runs}</td></tr>`).join('');
    el.innerHTML = `
      <div class="card" style="padding:14px;margin-bottom:12px">
        <div style="display:flex;justify-content:space-between;align-items:center"><b>Activity · ${esc(name)}</b><button class="btn btn-sm btn-ghost" onclick="document.getElementById('rel-activity').innerHTML=''">Close</button></div>
        <div style="margin:10px 0">${sparkline(a.days)}</div>
        <div style="font-size:11px;color:var(--text-secondary);margin-bottom:6px">Production runs per UTC day; red is failures. ${a.covered_days} covered days on this instance. A day with no row is zero only inside coverage.</div>
        <table style="width:100%;border-collapse:collapse;font-size:12px"><thead><tr style="color:var(--text-secondary)"><th style="text-align:left;padding:4px 8px">Day</th><th style="text-align:right;padding:4px 8px">Runs</th><th style="text-align:right;padding:4px 8px">Failed</th><th style="text-align:right;padding:4px 8px">Rate</th><th style="text-align:right;padding:4px 8px">Sub-workflow runs</th></tr></thead><tbody>${rows || '<tr><td colspan="5" style="padding:8px;color:var(--text-secondary)">No history yet.</td></tr>'}</tbody></table>
      </div>`;
    el.scrollIntoView({ behavior: 'smooth', block: 'start' });
  } catch (e) { el.innerHTML = `<div class="card" style="padding:12px;color:var(--error)">${esc(e.message)}</div>`; }
};

async function rescan() {
  const btn = document.getElementById('rel-rescan');
  if (btn) { btn.disabled = true; btn.textContent = 'Scanning…'; }
  try {
    const r = await post('/api/reliability/scan?wait=true', {});
    if (r.status === 'failed') toast.error(`Scan failed: ${r.error}`);
    else if (r.unreachable?.length) toast.warning(`Scan done, but ${r.unreachable.length} instance${r.unreachable.length === 1 ? ' was' : 's were'} not read; their findings were not refreshed`);
    else toast.success(`Scan done: ${r.findings} findings, ${r.opened} new, ${r.cleared} cleared`);
  } catch (e) { toast.error(e.message); }
  if (btn) { btn.disabled = false; btn.textContent = 'Re-check now'; }
  await reload();
}

export async function render(container) {
  container.innerHTML = `
    <div class="view-header" style="margin-bottom:16px;display:flex;justify-content:space-between;align-items:center;gap:14px">
      <div>
        <h1 style="margin:0">Reliability</h1>
        <div class="card-subtitle">Each workflow judged against its own recent past. Evidence here; fixes in n8n.</div>
      </div>
      <button class="btn btn-sm btn-ghost" id="rel-rescan">Re-check now</button>
    </div>
    <div id="rel-summary"></div>
    <div style="display:flex;gap:8px;align-items:center;margin-bottom:12px;flex-wrap:wrap">
      <div class="tabs" style="display:flex;gap:4px">
        ${[['changed', 'Changed behaviour'], ['chronic', 'Keeps failing'], ['dismissed', 'Dismissed']].map(([k, l]) => `<button class="tab-btn ${_tab === k ? 'active' : ''}" data-reltab="${k}">${l}</button>`).join('')}
      </div>
      <select id="rel-kind" style="background:var(--bg-input);border:1px solid var(--border-control);border-radius:var(--radius);padding:5px 8px;color:var(--text-primary)">
        <option value="">All kinds</option><option value="volume_drop">Stopped running</option><option value="failure_rate_shift">Failing more</option><option value="volume_spike">Running hot</option>
      </select>
      <select id="rel-sev" style="background:var(--bg-input);border:1px solid var(--border-control);border-radius:var(--radius);padding:5px 8px;color:var(--text-primary)">
        <option value="">Any severity</option><option value="high">High</option><option value="medium">Medium</option><option value="low">Low</option>
      </select>
    </div>
    <div id="rel-activity"></div>
    <div id="rel-list"></div>
  `;
  container.querySelectorAll('[data-reltab]').forEach(b => b.addEventListener('click', () => {
    _tab = b.dataset.reltab;
    container.querySelectorAll('[data-reltab]').forEach(x => x.classList.toggle('active', x === b));
    const kindSel = container.querySelector('#rel-kind');
    if (kindSel) kindSel.disabled = _tab !== 'changed';
    loadFindings();
  }));
  container.querySelector('#rel-kind').addEventListener('change', e => { _kind = e.target.value; loadFindings(); });
  container.querySelector('#rel-sev').addEventListener('change', e => { _severity = e.target.value; loadFindings(); });
  container.querySelector('#rel-rescan').addEventListener('click', rescan);
  await reload();
}

export function teardown() {}
