// Escape helper checks for frontend/js.
//
//   1. frontend/js/lib/html.js is the only file that defines an escape helper.
//      A view imports esc (text), attr (attributes) and jsStr (a JS string in
//      an inline handler) from it.
//   2. attr() keeps a value inside a quoted attribute, and jsStr() hands an
//      inline handler exactly the stored string.
//   3. safeUrl() lets only http(s) and relative URLs through as link targets,
//      and every `href="${...}"` under frontend/js goes through it or is a
//      reviewed exception.
//
// Exits non-zero (failing the pytest wrapper) on any violation.

import { readdirSync, readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join, relative } from 'node:path';
import { loadHtmlLib } from './html_lib.mjs';

const here = dirname(fileURLToPath(import.meta.url));
const root = join(here, '..', '..', 'frontend', 'js');
const failures = [];

// ── 1. No local copies ──────────────────────────────────────────────────────

function jsFiles(dir) {
  return readdirSync(dir, { withFileTypes: true }).flatMap((e) => {
    const p = join(dir, e.name);
    return e.isDirectory() ? jsFiles(p) : e.name.endsWith('.js') ? [p] : [];
  });
}

// esc, _esc, escHtml, escapeHtml, escape, attr, escAttr, escapeAttr, jsStr, jsAttr and the like.
const NAME = '_?(?:esc(?:ape)?(?:html|attr)?|attr|js(?:str|attr))';
const DEFINITION = new RegExp(`(?:\\bfunction\\s+(${NAME})\\s*\\(|\\b(?:const|let|var)\\s+(${NAME})\\s*=)`, 'i');

for (const file of jsFiles(root)) {
  const rel = relative(root, file);
  if (rel === join('lib', 'html.js')) continue;
  readFileSync(file, 'utf8').split('\n').forEach((line, i) => {
    const m = DEFINITION.exec(line);
    if (m) failures.push(`${rel}:${i + 1} defines ${m[1] || m[2]}; import it from lib/html.js`);
  });
}

// ── 2. The helpers hold hostile values ──────────────────────────────────────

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
const { esc, attr, jsStr, safeUrl } = loadHtmlLib();

const ENT = { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'" };
const decode = (s) => s.replace(/&(#x[0-9a-f]+|#\d+|[a-z]+);/gi, (m, e) => {
  if (e[0] !== '#') return e.toLowerCase() in ENT ? ENT[e.toLowerCase()] : m;
  return String.fromCodePoint(e[1].toLowerCase() === 'x' ? parseInt(e.slice(2), 16) : parseInt(e.slice(1), 10));
});

for (const value of HOSTILE) {
  const text = esc(value);
  if (/[<>]/.test(text) || decode(text) !== value) failures.push(`esc() does not hold ${JSON.stringify(value)}`);

  const a = attr(value);
  if (/["'<>]/.test(a) || decode(a) !== value) failures.push(`attr() does not hold ${JSON.stringify(value)}`);

  // onclick="got('<jsStr>')": the browser decodes the attribute, then runs it.
  const j = jsStr(value);
  if (/["<]/.test(j)) failures.push(`jsStr() leaves the attribute: ${JSON.stringify(value)}`);
  const win = { got: [] };
  try {
    new Function('window', `window.got.push('${decode(j)}')`)(win);
  } catch (e) {
    failures.push(`jsStr() handler does not parse for ${JSON.stringify(value)}: ${e.message}`);
  }
  if (win.got.length !== 1 || win.got[0] !== value || win.pwned) {
    failures.push(`jsStr() handler got ${JSON.stringify(win.got)} for ${JSON.stringify(value)}`);
  }
}
for (const [name, fn] of Object.entries({ esc, attr, jsStr })) {
  if (fn(null) !== '' || fn(undefined) !== '') failures.push(`${name}(null) is not empty`);
  if (fn(0) !== '0') failures.push(`${name}(0) is not "0"`);
}

// ── 3. Link targets ─────────────────────────────────────────────────────────

const LINK_OK = [
  'https://n8n.example/workflow/1',
  'http://localhost:5678',
  'HTTPS://N8N.EXAMPLE/x',
  'https://n8n.example/?next=javascript:alert(1)',
  '//cdn.example/x',
  '/settings/mcp',
  '/workflows/abc?x=1#y',
  'workflows/abc',
  '?ws=all',
  '#top',
  'javascript&colon;alert(1)',  // no scheme once attr() has escaped the &: a relative path
];
const LINK_BLOCKED = [
  'javascript:alert(1)',
  'JaVaScRiPt:alert(1)',
  ' javascript:alert(1)',
  '\tjavascript:alert(1)',
  '\n javascript:alert(1)',
  '\u0001javascript:alert(1)',
  'java\nscript:alert(1)',
  'java\tscript:alert(1)',
  'javascript://n8n.example/%0aalert(1)',
  'data:text/html,<script>alert(1)</script>',
  'vbscript:msgbox(1)',
  'file:///etc/passwd',
  'blob:https://n8n.example/1',
  'about:blank',
  'mailto:a@n8n.example',
  'ftp://n8n.example/x',
  'x-custom:run',
  'http://[not-a-host',
  '',
  '   ',
  null,
  undefined,
];
// What the browser does with the attribute: decode it, then resolve it against the page.
const linkScheme = (out, base) => { try { return new URL(decode(attr(out)), base).protocol; } catch { return 'invalid'; } };
const WEB = ['http:', 'https:'];

for (const value of LINK_OK) {
  if (safeUrl(value) !== value) failures.push(`safeUrl() changed ${JSON.stringify(value)} to ${JSON.stringify(safeUrl(value))}`);
}
if (safeUrl('  https://n8n.example/x  ') !== 'https://n8n.example/x') failures.push('safeUrl() does not trim');
for (const value of LINK_BLOCKED) {
  if (safeUrl(value) !== '#') failures.push(`safeUrl() lets ${JSON.stringify(value)} through as ${JSON.stringify(safeUrl(value))}`);
}
for (const value of [...LINK_OK, ...LINK_BLOCKED, ...HOSTILE, ...HOSTILE.map((h) => `https://n8n.example/${h}`), ...HOSTILE.map((h) => `javascript:${h}`)]) {
  const out = safeUrl(value);
  if (/["'<>]/.test(attr(out))) failures.push(`attr(safeUrl()) leaves the attribute: ${JSON.stringify(value)}`);
  for (const base of ['http://app.example/fleet', 'https://app.example/settings/mcp']) {
    if (!WEB.includes(linkScheme(out, base))) failures.push(`safeUrl() result is not an http(s) link: ${JSON.stringify(value)}`);
  }
}

// The expression inside `href="${ ... }"`, braces balanced.
function hrefExpressions(source) {
  const out = [];
  const start = /href=\\?["']?\$\{/g;
  for (let m; (m = start.exec(source));) {
    let depth = 1;
    let i = start.lastIndex;
    while (i < source.length && depth > 0) {
      if (source[i] === '{') depth += 1;
      else if (source[i] === '}') depth -= 1;
      i += 1;
    }
    out.push({ expr: source.slice(start.lastIndex, i - 1).trim(), line: source.slice(0, m.index).split('\n').length });
  }
  return out;
}

// Link targets that never hold a server-supplied scheme. Each is checked or built in its file.
const HREF_REVIEWED = new Set([
  'app.js: attr(instanceOpenUrl(inst))',                // instanceOpenUrl() returns '' unless http(s)
  'components/connect-n8n-guide.js: attr(safeUrl)',     // a local built by smartN8nUrl() from the page address
  'lib/html.js: attr(u)',                               // fmtMd() matches http(s) links only
  'views/errors.js: attr(n8nExecUrl)',                  // executionLink() checks the protocol
  'views/fleet-health.js: attr(url)',                   // tested against /^https?:/ where it is built
  'views/langgraph.js: STUDIO_URL',                     // constant
  'wizard.js: guide.link.url',                          // constant
  'wizard.js: cur.keyUrl',                              // constant
]);
let hrefs = 0;
for (const file of jsFiles(root)) {
  const rel = relative(root, file).split('\\').join('/');
  for (const { expr, line } of hrefExpressions(readFileSync(file, 'utf8'))) {
    hrefs += 1;
    if (expr.includes('safeUrl(') || HREF_REVIEWED.has(`${rel}: ${expr}`)) continue;
    failures.push(`${rel}:${line} href="\${${expr}}" does not go through safeUrl(); wrap it as attr(safeUrl(...))`);
  }
}
if (hrefs < 20) failures.push(`only ${hrefs} href sinks found; the scan no longer matches the source`);
// A reviewed exception whose sink is gone is removed from the list.
for (const key of HREF_REVIEWED) {
  const [rel, expr] = key.split(': ');
  const src = readFileSync(join(root, rel), 'utf8');
  if (!hrefExpressions(src).some((h) => h.expr === expr)) failures.push(`reviewed href ${key} no longer exists; remove it from HREF_REVIEWED`);
}
// The named sinks use it.
for (const [rel, needle] of [
  ['views/langgraph.js', 'safeUrl(run.trace_url)'],
  ['views/containers.js', 'safeUrl(t.documentation_url)'],
  ['views/containers.js', 'safeUrl(m.url)'],
  ['views/containers.js', 'safeUrl(instanceUrl)'],
  ['views/queues.js', 'safeUrl(`${c.n8n_url'],
  ['views/agents.js', 'safeUrl(execUrl)'],
  ['views/settings-org.js', 'safeUrl(spUrls.sp_metadata_url)'],
]) {
  if (!readFileSync(join(root, rel), 'utf8').includes(needle)) failures.push(`${rel} no longer has ${needle}`);
}

if (failures.length) {
  console.error(failures.join('\n'));
  process.exit(1);
}
console.log('ok');
