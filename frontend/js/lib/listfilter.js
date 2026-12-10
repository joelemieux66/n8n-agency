/**
 * Long lists at fleet scale: a search box, an optional status filter, and a page size.
 *
 * Rows stay in the DOM (so inputs inside them keep what was typed) and are only
 * hidden. Each row element carries `data-search` (lower-case text to match) and
 * `data-status` (space-separated tags the status filter matches). Below
 * `threshold` rows nothing is added and every row shows, so short lists look
 * exactly as they did.
 *
 *   html  = filterBar('copies', rows.length, { statuses: [['', 'All'], ['modified', 'Local changes']] })
 *   ...render the rows with data-search / data-status...
 *   wireFilter(container, 'copies', 'tbody tr')
 */

import { attr, esc } from './html.js';

const barSelector = (id) => `[data-lf="${String(id).replace(/["\\]/g, '\\$&')}"]`;

export const PAGE = 50;
export const THRESHOLD = 12;

export function filterBar(id, total, { statuses = [], initial = '', placeholder = 'Search', threshold = THRESHOLD } = {}) {
  if (total < threshold) return '';
  return `
    <div class="lf-bar" data-lf="${attr(id)}" style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin:6px 0">
      <input type="search" class="lf-q" placeholder="${attr(placeholder)}" style="max-width:240px;margin:0" aria-label="${attr(placeholder)}">
      ${statuses.length ? `<select class="lf-s" style="max-width:220px;margin:0" aria-label="Filter">${statuses.map(([v, l]) =>
        `<option value="${attr(v)}" ${v === initial ? 'selected' : ''}>${esc(l)}</option>`).join('')}</select>` : ''}
      <span class="lf-count" style="font-size:12px;color:var(--text-secondary)"></span>
    </div>`;
}

/** The search text for a row: pass any number of strings. */
export function searchText(...parts) {
  return parts.filter(Boolean).join(' ').toLowerCase();
}

/**
 * Wire a bar rendered by filterBar. Returns { apply, matching } or null when the list
 * was short enough to have no bar. `matching()` lists every row that matches the
 * current filter, shown or not (for "select all matching").
 */
/** What a bar is set to now, to hand back to wireFilter after a re-render. */
export function filterState(root, id) {
  const bar = root.querySelector(barSelector(id));
  if (!bar) return null;
  return { q: bar.querySelector('.lf-q')?.value || '', s: bar.querySelector('.lf-s')?.value };
}

export function wireFilter(root, id, rowSelector, { page = PAGE, onChange = null, state = null } = {}) {
  // A re-render can replace the rows and the bar but not the button, which sits after the list:
  // drop the one an earlier wiring left, or it keeps filtering with that wiring's stale inputs.
  root.querySelectorAll(`.lf-more[data-lf-more="${String(id).replace(/["\\]/g, '\\$&')}"]`).forEach(b => b.remove());
  const bar = root.querySelector(barSelector(id));
  if (!bar) return null;
  const q = bar.querySelector('.lf-q');
  const s = bar.querySelector('.lf-s');
  const count = bar.querySelector('.lf-count');
  const rows = () => [...root.querySelectorAll(rowSelector)];
  let limit = page;
  if (state) {
    q.value = state.q || '';
    if (s && state.s !== undefined && [...s.options].some(o => o.value === state.s)) s.value = state.s;
  }

  const more = document.createElement('button');
  more.type = 'button';
  more.className = 'btn btn-sm btn-ghost lf-more';
  more.dataset.lfMore = id;
  more.style.margin = '6px 0';
  const last = rows().at(-1);
  const host = last ? (last.closest('table') || last.parentElement) : bar;
  host.after(more);

  const ok = (r) => {
    const text = q.value.trim().toLowerCase();
    const tag = s ? s.value : '';
    return (!text || (r.dataset.search || '').includes(text))
      && (!tag || (r.dataset.status || '').split(' ').includes(tag));
  };

  function apply() {
    const all = rows();
    let shown = 0;
    let matched = 0;
    for (const r of all) {
      const hit = ok(r);
      if (hit) matched += 1;
      const visible = hit && shown < limit;
      if (visible) shown += 1;
      r.hidden = !visible;
    }
    count.textContent = matched === all.length ? `${all.length} in all` : `${matched} of ${all.length} match`;
    const hidden = matched - shown;
    more.hidden = hidden <= 0;
    more.textContent = `Show ${Math.min(page, hidden)} more (${hidden} not shown)`;
    if (onChange) onChange({ matched, shown, total: all.length });
  }

  q.addEventListener('input', () => { limit = page; apply(); });
  s?.addEventListener('change', () => { limit = page; apply(); });
  more.addEventListener('click', () => { limit += page; apply(); });
  apply();
  return { apply, matching: () => rows().filter(ok) };
}

/** Run fn over items, at most `limit` at a time. Errors are fn's to handle. */
export async function eachLimited(items, limit, fn) {
  const queue = [...items];
  const worker = async () => { while (queue.length) await fn(queue.shift()); };
  await Promise.all(Array.from({ length: Math.min(limit, queue.length) }, worker));
}

/** Parse CSV text (RFC 4180: quotes, escaped quotes, commas and newlines in quotes). */
export function parseCsv(text) {
  const rows = [];
  let row = [];
  let field = '';
  let quoted = false;
  const src = String(text || '').replace(/^﻿/, '');
  for (let i = 0; i < src.length; i += 1) {
    const c = src[i];
    if (quoted) {
      if (c === '"' && src[i + 1] === '"') { field += '"'; i += 1; } else if (c === '"') { quoted = false; } else { field += c; }
    } else if (c === '"') {
      quoted = true;
    } else if (c === ',') {
      row.push(field); field = '';
    } else if (c === '\n' || c === '\r') {
      if (c === '\r' && src[i + 1] === '\n') i += 1;
      row.push(field); field = '';
      if (row.some(v => v !== '')) rows.push(row);
      row = [];
    } else {
      field += c;
    }
  }
  row.push(field);
  if (row.some(v => v !== '')) rows.push(row);
  return rows;
}

/**
 * CSV text from rows of values. A cell that could start a spreadsheet formula is prefixed with '.
 * A value that already reads as apostrophes plus a formula character ('=x) gets one more, so
 * fromCsvCell, which strips exactly one, gives the original back.
 */
export function toCsv(rows) {
  const cell = (v) => {
    let s = v === null || v === undefined ? '' : String(v);
    if (/^'*[=+\-@\t\r]/.test(s)) s = `'${s}`;
    return /[",\n\r]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
  };
  return rows.map(r => r.map(cell).join(',')).join('\r\n') + '\r\n';
}

/** The header column toCsv's callers add to an export, so an import can tell its own files apart. */
export const EXPORT_MARK = 'agency_export';

/**
 * Undo toCsv's formula marker on one imported cell: strip one ' before (more 's and) a formula character.
 * Only for files this app exported (`fromExport`, a header with EXPORT_MARK); any other file keeps its cells.
 */
export function fromCsvCell(v, fromExport = true) {
  const s = String(v ?? '');
  return fromExport && /^'+[=+\-@\t\r]/.test(s) ? s.slice(1) : s;
}

export function download(filename, text, type = 'text/csv') {
  const url = URL.createObjectURL(new Blob([text], { type }));
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
