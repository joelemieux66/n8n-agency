/**
 * Workflow detail: owners and the failure-alert toggle, plus open incidents with
 * Acknowledge and Snooze. Owners with a Slack user id are who an alert obligates.
 */

import { get, post, put, del } from '../api.js';
import * as toast from '../components/toast.js';
import { esc } from '../lib/html.js';

function ts(sec) { return sec ? new Date(sec * 1000).toLocaleString() : '--'; }

export async function mountWorkflowAlerts(el, workflowId, instanceId = 'active') {
  if (!el) return;
  const base = `/api/alerts/workflows/${encodeURIComponent(instanceId)}/${encodeURIComponent(workflowId)}`;
  el.innerHTML = `<div style="color:var(--text-secondary);font-size:12px">Loading alerts…</div>`;
  let settings, open;
  try {
    [settings, open] = await Promise.all([get(`${base}/settings`), get(`${base}/open`)]);
  } catch (e) {
    el.innerHTML = `<div style="color:var(--text-dim);font-size:12px">Alerts unavailable: ${esc(e.message)}</div>`;
    return;
  }
  const owners = open.owners || [];
  const alerts = (open.alerts || []).filter(a => a.state !== 'closed');
  el.innerHTML = `
    <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap">
      <div style="font-weight:500">Alerts</div>
      <label style="font-size:12px;display:flex;gap:6px;align-items:center;cursor:pointer">
        <input type="checkbox" id="wfa-toggle" ${settings.failure_alerts ? 'checked' : ''}> Alert on every failure
        <span style="color:var(--text-dim)">(${esc(settings.event_source)} events)</span>
      </label>
    </div>
    ${alerts.length ? `<div style="margin-top:8px">${alerts.map(a => `
      <div style="border:1px solid color-mix(in srgb, ${a.kind === 'failure' ? 'var(--error)' : 'var(--warning)'} 33%, transparent);border-radius:6px;padding:8px 10px;margin-bottom:6px;font-size:12px">
        <div style="display:flex;justify-content:space-between;gap:8px;align-items:center">
          <div><b>${esc(a.title)}</b> · ${esc(a.kind)} · ${esc(a.state)}${a.acknowledged_by ? ` by ${esc(a.acknowledged_by)}` : ''}${a.snoozed_until ? ` · snoozed until ${ts(a.snoozed_until)}` : ''}</div>
          <div style="white-space:nowrap">
            ${a.state === 'open' ? `<button class="btn btn-sm btn-ghost" data-ack="${a.id}">Acknowledge</button>` : ''}
            ${a.kind === 'failure' && !a.snoozed_until ? `<button class="btn btn-sm btn-ghost" data-snooze="${a.id}">Snooze 24 h</button>` : ''}
          </div>
        </div>
        <div style="color:var(--text-secondary);margin-top:4px">Opened ${ts(a.opened_at)}${a.failure_count ? ` · ${a.failure_count} failure${a.failure_count === 1 ? '' : 's'}` : ''}${a.evidence?.error_message ? ` · ${esc(String(a.evidence.error_message).slice(0, 160))}` : ''}${a.evidence?.summary ? ` · ${esc(a.evidence.summary)}` : ''}</div>
      </div>`).join('')}</div>` : ''}
    <div style="margin-top:10px;font-size:12px">
      <div style="color:var(--text-secondary);margin-bottom:4px">Owners ${owners.length ? '' : '<span style="color:var(--text-dim)">(none: alerts go to the catch-all)</span>'}</div>
      ${owners.map(o => `<div style="display:flex;justify-content:space-between;align-items:center;padding:3px 0"><span>${esc(o.role)} · ${esc(o.name)}${o.slack_user_id ? ` · <code>${esc(o.slack_user_id)}</code>` : ' · <span style="color:var(--text-dim)">no Slack id, cannot be alerted</span>'}</span><button class="btn btn-sm btn-ghost" data-owner-del="${o.id}">Remove</button></div>`).join('')}
      <form id="wfa-owner" style="display:grid;grid-template-columns:90px 1fr 1fr auto;gap:6px;margin-top:6px">
        <select name="role" style="background:var(--bg-input);border:1px solid var(--border-control);border-radius:var(--radius);padding:4px;color:var(--text-primary)"><option value="primary">primary</option><option value="backup">backup</option></select>
        <input name="name" required placeholder="Name" style="background:var(--bg-input);border:1px solid var(--border-control);border-radius:var(--radius);padding:4px;color:var(--text-primary)">
        <input name="slack_user_id" placeholder="Slack user id (U0123ABC)" style="background:var(--bg-input);border:1px solid var(--border-control);border-radius:var(--radius);padding:4px;color:var(--text-primary)">
        <button class="btn btn-sm btn-ghost" type="submit">Add</button>
      </form>
    </div>`;
  const refresh = () => mountWorkflowAlerts(el, workflowId, instanceId);
  el.querySelector('#wfa-toggle').addEventListener('change', async (e) => {
    try { const r = await put(`${base}/settings`, { failure_alerts: e.target.checked }); toast.success(e.target.checked ? 'Failure alerts on' : `Failure alerts off${r.closed ? `, ${r.closed} incident${r.closed === 1 ? '' : 's'} closed` : ''}`); refresh(); }
    catch (err) { toast.error(err.message); e.target.checked = !e.target.checked; }
  });
  el.querySelectorAll('[data-ack]').forEach(b => b.addEventListener('click', async () => {
    try { const r = await post(`/api/alerts/${b.dataset.ack}/acknowledge`, {}); toast.success(r.first ? 'Acknowledged' : `Already acknowledged by ${r.acknowledged_by}`); refresh(); } catch (e) { toast.error(e.message); }
  }));
  el.querySelectorAll('[data-snooze]').forEach(b => b.addEventListener('click', async () => {
    try { await post(`/api/alerts/${b.dataset.snooze}/snooze`, { duration_sec: 86400 }); toast.success('Snoozed for 24 hours'); refresh(); } catch (e) { toast.error(e.message); }
  }));
  el.querySelectorAll('[data-owner-del]').forEach(b => b.addEventListener('click', async () => {
    try { await del(`/api/alerts/owners/${b.dataset.ownerDel}`); refresh(); } catch (e) { toast.error(e.message); }
  }));
  el.querySelector('#wfa-owner').addEventListener('submit', async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    try { await post(`${base}/owners`, Object.fromEntries([...fd.entries()].map(([k, v]) => [k, String(v).trim()]))); toast.success('Owner added'); refresh(); }
    catch (err) { toast.error(err.message); }
  });
}
