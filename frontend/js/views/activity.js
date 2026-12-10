// Activity view: events pushed by n8n log streaming (licensed instances).
import { get, onEvent, inScope } from '../api.js';
import { esc } from '../lib/html.js';

const PREFIXES = [
  ['', 'All events'], ['n8n.workflow', 'Workflow runs'], ['n8n.audit', 'Audit'], ['n8n.node', 'Nodes'],
  ['n8n.ai', 'AI'], ['n8n.queue', 'Queue'], ['n8n.worker', 'Workers'],
];
const HOURS = [[1, 'Last hour'], [24, 'Last 24h'], [168, 'Last 7 days'], [0, 'All time']];
const state = { instance: 'all', prefix: '', hours: 24 };
let unsub = null;
let instanceNames = {};

function tone(name) {
  if (name.endsWith('.failed') || name.endsWith('.crashed') || name.includes('.error')) return 'var(--error)';
  if (name.startsWith('n8n.audit')) return 'var(--warning)';
  if (name.endsWith('.success') || name.endsWith('.finished')) return 'var(--success)';
  return 'var(--text-secondary)';
}

function detail(e) {
  const p = e.payload || {};
  const bits = [];
  if (p.workflowName) bits.push(p.workflowName);
  if (p.nodeName) bits.push(`node ${p.nodeName}`);
  if (p.lastNodeExecuted) bits.push(`stopped at ${p.lastNodeExecuted}`);
  if (p.errorMessage) bits.push(p.errorMessage);
  if (p.projectName) bits.push(`project ${p.projectName}`);
  if (p.globalRole) bits.push(p.globalRole);
  return bits.join(' · ');
}

function row(e) {
  const inst = instanceNames[e.instance_id] || e.instance_id || '';
  return `<tr>
    <td style="white-space:nowrap;font-family:var(--font-mono);font-size:11px;color:var(--text-dim)">${esc((e.ts || e.received_at || '').replace('T', ' ').slice(0, 19))}</td>
    <td style="white-space:nowrap">${esc(inst)}</td>
    <td style="white-space:nowrap;font-family:var(--font-mono);font-size:11px;color:${tone(e.event_name)}">${esc(e.event_name)}</td>
    <td style="font-family:var(--font-mono);font-size:11px">${esc(e.execution_id || '')}</td>
    <td>${esc(e.actor || '')}</td>
    <td style="color:var(--text-secondary)">${esc(detail(e))}</td>
  </tr>`;
}

async function load() {
  const tbody = document.getElementById('act-rows');
  const count = document.getElementById('act-count');
  if (!tbody) return;
  const q = new URLSearchParams({ instance_id: state.instance, prefix: state.prefix, hours: String(state.hours), limit: '300' });
  try {
    const data = await get(`/api/n8n/events?${q}`);
    const events = data.events || [];
    tbody.innerHTML = events.length
      ? events.map(row).join('')
      : `<tr><td colspan="6" style="padding:24px;text-align:center;color:var(--text-dim)">No events in this window. Push is enabled per instance under Settings &rsaquo; Instances &rsaquo; Events; Community instances stay on the execution poll.</td></tr>`;
    if (count) count.textContent = `${events.length} event${events.length === 1 ? '' : 's'}`;
  } catch (e) {
    tbody.innerHTML = `<tr><td colspan="6" style="padding:16px;color:var(--error)">Failed to load: ${esc(e.message)}</td></tr>`;
  }
}

export async function render(container) {
  if (unsub) { unsub(); unsub = null; }
  container.innerHTML = `
    <div class="view-header">
      <h1>Activity</h1>
      <p class="subtitle">Live event stream from n8n log streaming. Failures also land in Errors; audit events are recorded in the AGD audit log.</p>
    </div>
    <div class="card" style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
      <select id="act-inst"><option value="all">All instances</option></select>
      <select id="act-prefix">${PREFIXES.map(([v, l]) => `<option value="${v}">${l}</option>`).join('')}</select>
      <select id="act-hours">${HOURS.map(([v, l]) => `<option value="${v}">${l}</option>`).join('')}</select>
      <button class="btn btn-sm" id="act-refresh">Refresh</button>
      <span id="act-count" style="font-size:12px;color:var(--text-dim)"></span>
    </div>
    <div class="card" style="overflow:auto">
      <table style="width:100%;border-collapse:collapse;font-size:12px">
        <thead><tr style="text-align:left;color:var(--text-dim)">
          <th style="padding:6px 8px">Time</th><th style="padding:6px 8px">Instance</th><th style="padding:6px 8px">Event</th>
          <th style="padding:6px 8px">Execution</th><th style="padding:6px 8px">Actor</th><th style="padding:6px 8px">Detail</th>
        </tr></thead>
        <tbody id="act-rows"></tbody>
      </table>
    </div>`;

  try {
    const data = await get('/api/n8n/instances');
    const sel = document.getElementById('act-inst');
    instanceNames = {};
    (data.instances || []).forEach(i => {
      instanceNames[i.id] = i.name;
      const o = document.createElement('option');
      o.value = i.id;
      o.textContent = `${i.name}${i.event_source === 'push' ? ' (push)' : ' (poll)'}`;
      sel.appendChild(o);
    });
  } catch { /* instance names are cosmetic */ }

  document.getElementById('act-inst').value = state.instance;
  document.getElementById('act-prefix').value = state.prefix;
  document.getElementById('act-hours').value = String(state.hours);
  document.getElementById('act-inst').onchange = (e) => { state.instance = e.target.value; load(); };
  document.getElementById('act-prefix').onchange = (e) => { state.prefix = e.target.value; load(); };
  document.getElementById('act-hours').onchange = (e) => { state.hours = Number(e.target.value); load(); };
  document.getElementById('act-refresh').onclick = load;

  unsub = onEvent('n8n_event', (data) => {
    if (!inScope(data.instance_id)) return;
    if (state.instance !== 'all' && data.instance_id !== state.instance) return;
    if (state.prefix && !String(data.event_name || '').startsWith(state.prefix)) return;
    const tbody = document.getElementById('act-rows');
    if (!tbody) return;
    const live = { ...data, payload: { workflowName: data.workflow_name } };
    tbody.insertAdjacentHTML('afterbegin', row(live));
  });

  await load();
}
