// Escaping check for the sidebar instance switcher in frontend/js/app.js.
//
// An instance id, name, colour and URL are stored strings rendered on every view.
// loadInstances() is run with hostile values and the markup is tokenised the way
// a browser reads attributes. No value may add an attribute or an element, and
// each one must arrive whole: the colour inside the dot's style, the name in the
// labels, titles and text, the URL in the link, the id as the handler argument.
//
// Exits non-zero (failing the pytest wrapper) on any violation.

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const here = dirname(fileURLToPath(import.meta.url));
const app = readFileSync(join(here, '..', '..', 'frontend', 'js', 'app.js'), 'utf8');
const html = readFileSync(join(here, '..', '..', 'frontend', 'js', 'lib', 'html.js'), 'utf8');

// One top-level function: a one-liner, or `function name(` to its closing brace at column 0.
function cut(src, name) {
  const m = new RegExp(`^(async )?function ${name}\\(`, 'm').exec(src);
  if (!m) throw new Error(`${name} not found`);
  const eol = src.indexOf('\n', m.index);
  if (src[eol - 1] === '}') return src.slice(m.index, eol + 1);
  return src.slice(m.index, src.indexOf('\n}\n', m.index) + 3);
}
const lib = html.replace(/export\s+function/g, 'function');
const src = ['loadInstances', 'instanceOpenUrl'].map((n) => cut(app, n)).join('\n')
  + ['esc', 'attr', 'jsStr'].map((n) => cut(lib, n)).join('\n');

const HOSTILE = [
  '#f00\');window.pwned=1;//" onmouseover="window.pwned=1',
  'x" onmouseover="window.pwned=1',
  '&quot; onmouseover=&quot;window.pwned=1',
  '</span><img src=x onerror=window.pwned=1>',
  "red' onclick='window.pwned=1",
  'Plain & Sons <b>',
];
// Each field carries the hostile value; the prefixes tell the fields apart.
const stored = HOSTILE.map((s, i) => ({ id: `id${i} ${s}`, name: `name${i} ${s}`, color: s, url: `https://n8n.example/${i}?q=${s}` }));
// A URL that is not http(s) gets no link.
stored.push({ id: 'js', name: 'js', color: '#0f0', url: 'javascript:window.pwned=1' });
let instances = [];

const textEsc = (s) => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
function element() {
  let text = '';
  return {
    innerHTML: '',
    set textContent(v) { text = v == null ? '' : String(v); this.innerHTML = textEsc(text); },
    get textContent() { return text; },
  };
}
const list = element();
const document = { createElement: () => element(), getElementById: (id) => (id === 'instance-selector' ? list : null) };
// Calls the row handlers make.
let switched = [];
const window = { __switchInstance: (...args) => { switched.push(args); } };

const { loadInstances } = new Function(
  'get', 'setScopeIds', 'document', 'window', src + '\n;return { loadInstances };',
)(async () => ({ instances, fleet_wide: true }), () => {}, document, window);

const ENT = { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'" };
const decode = (s) => s.replace(/&(#x[0-9a-f]+|#\d+|[a-z]+);/gi, (m, e) => {
  if (e[0] !== '#') return e.toLowerCase() in ENT ? ENT[e.toLowerCase()] : m;
  return String.fromCodePoint(e[1].toLowerCase() === 'x' ? parseInt(e.slice(2), 16) : parseInt(e.slice(1), 10));
});

// Tags with their attributes, read the way the HTML tokeniser reads a start tag.
function tags(markup) {
  const out = [];
  let i = 0;
  while ((i = markup.indexOf('<', i)) !== -1) {
    const m = /^<([a-zA-Z][^\s/>]*)/.exec(markup.slice(i));
    if (!m) { i += 1; continue; }
    const tag = { name: m[1].toLowerCase(), attrs: {} };
    i += m[0].length;
    for (;;) {
      while (/[\s/]/.test(markup[i] || '')) i += 1;
      if (i >= markup.length || markup[i] === '>') { i += 1; break; }
      let name = '';
      while (i < markup.length && !/[\s/>=]/.test(markup[i])) name += markup[i++];
      while (/\s/.test(markup[i] || '')) i += 1;
      let value = '';
      if (markup[i] === '=') {
        i += 1;
        while (/\s/.test(markup[i] || '')) i += 1;
        const q = markup[i];
        if (q === '"' || q === "'") {
          const end = markup.indexOf(q, i + 1);
          value = markup.slice(i + 1, end === -1 ? markup.length : end);
          i = end === -1 ? markup.length : end + 1;
        } else {
          while (i < markup.length && !/[\s>]/.test(markup[i])) value += markup[i++];
        }
      }
      tag.attrs[name.toLowerCase()] = decode(value);
    }
    // Text up to the next tag.
    const next = markup.indexOf('<', i);
    tag.text = decode(markup.slice(i, next === -1 ? markup.length : next));
    out.push(tag);
  }
  return out;
}

const failures = [];
const check = (name, ok) => { if (!ok) failures.push(name); };
const ALLOWED = { details: ['class', 'id'], summary: ['class', 'aria-label'], div: ['class', 'data-search', 'data-shown', 'hidden'],
  input: ['type', 'class', 'placeholder', 'aria-label', 'oninput'],
  button: ['class', 'type', 'aria-current', 'onclick'], span: ['class', 'style'],
  a: ['class', 'href', 'target', 'rel', 'title', 'aria-label'],
  svg: ['class', 'viewbox', 'aria-hidden'], path: ['d'] };
const withClass = (found, name, cls) => found.filter((t) => t.name === name && (t.attrs.class || '').split(/\s+/).includes(cls));
const names = (t) => Object.keys(t.attrs).sort().join(',');
const linked = stored.filter((inst) => inst.url.startsWith('https://'));

// Each hostile instance takes a turn as the active one, which the summary shows.
for (let k = 0; k < HOSTILE.length; k += 1) {
  instances = stored.map((inst, i) => ({ ...inst, active: i === k }));
  const active = instances[k];
  await loadInstances();
  const found = tags(list.innerHTML);
  check('markup rendered', found.length > 0);
  for (const t of found) {
    check(`unexpected <${t.name}>`, t.name in ALLOWED);
    for (const a of Object.keys(t.attrs)) {
      check(`unexpected attribute ${a} on <${t.name}>`, (ALLOWED[t.name] || []).includes(a));
    }
  }

  const summary = found.filter((t) => t.name === 'summary');
  check(`one summary (${k})`, summary.length === 1);
  check(`name stays inside the summary label (${k})`, summary[0]?.attrs['aria-label'] === `Instance: ${active.name}. Switch instance`);
  check(`name is the header text (${k})`, withClass(found, 'span', 'sb-switch-name')[0]?.text === active.name);

  const dots = withClass(found, 'span', 'instance-dot');
  check(`one dot for the header and one per instance (${k})`, dots.length === instances.length + 1);
  check(`style only on the dots (${k})`, found.every((t) => !('style' in t.attrs) || dots.includes(t)));
  [active, ...instances].forEach((inst, i) => {
    check(`colour stays inside style (${k}/${i})`, dots[i]?.attrs.style === `background:${inst.color}` && names(dots[i]) === 'class,style');
  });

  check(`one row per instance (${k})`, withClass(found, 'div', 'instance-line').length === instances.length);
  // The search text is the name, lower-cased, held inside its attribute.
  withClass(found, 'div', 'instance-line').forEach((row, i) => {
    check(`name stays inside data-search (${k}/${i})`, row.attrs['data-search'] === String(instances[i].name).toLowerCase());
  });
  const rowNames = withClass(found, 'span', 'instance-item-name');
  const items = withClass(found, 'button', 'instance-item');
  check(`one button and one name per instance (${k})`, items.length === instances.length && rowNames.length === instances.length);
  instances.forEach((inst, i) => {
    check(`name is the row text (${k}/${i})`, rowNames[i]?.text === inst.name);
    // The handler runs as the browser would run it: one call, with the id.
    switched = [];
    try { new Function('window', items[i]?.attrs.onclick)(window); } catch { switched.push(['threw']); }
    check(`id is the handler argument (${k}/${i})`, switched.length === 1 && switched[0].length === 1 && switched[0][0] === inst.id);
  });

  const links = withClass(found, 'a', 'instance-open');
  check(`one link per http(s) instance (${k})`, links.length === linked.length && found.filter((t) => t.name === 'a').length === linked.length);
  linked.forEach((inst, i) => {
    const t = links[i];
    check(`link has its attributes and no other (${k}/${i})`, t && names(t) === 'aria-label,class,href,rel,target,title');
    check(`URL stays inside href (${k}/${i})`, t?.attrs.href === inst.url);
    check(`name stays inside the link title and label (${k}/${i})`,
      t?.attrs.title === `Open ${inst.name} in n8n` && t?.attrs['aria-label'] === `Open ${inst.name} in n8n`);
  });
}
check('no handler ran hostile code', !('pwned' in window));

if (failures.length) {
  console.error([...new Set(failures)].join('\n'));
  process.exit(1);
}
console.log('ok');
