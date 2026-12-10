/**
 * Settings › Alerts: destinations (Slack, Discord, signed webhook), the catch-all,
 * watches, and the alert log that explains every delivery that did not arrive.
 */

import { get, post, put, del } from '../api.js';
import * as toast from '../components/toast.js';
import { esc, attr } from '../lib/html.js';

function ts(sec) { return sec ? new Date(sec * 1000).toLocaleString() : '--'; }

const REFUSAL_TEXT = {
  recipient_gone: 'the destination no longer exists',
  recipient_inactive: 'the recipient was deactivated after the row was queued',
  destination_disabled: 'the destination was switched off after the row was queued',
  destination_unreadable: 'the destination config no longer decrypts, or has no target',
  unreadable_payload: 'the stored message does not parse',
  interrupted: 'the last permitted attempt never finished',
  receiver_gone: 'the receiver answered 410 Gone and was switched off',
  no_channel_credentials: 'no Slack or Discord credentials: set a bot token or an incoming webhook URL',
};

function stateChip(state) {
  const c = { sent: 'success', dead: 'error', failed: 'warning', pending: 'info' }[state] || 'info';
  return `<span style="display:inline-block;padding:0 7px;border-radius:9px;font-size:11px;color:var(--${c});background:var(--${c}-glow);border:1px solid var(--${c})">${esc(state)}</span>`;
}

let _logFilter = 'not_sent';

async function loadDestinations(el) {
  const box = el.querySelector('#al-dest-list');
  if (!box) return;
  try {
    const [d, ca] = await Promise.all([get('/api/alerts/destinations'), get('/api/alerts/catch-all')]);
    const onCatchAll = new Set(ca.destination_ids);
    if (!d.destinations.length) {
      box.innerHTML = `<div style="color:var(--text-secondary);font-size:13px;padding:8px">No destinations yet. Add a Slack channel below.</div>`;
    } else {
      box.innerHTML = `<table style="width:100%;border-collapse:collapse;font-size:13px">
        <thead><tr style="color:var(--text-secondary);font-size:11px;text-transform:uppercase;font-family:var(--font-mono)"><th style="text-align:left;padding:6px">Name</th><th style="text-align:left;padding:6px">Type</th><th style="text-align:left;padding:6px">Target</th><th style="text-align:left;padding:6px">State</th><th style="text-align:left;padding:6px">Catch-all</th><th></th></tr></thead>
        <tbody>${d.destinations.map(x => `<tr>
          <td style="padding:6px">${esc(x.name)}${x.enabled ? '' : ' <span style="color:var(--text-dim)">(off)</span>'}</td>
          <td style="padding:6px">${esc(x.type)}</td>
          <td style="padding:6px;color:var(--text-secondary)">${esc(x.type === 'webhook' ? x.host : (x.channel || (x.has_webhook_url ? `incoming webhook · ${x.host}` : 'env credentials')))}</td>
          <td style="padding:6px">${x.last_delivery_state ? stateChip(x.last_delivery_state === 'ok' ? 'sent' : x.last_delivery_state) : '<span style="color:var(--text-dim)">no deliveries</span>'}</td>
          <td style="padding:6px"><input type="checkbox" data-catchall="${attr(x.id)}" ${onCatchAll.has(x.id) ? 'checked' : ''}></td>
          <td style="padding:6px;text-align:right;white-space:nowrap">
            <button class="btn btn-sm btn-ghost" data-test="${attr(x.id)}">Send test</button>
            ${x.type === 'webhook' ? `<button class="btn btn-sm btn-ghost" data-rotate="${attr(x.id)}">Rotate secret</button>` : ''}
            <button class="btn btn-sm btn-ghost" data-toggle="${attr(x.id)}" data-enabled="${x.enabled ? 1 : 0}">${x.enabled ? 'Switch off' : 'Switch on'}</button>
            <button class="btn btn-sm btn-ghost" data-del="${attr(x.id)}" style="color:var(--error)">Delete</button>
          </td></tr>`).join('')}</tbody></table>
        <div style="font-size:12px;color:var(--text-secondary);padding:8px 6px">The catch-all hears every alert whose workflow has no owner Slack can reach. ${ca.on ? 'It is on.' : 'It is off: alerts for unowned workflows reach nobody.'}</div>`;
    }
    box.querySelectorAll('[data-test]').forEach(b => b.addEventListener('click', async () => {
      b.disabled = true;
      try { const r = await post(`/api/alerts/destinations/${b.dataset.test}/test`, {}); r.test.sent ? toast.success('Test delivered') : toast.error(`Not delivered: ${REFUSAL_TEXT[r.test.error] || r.test.error}`); }
      catch (e) { toast.error(e.message); }
      b.disabled = false;
    }));
    box.querySelectorAll('[data-rotate]').forEach(b => b.addEventListener('click', async () => {
      try { const r = await post(`/api/alerts/destinations/${b.dataset.rotate}/rotate`, {}); showSecret(el, r.secret, 'The previous secret keeps signing for 7 days.'); }
      catch (e) { toast.error(e.message); }
    }));
    box.querySelectorAll('[data-toggle]').forEach(b => b.addEventListener('click', async () => {
      try { await put(`/api/alerts/destinations/${b.dataset.toggle}`, { type: 'x', name: '', enabled: b.dataset.enabled !== '1' }); await loadDestinations(el); }
      catch (e) { toast.error(e.message); }
    }));
    box.querySelectorAll('[data-del]').forEach(b => b.addEventListener('click', async () => {
      if (!confirm('Delete this destination and its delivery history?')) return;
      try { await del(`/api/alerts/destinations/${b.dataset.del}`); await loadDestinations(el); } catch (e) { toast.error(e.message); }
    }));
    box.querySelectorAll('[data-catchall]').forEach(cb => cb.addEventListener('change', async () => {
      const ids = [...box.querySelectorAll('[data-catchall]:checked')].map(x => x.dataset.catchall);
      try { await put('/api/alerts/catch-all', { destination_ids: ids }); toast.success(ids.length ? 'Catch-all updated' : 'Catch-all is off'); await loadDestinations(el); }
      catch (e) { toast.error(e.message); }
    }));
  } catch (e) {
    box.innerHTML = `<div style="color:var(--error);padding:8px">${esc(e.message)}</div>`;
  }
}

function showSecret(el, secret, note) {
  const box = el.querySelector('#al-secret');
  if (!box) return;
  box.innerHTML = `<div class="card" style="padding:12px;border-color:var(--accent);margin-bottom:12px">
    <b>Signing secret, shown once.</b> Paste it into the receiver. ${esc(note || '')}
    <pre style="margin:8px 0 0;user-select:all;font-size:12px">${esc(secret)}</pre></div>`;
}

async function loadLog(el) {
  const box = el.querySelector('#al-log');
  if (!box) return;
  box.innerHTML = `<div style="color:var(--text-secondary);padding:8px">Loading…</div>`;
  try {
    const r = await get(`/api/alerts/log?filter=${_logFilter}`);
    if (!r.alerts.length) {
      box.innerHTML = `<div style="color:var(--text-secondary);font-size:13px;padding:8px">${_logFilter === 'not_sent' ? 'Every alert reached everyone it was routed to.' : 'Nothing here.'}</div>`;
      return;
    }
    box.innerHTML = r.alerts.map(g => `
      <div class="card" style="padding:10px 12px;margin-bottom:8px">
        <div style="display:flex;justify-content:space-between;gap:10px;align-items:center">
          <div><b>${esc(g.subject || g.alert.title)}</b> <span style="font-size:12px;color:var(--text-secondary)">${esc(g.alert.kind)} · ${esc(g.alert.severity)} · ${esc(g.alert.state)}${g.flapping ? ' · <span style="color:var(--warning)">flapping</span>' : ''}</span></div>
          <div style="font-size:12px">${stateChip(g.bucket === 'not_sent' ? 'dead' : g.bucket === 'retrying' ? 'failed' : 'sent')} sent to ${g.sent_count} of ${g.recipient_count}</div>
        </div>
        <div style="font-size:12px;color:var(--text-secondary);margin-top:4px">Opened ${ts(g.alert.opened_at)}${g.alert.closed_at ? ` · closed ${ts(g.alert.closed_at)} (${esc(g.alert.close_reason || 'closed')})` : ''} · transitions: ${g.transitions.map(esc).join(', ')}</div>
        <div style="margin-top:6px;font-size:12px">${g.recipients.map(rc => `<div>via <b>${esc(rc.route)}</b> to ${esc(rc.recipient_kind)} ${esc(rc.recipient_key)} (${esc(rc.channel)}): ${rc.deliveries.map(d => `${esc(d.transition)} ${stateChip(d.state)}${d.last_error ? ` <span style="color:var(--text-dim)">${esc(REFUSAL_TEXT[d.last_error] || d.last_error)}</span>` : ''}${d.state === 'failed' ? ` <span style="color:var(--text-dim)">retry ${ts(d.not_before)}</span>` : ''}`).join(' · ')}</div>`).join('')}</div>
      </div>`).join('') + `<div style="font-size:12px;color:var(--text-secondary);padding:4px 8px">${r.total} alert${r.total === 1 ? '' : 's'} in this bucket. The log keeps a month of settled deliveries.</div>`;
  } catch (e) {
    box.innerHTML = `<div style="color:var(--error);padding:8px">${esc(e.message)}</div>`;
  }
}

export async function renderAlerts(el) {
  el.innerHTML = `
    <div class="card" style="margin-bottom:16px">
      <div class="card-header"><span class="card-title">Delivery destinations</span></div>
      <div style="padding:6px 10px">
        <div id="al-secret"></div>
        <div id="al-dest-list"></div>
        <form id="al-dest-form" style="display:grid;grid-template-columns:130px 1fr 1fr 1fr auto;gap:8px;align-items:end;margin-top:14px;padding:12px;border-top:1px solid var(--border)">
          <label style="font-size:12px">Type<select name="type" style="width:100%;background:var(--bg-input);border:1px solid var(--border-control);border-radius:var(--radius);padding:6px;color:var(--text-primary)"><option value="slack">Slack</option><option value="discord">Discord</option><option value="webhook">Signed webhook</option></select></label>
          <label style="font-size:12px">Name<input name="name" required placeholder="ops-alerts" style="width:100%;background:var(--bg-input);border:1px solid var(--border-control);border-radius:var(--radius);padding:6px;color:var(--text-primary)"></label>
          <label style="font-size:12px" data-for="slack discord">Channel or user id<input name="channel" placeholder="#ops-alerts or U0123ABC" style="width:100%;background:var(--bg-input);border:1px solid var(--border-control);border-radius:var(--radius);padding:6px;color:var(--text-primary)"></label>
          <label style="font-size:12px" data-for="slack discord">Incoming webhook URL (optional)<input name="webhook_url" placeholder="https://hooks.slack.com/services/…" style="width:100%;background:var(--bg-input);border:1px solid var(--border-control);border-radius:var(--radius);padding:6px;color:var(--text-primary)"></label>
          <label style="font-size:12px;display:none" data-for="webhook">Receiver URL<input name="url" placeholder="https://receiver.example/alerts" style="width:100%;background:var(--bg-input);border:1px solid var(--border-control);border-radius:var(--radius);padding:6px;color:var(--text-primary)"></label>
          <button class="btn btn-sm btn-primary" type="submit">Add</button>
        </form>
        <div style="font-size:12px;color:var(--text-secondary);padding:0 12px 10px">Slack with a channel only uses the bot token in <code>SLACK_BOT_TOKEN</code>; an incoming webhook URL needs no token. A user id as the channel sends a direct message. Owners set on a workflow are reached by their Slack user id through the bot token.</div>
      </div>
    </div>
    <div class="card">
      <div class="card-header" style="display:flex;justify-content:space-between;align-items:center">
        <span class="card-title">Alert log</span>
        <select id="al-log-filter" style="background:var(--bg-input);border:1px solid var(--border-control);border-radius:var(--radius);padding:5px 8px;color:var(--text-primary)">
          <option value="not_sent">Not sent</option><option value="retrying">Retrying</option><option value="sent">Sent</option><option value="all">All</option>
        </select>
      </div>
      <div id="al-log" style="padding:6px 10px"></div>
    </div>`;
  const form = el.querySelector('#al-dest-form');
  const typeSel = form.querySelector('[name=type]');
  const syncFields = () => form.querySelectorAll('[data-for]').forEach(l => { l.style.display = l.dataset.for.split(' ').includes(typeSel.value) ? '' : 'none'; });
  typeSel.addEventListener('change', syncFields); syncFields();
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const fd = new FormData(form);
    const body = Object.fromEntries([...fd.entries()].map(([k, v]) => [k, String(v).trim()]));
    try {
      const r = await post('/api/alerts/destinations', body);
      if (r.secret) showSecret(el, r.secret, 'Standard Webhooks headers: webhook-id, webhook-timestamp, webhook-signature.');
      toast.success('Destination added');
      form.reset(); syncFields();
      await loadDestinations(el);
    } catch (err) { toast.error(err.message); }
  });
  el.querySelector('#al-log-filter').value = _logFilter;
  el.querySelector('#al-log-filter').addEventListener('change', (e) => { _logFilter = e.target.value; loadLog(el); });
  await Promise.all([loadDestinations(el), loadLog(el)]);
}
