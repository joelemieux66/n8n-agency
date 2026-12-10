// Shared markdown rendering (frontend/js/lib/markdown.js): the text is untrusted. Raw HTML in it
// stays text, links are http(s) only, images become links, and a result that holds anything but
// the renderer's own markup is shown preformatted. Runs the real vendored marked.
// Run: node tests/js/markdown_safe_check.mjs

import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { dirname, join } from 'node:path';
import { loadHtmlLib } from './html_lib.mjs';

const here = dirname(fileURLToPath(import.meta.url));
const frontend = join(here, '..', '..', 'frontend');
const marked = pathToFileURL(join(frontend, 'vendor', 'marked', 'marked.esm.js')).href;

// The module as shipped, with its two imports pointed at this harness.
globalThis.__htmlLib = loadHtmlLib();
const src = readFileSync(join(frontend, 'js', 'lib', 'markdown.js'), 'utf8')
  .replace(/^import .*from '\.\/html\.js';$/m, 'const { esc, attr, safeUrl } = globalThis.__htmlLib;')
  .replace("import('marked')", `import(${JSON.stringify(marked)})`);
assert.ok(!/^import /m.test(src) && src.includes(marked), 'markdown.js imports changed; update this harness');
const dir = mkdtempSync(join(tmpdir(), 'md-check-'));
const file = join(dir, 'markdown.mjs');
writeFileSync(file, src);
const { renderMd, isOwnMarkup } = await import(pathToFileURL(file).href);
rmSync(dir, { recursive: true, force: true });

// An independent reading of the output: every tag is one the renderer writes, none carries an
// event handler, a style or a src, and every link target is http(s).
const TAG = /<\/?([a-zA-Z][\w-]*)((?:\s[^<>]*)?)>/g;
const ALLOWED = new Set(['p', 'br', 'hr', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'ul', 'ol', 'li', 'strong', 'em', 'del',
  'code', 'pre', 'blockquote', 'a', 'table', 'thead', 'tbody', 'tr', 'th', 'td', 'input']);
function inert(out, what) {
  assert.ok(!/[<>]/.test(out.replace(TAG, '')), `${what}: stray < or > in ${out.slice(0, 200)}`);
  for (const m of out.matchAll(TAG)) {
    assert.ok(ALLOWED.has(m[1].toLowerCase()), `${what}: <${m[1]}> in the output`);
    // Attribute names only: every value is double-quoted, so what is left has no = and no quote.
    const names = m[2].replace(/="[^"]*"/g, '');
    assert.ok(!/[="']/.test(names), `${what}: unquoted attribute value in ${m[0]}`);
    assert.ok(!/\b(on\w+|style|src|srcdoc|formaction|action)\b/i.test(names), `${what}: attribute in ${m[0]}`);
    const href = /href="([^"]*)"/.exec(m[2]);
    if (href) assert.ok(/^https?:\/\//.test(href[1]), `${what}: link target ${href[1]}`);
  }
}

const HOSTILE = [
  '<img src=x onerror=alert(1)>',
  '<script>alert(1)</script>',
  'text <script>alert(1)</script> text',
  '<div onclick="alert(1)">block</div>',
  '**<b onclick=alert(1)>bold</b>**',
  '# <iframe src=//evil.example></iframe>',
  '- <svg onload=alert(1)>',
  '> <details open ontoggle=alert(1)>x</details>',
  '| a |\n|---|\n| <img src=x onerror=alert(1)> |',
  '```\n</code></pre><img src=x onerror=alert(1)>\n```',
  '```"><img src=x onerror=alert(1)>\ncode\n```',
  '`</code><img src=x onerror=alert(1)>`',
  '[click](javascript:alert(1))',
  '[click](JaVaScRiPt:alert(1))',
  '[click](\tjavascript:alert(1))',
  '[click](data:text/html,<script>alert(1)</script>)',
  '[click](vbscript:msgbox(1))',
  '[click](/api/admin/reset)',
  '[click](https://example.com "t\\" onmouseover=\\"alert(1)")',
  '[x]: javascript:alert(1)\n\n[click][x]',
  '<javascript:alert(1)>',
  '![alt](https://evil.example/pixel.png?d=secret)',
  '![alt](javascript:alert(1))',
  '![a"onerror="alert(1)](https://example.com/x.png)',
  // Text inside a raw block is not escaped by marked itself.
  'a <pre><img src=x onerror=alert(1) \n\nnext paragraph',
  'a <script>x</script><img src=x onerror=alert(1) ',
  '<pre>\n<img src=x onerror=alert(1)>\n</pre>',
  '<style>*{}</style><img src=x onerror=alert(1) x="',
  '<!-- comment --><img src=x onerror=alert(1)>',
  '<![CDATA[<img src=x onerror=alert(1)>]]>',
  '<?php echo 1 ?><img src=x onerror=alert(1)>',
  '<a href="https://example.com" onclick="alert(1)">x</a>',
  '<input onfocus=alert(1) autofocus>',
  '&lt;img src=x onerror=alert(1)&gt; and <img src=x onerror=alert(1)>',
  'Workflow "<img src=x onerror=alert(1)>" failed in node `</code><script>alert(1)</script>`',
];
for (const text of HOSTILE) inert(await renderMd(text), JSON.stringify(text));

// Raw HTML stays readable as text.
const shown = await renderMd('before <img src=x onerror=alert(1)> after');
assert.ok(shown.includes('&lt;img src=x onerror=alert(1)&gt;'), shown);

// An image is a link to it, never an <img>.
const image = await renderMd('![chart](https://example.com/c.png)');
assert.ok(!/<img/i.test(image) && image.includes('href="https://example.com/c.png"') && image.includes('>chart</a>'), image);

// Links open in a new tab without a handle on this page; a target that is not http(s) leaves the label.
const link = await renderMd('[docs](https://docs.example.com/a?b=1&c=2)');
assert.ok(link.includes('<a href="https://docs.example.com/a?b=1&amp;c=2" target="_blank" rel="noopener noreferrer">docs</a>'), link);
const dead = await renderMd('[click](javascript:alert(1))');
assert.ok(!dead.includes('<a') && dead.includes('click'), dead);

// A report as the agent writes it renders as markdown, not as the preformatted fallback.
const REPORT = [
  '# Triage', '', '## Cause', '', 'The node **HTTP Request** failed with `ECONNREFUSED`.', 'Second line.', '',
  '- one', '- two', '  - nested', '', '1. first', '2. second', '', '- [x] done', '- [ ] open', '',
  '> quoted', '', '| Node | Status |', '|:--|--:|', '| A | ok |', '', '---', '',
  '```js', 'const a = 1 < 2 && "x" > \'y\';', '```', '', '~~old~~ *new* a < b > c & d "quoted"',
  '', 'See [the docs](https://docs.n8n.io/) or <https://example.com/x>.',
].join('\n');
const report = await renderMd(REPORT);
assert.ok(!report.startsWith('<pre style="white-space:pre-wrap'), `fell back to preformatted: ${report.slice(0, 300)}`);
for (const part of ['<h1>', '<h2>', '<strong>HTTP Request</strong>', '<code>ECONNREFUSED</code>', '<br>', '<ul>', '<ol>',
  '<blockquote>', '<table>', '<th align="left">', '<td align="right">', '<hr>', '<pre><code class="language-js">',
  '<del>old</del>', '<em>new</em>', 'type="checkbox"', 'a &lt; b &gt; c &amp; d']) {
  assert.ok(report.includes(part), `report lacks ${part}: ${report}`);
}
inert(report, 'report');

// The last check on its own: what it lets through and what it refuses.
for (const ok of ['<p>a</p>', '<p>a<br>b</p>', '<pre><code class="language-js">x</code></pre>', '<hr>', '<hr />',
  '<a href="https://example.com/" title="t" target="_blank" rel="noopener noreferrer">x</a>',
  '<input checked="" disabled="" type="checkbox">', '<ol start="3"><li>x</li></ol>', 'a &lt; b']) {
  assert.ok(isOwnMarkup(ok), `refused: ${ok}`);
}
for (const bad of ['<img src="https://example.com/x.png">', '<script>x</script>', '<p onclick="x">a</p>',
  '<p style="x">a</p>', '<a href="javascript:alert(1)">x</a>', '<a href="/api/admin/reset">x</a>', '<a href=x>y</a>',
  '<p>a</p><', '<p>a > b</p>', '<iframe></iframe>', '<svg>', '<p\nonclick="x">', '<a href="https://x" id="y">z</a>',
  '<form>', '<P ONCLICK="x">']) {
  assert.ok(!isOwnMarkup(bad), `let through: ${bad}`);
}

// Text that would fail the check is shown whole, escaped.
assert.equal(await renderMd(''), '<p style="color:var(--text-muted)">(empty)</p>');

console.log(`ok: ${HOSTILE.length} hostile inputs inert, report renders, own-markup check holds`);
