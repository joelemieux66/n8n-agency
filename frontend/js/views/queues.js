/**
 * Workers view: queue depth, worker readiness and Redis health per queue-mode
 * instance. Every number carries its source (metrics, redis, worker); unknown is
 * shown as unknown, never as zero. Read-only: nothing here writes to n8n or Redis.
 */

import { get, post, put, onEvent, pollWhileVisible } from '../api.js';
import * as toast from '../components/toast.js';
import { esc, attr, safeUrl } from '../lib/html.js';

// Chart window in hours, shared by the Workers view and the Overview widget.
export const WINDOWS = [0.25, 0.5, 1, 2, 4, 6, 8, 12, 24, 168];
const WINDOW_KEY = 'ageniusdesk:queues-hours';
const WINDOW_MIN = 0.25;
const WINDOW_MAX = 168;
export const windowLabel = h => (h === 168 ? '7 days' : h < 1 ? `${Math.round(h * 60)} min` : h === 1 ? '1 hour' : `${h} hours`);
export function getWindow() {
  const h = Number(localStorage.getItem(WINDOW_KEY));
  return h >= WINDOW_MIN && h <= WINDOW_MAX ? h : 1;
}
// Any value from 15 minutes to 7 days; returns what was stored.
export function setWindow(h) {
  const v = Math.min(WINDOW_MAX, Math.max(WINDOW_MIN, Number(h) || 1));
  localStorage.setItem(WINDOW_KEY, String(v));
  return v;
}
// Presets, plus the current value when it was typed and is not one of them.
export function windowSelect(id = '') {
  const cur = getWindow();
  const opts = WINDOWS.includes(cur) ? WINDOWS : [...WINDOWS, cur].sort((a, b) => a - b);
  return `<select class="queues-window"${id ? ` id="${id}"` : ''} title="Chart window" style="width:auto;padding:4px 26px 4px 10px;font-size:12px">${opts.map(h => `<option value="${h}"${h === cur ? ' selected' : ''}>Last ${windowLabel(h)}</option>`).join('')}</select>`;
}

let _hours = getWindow();
// Sections the operator opened (instance:section); a redraw keeps them open.
const _open = new Set();
const isOpen = (c, sec) => (_open.has(`${c.instance_id}:${sec}`) ? ' open' : '');
let _cards = [];
let _series = {};
let _timer = null;
let _ws = null;

function num(x) { return x === null || x === undefined ? '--' : Number(x).toLocaleString(); }
function ago(sec) { if (!sec) return 'never'; const d = Math.max(0, Math.round(Date.now() / 1000 - sec)); return d < 60 ? `${d} s ago` : d < 3600 ? `${Math.round(d / 60)} min ago` : `${Math.round(d / 3600)} h ago`; }
function bytes(n) { if (n === null || n === undefined) return '--'; const u = ['B', 'KB', 'MB', 'GB']; let i = 0; let v = Number(n); while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; } return `${v.toFixed(i ? 1 : 0)} ${u[i]}`; }

const SRC_LABEL = { metrics: 'n8n metrics', redis: 'Redis', worker: 'worker health' };

function pathChip(src, p) {
  const cls = !p ? 'pill-neutral' : p.ok ? 'pill-success' : 'pill-danger';
  const title = !p ? 'no sample yet' : p.ok ? `${SRC_LABEL[src]}: ok` : `${SRC_LABEL[src]}: ${p.error}`;
  return `<span class="pill ${cls}" style="font-size:10px;margin-right:4px" title="${attr(title)}">${esc(src)}</span>`;
}

function stat(label, c, extra = '') {
  const v = c && c.value !== null && c.value !== undefined ? num(c.value) : 'unknown';
  const src = c && c.source ? `<div style="font-family:var(--font-mono);font-size:9px;color:var(--text-muted);text-transform:uppercase">${esc(c.source)}</div>` : `<div style="font-size:9px;color:var(--text-muted)">&nbsp;</div>`;
  return `<div style="min-width:92px"><div style="font-size:11px;color:var(--text-muted)">${esc(label)}${extra}</div><div style="font-size:22px;line-height:1.2">${v}</div>${src}</div>`;
}

// Two lines (waiting, active) with gaps where samples are missing.
export function chart(points, since) {
  const w = 640, h = 90, pad = 4;
  const now = Date.now() / 1000;
  const span = Math.max(1, now - since);
  const vals = points.flatMap(p => [p.waiting, p.active]).filter(v => v !== null && v !== undefined);
  const max = Math.max(1, ...vals);
  const x = ts => pad + ((ts - since) / span) * (w - pad * 2);
  const y = v => h - pad - (v / max) * (h - pad * 2);
  const line = (key, color) => {
    let d = ''; let prev = null;
    for (const p of points) {
      const v = p[key];
      if (v === null || v === undefined) { prev = null; continue; }
      const gap = prev !== null && p.ts - prev > 60;
      d += `${!d || gap ? 'M' : 'L'}${x(p.ts).toFixed(1)},${y(v).toFixed(1)} `;
      prev = p.ts;
    }
    return d ? `<path d="${d}" fill="none" stroke="${color}" stroke-width="1.5" vector-effect="non-scaling-stroke"/>` : '';
  };
  if (!points.length) return `<div style="font-size:11px;color:var(--text-muted);padding:12px 0">No samples in this window.</div>`;
  return `<svg viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" style="width:100%;height:90px;display:block">
    <line x1="${pad}" y1="${h - pad}" x2="${w - pad}" y2="${h - pad}" stroke="var(--border)" stroke-width="1"/>
    ${line('waiting', 'var(--accent)')}${line('active', 'var(--success)')}
  </svg>
  <div style="display:flex;gap:14px;font-size:10px;color:var(--text-muted)"><span><span style="display:inline-block;width:10px;height:2px;background:var(--accent);vertical-align:middle"></span> waiting</span><span><span style="display:inline-block;width:10px;height:2px;background:var(--success);vertical-align:middle"></span> active</span><span>peak ${num(max)}</span></div>`;
}

// Worker pool size over the window: pods listed (line) and pods ready (filled steps). Shows a pool scaling.
export function workersChart(points, since) {
  if (!points || !points.length) return '';
  const w = 640, h = 56, pad = 4;
  const now = Date.now() / 1000;
  const span = Math.max(1, now - since);
  const max = Math.max(1, ...points.map(p => Math.max(p.listed || 0, p.ready || 0)));
  const x = ts => pad + ((Math.max(ts, since) - since) / span) * (w - pad * 2);
  const y = v => h - pad - (v / max) * (h - pad * 2);
  const steps = key => {
    let d = '';
    points.forEach((p, i) => {
      const v = p[key] || 0;
      d += i ? `H${x(p.ts).toFixed(1)} V${y(v).toFixed(1)} ` : `M${x(p.ts).toFixed(1)},${y(v).toFixed(1)} `;
    });
    return d + `H${x(now).toFixed(1)}`;
  };
  const last = points[points.length - 1];
  const area = `${steps('ready')} V${h - pad} H${x(points[0].ts).toFixed(1)} Z`;
  return `<div style="margin-top:10px"><svg viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" style="width:100%;height:56px;display:block">
    <line x1="${pad}" y1="${h - pad}" x2="${w - pad}" y2="${h - pad}" stroke="var(--border)" stroke-width="1"/>
    <path d="${area}" fill="var(--success)" fill-opacity="0.22" stroke="none"/>
    <path d="${steps('ready')}" fill="none" stroke="var(--success)" stroke-width="1.5" vector-effect="non-scaling-stroke"/>
    <path d="${steps('listed')}" fill="none" stroke="currentColor" stroke-opacity="0.6" stroke-width="1" stroke-dasharray="3 3" vector-effect="non-scaling-stroke"/>
  </svg>
  <div style="display:flex;gap:14px;font-size:10px;color:var(--text-muted)"><span><span style="display:inline-block;width:10px;height:6px;background:var(--success);opacity:.5;vertical-align:middle"></span> workers ready</span><span><span style="display:inline-block;width:10px;border-top:1px dashed currentColor;vertical-align:middle"></span> worker pods</span><span>now ${num(last.ready)} of ${num(last.listed)} · peak ${num(max)}</span></div></div>`;
}

// Age of a process from its start time (epoch seconds).
export function ageText(startedAt) {
  if (!startedAt) return '';
  const sec = Math.max(0, Date.now() / 1000 - startedAt);
  return sec < 90 ? `${Math.round(sec)} s` : sec < 5400 ? `${Math.round(sec / 60)} min` : sec < 129600 ? `${Math.round(sec / 3600)} h` : `${Math.round(sec / 86400)} d`;
}
// Latency is a timed call to the worker's health port. A runtime that reports state without calling the worker has none.
export const latencyText = w => (w.latency_ms === null || w.latency_ms === undefined ? '<span style="opacity:0.55" title="This runtime reports pod state from the cluster and does not call the worker">not measured</span>' : `${w.latency_ms} ms`);
export const restartsText = w => (w.restarts === null || w.restarts === undefined ? '<span style="opacity:0.45">--</span>' : w.restarts > 0 ? `<span style="color:var(--warning)">${w.restarts}</span>` : '0');

function workersTable(ws) {
  if (!ws || !ws.length) return `<div style="font-size:11px;color:var(--text-muted)">No worker rows on this path.</div>`;
  return `<table class="table" style="font-size:12px"><thead><tr><th>Member</th><th>Role</th><th>Up</th><th>Ready</th><th>Latency</th><th>Restarts</th><th>Age</th><th>Note</th></tr></thead><tbody>${ws.map(w => `
    <tr><td>${esc(w.member)}</td><td>${esc(w.role)}</td>
      <td>${w.healthy ? '<span class="pill pill-success" style="font-size:9px">up</span>' : '<span class="pill pill-danger" style="font-size:9px">down</span>'}</td>
      <td>${w.ready ? '<span class="pill pill-success" style="font-size:9px">ready</span>' : '<span class="pill pill-warning" style="font-size:9px">not ready</span>'}</td>
      <td>${latencyText(w)}</td>
      <td>${restartsText(w)}</td>
      <td>${esc(ageText(w.started_at)) || '<span style="opacity:0.45">--</span>'}</td>
      <td style="color:var(--text-muted)">${esc(w.error || '')}</td></tr>`).join('')}</tbody></table>`;
}

function redisPanel(r) {
  if (!r || !Object.keys(r).length) return `<div style="font-size:11px;color:var(--text-muted)">Redis not sampled.</div>`;
  const mem = r.maxmemory ? `${bytes(r.used_memory)} of ${bytes(r.maxmemory)}` : `${bytes(r.used_memory)} (no maxmemory)`;
  return `<div style="display:flex;gap:18px;flex-wrap:wrap;font-size:12px">
    <div><div style="color:var(--text-muted);font-size:11px">Memory</div>${mem}</div>
    <div><div style="color:var(--text-muted);font-size:11px">Clients</div>${num(r.connected_clients)}</div>
    <div><div style="color:var(--text-muted);font-size:11px">Evicted keys</div>${num(r.evicted_keys)}</div>
    <div><div style="color:var(--text-muted);font-size:11px">Ping</div>${r.ping_ms ?? '--'} ms</div>
    <div><div style="color:var(--text-muted);font-size:11px">Keys</div><span style="font-family:var(--font-mono);font-size:11px">${esc(r.key_prefix || '')}:*</span></div>
    <div><div style="color:var(--text-muted);font-size:11px">Server</div>${esc(r.redis_version || '--')} at ${esc(r.host || '')}</div>
  </div>`;
}

function alertsList(alerts) {
  if (!alerts || !alerts.length) return '';
  return `<div style="margin-top:10px">${alerts.map(a => `<div class="pill pill-danger" style="font-size:10px;margin-right:4px" title="${attr((a.evidence || {}).detail || '')}">${esc(a.title || a.dedup_key)}</div>`).join('')}</div>`;
}

function card(c) {
  const counts = c.counts || {};
  const workersChip = c.workers_desired ? `<span class="pill ${c.workers_ready >= c.workers_desired ? 'pill-success' : c.workers_ready ? 'pill-warning' : 'pill-danger'}" style="font-size:10px">workers ${c.workers_ready}/${c.workers_desired} ready</span>` : '';
  const s = _series[c.instance_id] || { points: [], since: Date.now() / 1000 - _hours * 3600 };
  const open = c.alerts && c.alerts.length ? ' style="border-color:var(--error)"' : '';
  return `<div class="card" data-inst="${attr(c.instance_id)}"${open}>
    <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:12px;flex-wrap:wrap">
      <div>
        <div style="font-size:15px">${esc(c.instance_name)}</div>
        <div style="font-size:11px;color:var(--text-muted)">${esc(c.topology_summary || '')} · ${esc(c.runtime)} · sampled ${ago(c.ts)}</div>
        <div style="margin-top:6px">${['metrics', 'redis', 'worker'].map(s => pathChip(s, (c.paths || {})[s])).join('')}${workersChip}</div>
      </div>
      <div style="display:flex;gap:6px">
        ${c.licensed_workers_view && c.n8n_url ? `<a class="btn btn-sm" href="${attr(safeUrl(`${c.n8n_url.replace(/\/$/, '')}/settings/workers`))}" target="_blank" rel="noopener">Open in n8n</a>` : ''}
        <button class="btn btn-sm" data-act="diagnose" data-inst="${attr(c.instance_id)}">Diagnose</button>
        <button class="btn btn-sm" data-act="sample" data-inst="${attr(c.instance_id)}">Refresh</button>
      </div>
    </div>
    ${alertsList(c.alerts)}
    <div style="display:flex;gap:22px;flex-wrap:wrap;margin:14px 0 10px">
      ${stat('Waiting', counts.waiting)}${stat('Active', counts.active)}${stat('Delayed', counts.delayed)}${stat('Failed', counts.failed, ' <span title="counter since the main started">*</span>')}${stat('Completed', counts.completed, ' <span title="counter since the main started">*</span>')}
    </div>
    <div id="chart-${attr(c.instance_id)}">${chart(s.points, s.since)}${workersChart(s.workers, s.since)}</div>
    <details data-sec="workers"${isOpen(c, 'workers')} style="margin-top:12px"><summary style="cursor:pointer;font-size:12px">Workers (${(c.workers || []).length})</summary><div style="margin-top:8px">${workersTable(c.workers)}</div></details>
    <details data-sec="redis"${isOpen(c, 'redis')} style="margin-top:8px"><summary style="cursor:pointer;font-size:12px">Redis</summary><div style="margin-top:8px">${redisPanel(c.redis)}</div></details>
    <details data-sec="thresholds"${isOpen(c, 'thresholds')} style="margin-top:8px"><summary style="cursor:pointer;font-size:12px">Thresholds</summary>
      <form data-form="thresholds" data-inst="${attr(c.instance_id)}" style="display:flex;gap:10px;align-items:end;flex-wrap:wrap;margin-top:8px;font-size:12px">
        <label>Backlog jobs<br><input name="backlog_min" type="number" min="1" value="${c.thresholds?.backlog_min ?? ''}" style="width:90px"></label>
        <label>Backlog for (s)<br><input name="backlog_sustained_sec" type="number" min="1" value="${c.thresholds?.backlog_sustained_sec ?? ''}" style="width:90px"></label>
        <label>Starved for (s)<br><input name="starved_sustained_sec" type="number" min="1" value="${c.thresholds?.starved_sustained_sec ?? ''}" style="width:90px"></label>
        <label>Redis host override<br><input name="redis_host" value="${attr(c.config?.redis_host || '')}" placeholder="host reachable from here" style="width:180px"></label>
        <button class="btn btn-sm" type="submit">Save</button>
      </form></details>
    <div id="diag-${attr(c.instance_id)}"></div>
  </div>`;
}

async function loadSeries(id) {
  try { _series[id] = await get(`/api/queues/instances/${encodeURIComponent(id)}/series?hours=${_hours}`); } catch { _series[id] = { points: [], workers: [], since: Date.now() / 1000 - _hours * 3600 }; }
}

async function load(container) {
  const data = await get('/api/queues/instances');
  _cards = data.instances || [];
  await Promise.all(_cards.map(c => loadSeries(c.instance_id)));
  draw(container);
}

function draw(container) {
  const list = container.querySelector('#queues-list');
  if (!list) return;
  list.innerHTML = _cards.length ? _cards.map(card).join('') : `<div class="card" style="color:var(--text-muted)">No instance is in queue mode. A standalone instance has no queue and no workers to watch; set the topology to queue mode on a managed bundle or release, or register an external queue-mode instance with its topology.</div>`;
}

function patchCard(container, c) {
  const i = _cards.findIndex(x => x.instance_id === c.instance_id);
  if (i < 0) return;
  _cards[i] = { ..._cards[i], ...c };
  const s = _series[c.instance_id];
  if (s) {
    const counts = c.counts || {};
    s.points.push({ ts: c.ts, waiting: counts.waiting?.value ?? null, active: counts.active?.value ?? null });
    const pool = (c.workers || []).filter(w => w.role === 'worker');
    if (pool.length) (s.workers = s.workers || []).push({ ts: c.ts, listed: pool.length, ready: pool.filter(w => w.ready).length });
  }
  const node = container.querySelector(`.card[data-inst="${CSS.escape(c.instance_id)}"]`);
  // A card whose threshold form has focus is left alone, so a live sample does not wipe what is being typed.
  if (node && !(document.activeElement && node.contains(document.activeElement) && document.activeElement.closest('form'))) node.outerHTML = card(_cards[i]);
}

export async function render(container) {
  _hours = getWindow();
  container.innerHTML = `
    <div class="view-header" style="display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap">
      <div><h2 style="margin:0">Workers</h2><div style="font-size:12px;color:var(--text-muted)">Queue depth, worker readiness and Redis health per queue-mode instance. Read-only.</div></div>
      <div id="queues-window-box" style="display:flex;align-items:center;gap:8px">
        <span id="queues-window-select">${windowSelect()}</span>
        <label style="display:flex;align-items:center;gap:6px;margin:0;font-size:12px;color:var(--text-muted)">or
          <input id="queues-window-hours" type="number" min="1" max="168" step="1" value="${_hours >= 1 ? _hours : ''}" placeholder="hours" title="Any number of hours, 1 to 168" style="width:72px;padding:4px 8px;font-size:12px"> h</label>
      </div>
    </div>
    <div id="queues-list" style="display:grid;gap:14px;margin-top:12px"><div class="card" style="color:var(--text-muted)">Loading…</div></div>`;

  // toggle does not bubble: listen in the capture phase.
  container.addEventListener('toggle', e => {
    const d = e.target;
    const inst = d.closest?.('.card[data-inst]')?.dataset.inst;
    if (!d.dataset?.sec || !inst) return;
    _open[d.open ? 'add' : 'delete'](`${inst}:${d.dataset.sec}`);
  }, true);

  // The dropdown and the hours box set the same window; each one redraws the other.
  const applyWindow = h => {
    _hours = setWindow(h);
    container.querySelector('#queues-window-select').innerHTML = windowSelect();
    container.querySelector('#queues-window-hours').value = _hours >= 1 ? _hours : '';
    load(container).catch(() => {});
  };
  container.querySelector('#queues-window-box').addEventListener('change', e => {
    if (e.target.matches('.queues-window, #queues-window-hours') && e.target.value !== '') applyWindow(e.target.value);
  });

  container.addEventListener('click', async e => {
    const btn = e.target.closest('[data-act]');
    if (!btn) return;
    const id = btn.dataset.inst;
    if (btn.dataset.act === 'sample') {
      btn.disabled = true;
      try {
        const c = await post(`/api/queues/instances/${encodeURIComponent(id)}/sample`, {});
        await loadSeries(id);
        patchCard(container, c);
        toast.success(`Sampled ${c.instance_name}`);
      } catch (err) { toast.error(`Sample failed: ${err.message || err}`); }
      finally { btn.disabled = false; }
    }
    if (btn.dataset.act === 'diagnose') {
      const box = container.querySelector(`#diag-${CSS.escape(id)}`);
      try {
        const d = await get(`/api/queues/instances/${encodeURIComponent(id)}/diagnose`);
        box.innerHTML = `<div style="margin-top:10px;font-size:12px">${Object.entries(d.paths || {}).map(([src, p]) => `
          <div style="padding:6px 0;border-top:1px solid var(--border)"><strong style="font-weight:500">${esc(SRC_LABEL[src] || src)}</strong>: ${p.ok ? 'ok' : esc(p.error || 'no sample')}${p.fix ? `<div style="color:var(--text-muted)">${esc(p.fix)}</div>` : ''}${src === 'redis' && p.target ? `<div style="font-family:var(--font-mono);font-size:10px;color:var(--text-muted)">${esc(typeof p.target === 'string' ? p.target : JSON.stringify(p.target))}</div>` : ''}</div>`).join('')}</div>`;
      } catch (err) { box.innerHTML = `<div style="color:var(--error);font-size:12px">${esc(err.message || err)}</div>`; }
    }
  });

  container.addEventListener('submit', async e => {
    const form = e.target.closest('[data-form="thresholds"]');
    if (!form) return;
    e.preventDefault();
    const id = form.dataset.inst;
    const fd = new FormData(form);
    const th = {};
    for (const k of ['backlog_min', 'backlog_sustained_sec', 'starved_sustained_sec']) { const v = fd.get(k); if (v) th[k] = Number(v); }
    const body = { thresholds: th };
    const host = String(fd.get('redis_host') || '').trim();
    body.redis_host = host || null;
    try {
      await put(`/api/queues/instances/${encodeURIComponent(id)}/config`, body);
      toast.success('Saved');
      await load(container);
    } catch (err) { toast.error(`Save failed: ${err.message || err}`); }
  });

  try { await load(container); }
  catch (err) { container.querySelector('#queues-list').innerHTML = `<div class="card" style="color:var(--error)">${esc(err.message || err)}</div>`; }

  // Live updates: the collector pushes one card per tick; a sparse timer covers a missed push.
  if (_ws) _ws();
  _ws = onEvent('queues:sample', data => { if (data && document.body.contains(container)) patchCard(container, data); });
  if (_timer) clearInterval(_timer);
  _timer = pollWhileVisible(() => { if (document.body.contains(container) && window.__currentView === 'queues') load(container).catch(() => {}); else clearInterval(_timer); }, 60000);
}
