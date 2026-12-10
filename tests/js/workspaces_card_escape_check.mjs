// Escaping checks for frontend/js/views/settings-workspaces.js.
//
// A workspace name and colour are operator-set strings that every user of the
// Settings page gets rendered into attributes and inline handlers. The card is
// rendered with hostile values, the markup is tokenised the way a browser reads
// attributes (entities decoded), and each inline handler is run. Two properties:
//
//   1. No value adds an attribute or an element of its own.
//   2. Each handler receives exactly the stored strings and runs nothing else.
//
// Exits non-zero (failing the pytest wrapper) on any violation.

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { loadHtmlLib } from './html_lib.mjs';

const here = dirname(fileURLToPath(import.meta.url));
const src = readFileSync(join(here, '..', '..', 'frontend', 'js', 'views', 'settings-workspaces.js'), 'utf8')
  .replace(/^import .*$/gm, '')
  .replace(/export\s+(async\s+)?function/g, '$1function');

const HOSTILE = [
  'x" onmouseover="window.pwned=1',
  "');window.pwned=1;//",
  '&#39;);window.pwned=1;//',
  '&quot; onmouseover=&quot;window.pwned=1',
  "\\');window.pwned=1;//",
  '</button><img src=x onerror=window.pwned=1>',
  'line one\nline two',
  'Plain & Sons <b>',
];
const workspaces = HOSTILE.map((s, i) => ({ id: `ws_${i}${s}`, name: s, color: s, instance_count: i }));

// Text-node escaping as a browser does it for textContent -> innerHTML.
const textEsc = (s) => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
function element() {
  let text = '';
  return {
    innerHTML: '',
    set textContent(v) { text = v == null ? '' : String(v); this.innerHTML = textEsc(text); },
    get textContent() { return text; },
    querySelectorAll: () => [],
    querySelector: () => null,
  };
}
const list = element();
const document = { createElement: () => element(), getElementById: (id) => (id === 'ws-list' ? list : null) };
const window = {};

const factory = new Function(
  'get', 'post', 'put', 'del', 'getWorkspace', 'toast', 'openModal', 'document', 'window', 'esc', 'attr', 'jsStr',
  src + '\n;return { loadWorkspaces, formBody };',
);
const noop = async () => ({});
const { esc, attr, jsStr } = loadHtmlLib(document);
const { loadWorkspaces, formBody } = factory(
  async () => ({ workspaces }), noop, noop, noop, () => 'ws_0', { success() {}, error() {} }, () => {}, document, window, esc, attr, jsStr,
);

const ENT = { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'" };
const decode = (s) => s.replace(/&(#x[0-9a-f]+|#\d+|[a-z]+);/gi, (m, e) => {
  if (e[0] !== '#') return e.toLowerCase() in ENT ? ENT[e.toLowerCase()] : m;
  return String.fromCodePoint(e[1].toLowerCase() === 'x' ? parseInt(e.slice(2), 16) : parseInt(e.slice(1), 10));
});

// Tags with their attributes, read the way the HTML tokeniser reads a start tag.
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

const failures = [];
const check = (name, ok) => { if (!ok) failures.push(name); };
const ALLOWED = { table: [], thead: [], tbody: [], tr: [], th: [], td: ['style'], div: ['class', 'style', 'id'],
  span: ['class', 'style', 'title', 'data-color'], button: ['class', 'onclick', 'title'],
  label: ['style'], input: ['type', 'id', 'value', 'placeholder', 'style'] };

function shape(found, where) {
  for (const t of found) {
    check(`${where}: unexpected <${t.name}>`, t.name in ALLOWED);
    for (const a of Object.keys(t.attrs)) {
      check(`${where}: unexpected attribute ${a} on <${t.name}>`, (ALLOWED[t.name] || []).includes(a));
    }
  }
}

await loadWorkspaces();
const found = tags(list.innerHTML);
shape(found, 'card');

const handlers = found.filter((t) => t.name === 'button').map((t) => t.attrs.onclick);
check('three handlers per workspace', handlers.length === workspaces.length * 3);
const calls = [];
const win = { pwned: 0 };
for (const fn of ['__renameWorkspace', '__wsProjects', '__removeWorkspace']) win[fn] = (...args) => calls.push([fn, ...args]);
for (const code of handlers) {
  try { new Function('window', code)(win); } catch (e) { failures.push(`handler does not parse: ${e.message}`); }
}
check('no handler ran injected code', win.pwned === 0);
check('one call per handler', calls.length === handlers.length);
workspaces.forEach((ws, i) => {
  const [rename = [], projects = [], remove = []] = calls.slice(i * 3, i * 3 + 3);
  check(`rename args intact (${i})`, rename[1] === ws.id && rename[2] === ws.name && rename[3] === ws.color);
  check(`projects args intact (${i})`, projects[1] === ws.id && projects[2] === ws.name && projects[3] === ws.color);
  check(`remove args intact (${i})`, remove[1] === ws.id && remove[2] === ws.name && remove[3] === ws.instance_count);
});
found.filter((t) => t.name === 'span' && t.attrs.class === 'instance-dot').forEach((t, i) => {
  check(`colour stays inside style (${i})`, t.attrs.style === `background:${workspaces[i].color}`);
});

for (const s of HOSTILE) {
  const form = tags(formBody(s, s).innerHTML);
  shape(form, 'form');
  const inputs = form.filter((t) => t.name === 'input');
  check('form name value intact', inputs[0] && inputs[0].attrs.value === s);
  check('form colour value intact', inputs[1] && inputs[1].attrs.value === s);
}

if (failures.length) {
  console.error([...new Set(failures)].join('\n'));
  process.exit(1);
}
console.log('ok');
