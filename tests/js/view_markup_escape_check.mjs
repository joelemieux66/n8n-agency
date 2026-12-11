// Escaping checks for values that reach innerHTML in six places: the Agents roster, Admin system
// info, the Backup workflow list, Harness search snippets, the container deploy form and the
// Proxmox guest table. Each is rendered with hostile values and the markup is tokenised the way a
// browser reads a start tag (entities decoded). No value adds an element or an attribute of its
// own, and a value written into an attribute comes back out as the stored string.
// Run: node tests/js/view_markup_escape_check.mjs

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { loadHtmlLib } from './html_lib.mjs';

const here = dirname(fileURLToPath(import.meta.url));
const repo = join(here, '..', '..');
const read = (...p) => readFileSync(join(repo, ...p), 'utf8');

const HOSTILE = [
  'x" onmouseover="window.pwned=1',
  "x' onmouseover='window.pwned=1",
  '"><img src=x onerror=window.pwned=1>',
  '</span><script>window.pwned=1</script>',
  'text" autofocus onfocus="window.pwned=1',
  '&quot; onmouseover=&quot;window.pwned=1',
  'Plain & Sons <b>',
];

const failures = [];
const check = (name, ok) => { if (!ok) failures.push(name); };

// ── A browser's view of the markup ──────────────────────────────────────────

const ENT = { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'" };
const decode = (s) => s.replace(/&(#x[0-9a-f]+|#\d+|[a-z]+);/gi, (m, e) => {
  if (e[0] !== '#') return e.toLowerCase() in ENT ? ENT[e.toLowerCase()] : m;
  return String.fromCodePoint(e[1].toLowerCase() === 'x' ? parseInt(e.slice(2), 16) : parseInt(e.slice(1), 10));
});

function tags(html) {
  const out = [];
  let i = 0;
  while ((i = html.indexOf('<', i)) !== -1) {
    const m = /^<([a-zA-Z][^\s/>]*)/.exec(html.slice(i));
    if (!m) { i += 1; continue; }
    const tag = { name: m[1].toLowerCase(), attrs: {} };
    i += m[0].length;
    for (;;) {
      while (/[\s/]/.test(html[i] || '')) i += 1;
      if (i >= html.length || html[i] === '>') { i += 1; break; }
      let name = '';
      while (i < html.length && !/[\s/>=]/.test(html[i])) name += html[i++];
      while (/\s/.test(html[i] || '')) i += 1;
      let value = '';
      if (html[i] === '=') {
        i += 1;
        while (/\s/.test(html[i] || '')) i += 1;
        const q = html[i];
        if (q === '"' || q === "'") {
          const end = html.indexOf(q, i + 1);
          value = html.slice(i + 1, end === -1 ? html.length : end);
          i = end === -1 ? html.length : end + 1;
        } else {
          while (i < html.length && !/[\s>]/.test(html[i])) value += html[i++];
        }
      }
      tag.attrs[name.toLowerCase()] = decode(value);
    }
    out.push(tag);
  }
  return out;
}

// Every tag and attribute in `html` is one the template itself writes.
function shape(html, allowed, where) {
  const found = tags(html);
  for (const t of found) {
    check(`${where}: unexpected <${t.name}>`, t.name in allowed);
    for (const a of Object.keys(t.attrs)) {
      check(`${where}: unexpected attribute ${a} on <${t.name}>`, (allowed[t.name] || []).includes(a));
    }
  }
  return found;
}

// ── Stubs ───────────────────────────────────────────────────────────────────

const textEsc = (s) => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
function element() {
  let text = '';
  return {
    innerHTML: '', style: {}, dataset: {}, value: '',
    classList: { add() {}, remove() {}, toggle() {} },
    set textContent(v) { text = v == null ? '' : String(v); this.innerHTML = textEsc(text); },
    get textContent() { return text; },
    querySelectorAll: () => [], querySelector: () => null, addEventListener() {}, appendChild() {},
  };
}
function page() {
  const byId = {};
  return {
    byId,
    createElement: () => element(),
    getElementById: (id) => (byId[id] ||= element()),
    querySelectorAll: () => [], querySelector: () => null, addEventListener() {},
    body: element(),
  };
}

// A view with its imports replaced by arguments. `given` overrides the no-op default per name.
function loadView(file, returns, given = {}) {
  const raw = read('frontend', 'js', 'views', file);
  const names = new Set();
  for (const m of raw.matchAll(/^import\s+(?:\{([^}]*)\}|\*\s+as\s+(\w+))\s+from\s+.*$/gm)) {
    if (m[2]) names.add(m[2]);
    else m[1].split(',').map((s) => s.trim().split(/\s+as\s+/).pop()).filter(Boolean).forEach((n) => names.add(n));
  }
  const src = raw.replace(/^import .*$/gm, '').replace(/export\s+(async\s+)?function/g, '$1function');
  const document = given.document || page();
  const lib = loadHtmlLib(document);
  const toastStub = { success() {}, error() {}, info() {} };
  const env = { document, window: {}, ...Object.fromEntries([...names].map((n) => [n, async () => ({})])),
    toast: toastStub, ...lib, ...given };
  delete env.fmtMd;
  const keys = Object.keys(env);
  return new Function(...keys, `${src}\n;return { ${returns.join(', ')} };`)(...keys.map((k) => env[k]));
}

// ── Agents: session list and run list ───────────────────────────────────────

{
  const document = page();
  const { renderSessions, renderRuns } = loadView('agents.js', ['renderSessions', 'renderRuns'], { document });
  const sessions = HOSTILE.map((s) => ({ session_id: s, run_count: s, failed_count: s, last_activity_at: '2026-11-24 10:00:00' }));
  renderSessions(sessions, []);
  const rows = shape(document.byId['sessions-list'].innerHTML,
    { div: ['class', 'style', 'data-session'], code: ['style'], span: ['style'] }, 'agents sessions')
    .filter((t) => 'data-session' in t.attrs);
  check('one session row per session', rows.length === sessions.length);
  rows.forEach((t, i) => check(`session id intact (${i})`, t.attrs['data-session'] === HOSTILE[i]));

  const runs = HOSTILE.map((s) => ({ id: s, status: s, subagent_type: s, description: s, duration_ms: 12 }));
  renderRuns(runs);
  const runRows = shape(document.byId['runs-list'].innerHTML,
    { div: ['class', 'style', 'data-run-id', 'id'], code: [], span: ['style', 'class'] }, 'agents runs');
  const ids = runRows.filter((t) => 'data-run-id' in t.attrs);
  check('one run row per run', ids.length === runs.length);
  ids.forEach((t, i) => check(`run id intact (${i})`, t.attrs['data-run-id'] === HOSTILE[i]));
  runRows.filter((t) => (t.attrs.id || '').startsWith('run-detail-'))
    .forEach((t, i) => check(`run detail id intact (${i})`, t.attrs.id === `run-detail-${HOSTILE[i]}`));

  const agents = read('frontend', 'js', 'views', 'agents.js');
  check('agents run footer is escaped', agents.includes('${esc(run.id)} · started ${esc(run.started_at)}'));
  check('agents row lookup does not build a selector from the id', !agents.includes('.run-row[data-run-id="${'));
}

// ── Admin: system info rows and the n8n users role ──────────────────────────

{
  const { infoRow } = loadView('admin.js', ['infoRow']);
  for (const s of HOSTILE) {
    shape(infoRow('Active Instance', s), { div: ['style'], span: ['style'] }, `admin infoRow ${JSON.stringify(s)}`);
  }
  check('infoRow keeps markup the caller built',
    tags(infoRow('Configured', '<span class="pill pill-success">Yes</span>', true)).some((t) => t.attrs.class === 'pill pill-success'));
  const admin = read('frontend', 'js', 'views', 'admin.js');
  check('n8n user role is escaped', admin.includes("${esc((u.role || '').replace('global:', ''))}"));
  check('dashboard user role is escaped', admin.includes('${esc(u.role)}'));
}

// ── Backup: workflow list, download status ──────────────────────────────────

{
  const document = page();
  const workflows = HOSTILE.map((s) => ({ id: s, name: s, active: true }));
  const { loadWorkflowList } = loadView('backup.js', ['loadWorkflowList'], { document, get: async () => ({ workflows }) });
  await loadWorkflowList();
  const boxes = shape(document.byId['workflow-checklist'].innerHTML,
    { div: ['style', 'class'], label: ['style'], input: ['type', 'class', 'value', 'checked'], span: ['class', 'style'] }, 'backup list')
    .filter((t) => t.name === 'input');
  check('one checkbox per workflow', boxes.length === workflows.length);
  boxes.forEach((t, i) => check(`workflow id intact (${i})`, t.attrs.value === HOSTILE[i]));
  const backup = read('frontend', 'js', 'views', 'backup.js');
  check('download filename is escaped', backup.includes('${esc(filename)}</span>'));
  check('download error is escaped', backup.includes('<span class="pill pill-error">Failed</span> <span style="font-size:12px;color:var(--text-secondary)">${esc(e.message)}</span>'));
}

// ── Notes: search snippet ───────────────────────────────────────────────────

{
  const { snippetHtml } = loadView('notes.js', ['snippetHtml']);
  for (const s of HOSTILE) {
    shape(snippetHtml(`before <mark>hit</mark> ${s} <MARK onclick=x>`), { mark: [] }, `notes snippet ${JSON.stringify(s)}`);
  }
  check('snippet keeps the highlight', snippetHtml('a <mark>b</mark> c') === 'a <mark>b</mark> c');
  check('snippet escapes the rest', snippetHtml('<i>a</i> & <mark x>') === '&lt;i&gt;a&lt;/i&gt; &amp; &lt;mark x&gt;');
  check('snippet is not written raw', !read('frontend', 'js', 'views', 'notes.js').includes('>${item.snippet}<'));
}

// ── Containers: deploy form field ───────────────────────────────────────────

{
  const containers = read('frontend', 'js', 'views', 'containers.js');
  check('field id is escaped for the attribute', containers.includes('const inputId = attr(`ct-field-${f.id}`);'));
  check('input type comes from a fixed list', containers.includes("['text', 'password', 'number'].includes(f.type) ? f.type : 'text'")
    && containers.includes('type="${inputType}"') && !containers.includes('type="${f.type}"'));
}

// ── Workflows: AI analysis ──────────────────────────────────────────────────

{
  const workflows = read('frontend', 'js', 'views', 'workflows.js');
  check('the workflow id from n8n is escaped in the row attribute',
    workflows.includes('data-id="${attr(w.id)}"') && !/data-id="\$\{w\.id\}"/.test(workflows));
  check('the selected row is found by its dataset, not by a selector built from the id',
    !/querySelector\(`[^`]*\$\{id\}/.test(workflows));
  check('AI analysis goes through the chat renderer', workflows.includes("renderChatMarkdown(answer || 'No response')"));
  check('AI analysis is not put in an inline handler', !/onclick="navigator\.clipboard\.writeText\(\$\{/.test(workflows));
  check('AI analysis is not formatted by hand', !workflows.includes(".replace(/\\n/g, '<br>')"));
}

// ── Proxmox module: guest row ───────────────────────────────────────────────

{
  const document = page();
  const src = read('modules', 'proxmox', 'static', 'module.js');
  class MutationObserver { observe() {} }
  const { guestRow, esc } = new Function('window', 'document', 'MutationObserver', 'setInterval', 'clearInterval',
    `${src.replace("if ($('pmx-root'))", 'if (false)')}\n;return { guestRow, esc };`)({}, document, MutationObserver, () => 0, () => {});
  const BUTTON = ['type', 'class', 'style', 'data-node', 'data-type', 'data-vmid', 'data-name', 'data-action'];
  HOSTILE.forEach((s, i) => {
    const row = shape(guestRow({ node: s, type: s, vmid: s, name: s, status: 'stopped' }),
      { tr: ['style'], td: ['style'], span: ['style'], button: BUTTON }, `proxmox guest ${i}`);
    const buttons = row.filter((t) => t.name === 'button');
    check(`proxmox guest ${i}: buttons rendered`, buttons.length >= 2);
    for (const b of buttons) {
      check(`proxmox guest ${i}: data attributes intact`,
        b.attrs['data-node'] === s && b.attrs['data-type'] === s && b.attrs['data-vmid'] === s && b.attrs['data-name'] === s);
    }
  });
  check('proxmox esc covers both quotes', esc(`a"b'c<d>&`) === 'a&quot;b&#39;c&lt;d&gt;&amp;');
}

if (failures.length) {
  console.error(failures.join('\n'));
  process.exit(1);
}
console.log('ok: no hostile value leaves its text node or attribute');
