// Assistant chat rendering: model output is untrusted text. Nothing in it becomes an element,
// an attribute or a link target other than http(s).
// Run: node tests/js/chat_md_check.mjs

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { loadHtmlLib } from './html_lib.mjs';

const here = dirname(fileURLToPath(import.meta.url));
const root = join(here, '..', '..', 'frontend', 'js');
const { attr, safeUrl } = loadHtmlLib();
const src = readFileSync(join(root, 'lib', 'chat-md.js'), 'utf8')
  .replace(/^import .*$/m, '').replace(/export\s+function/g, 'function');
const render = new Function('attr', 'safeUrl', `${src}\n;return renderChatMarkdown;`)(attr, safeUrl);

// Tags the renderer itself may write. Anything else in the output is a failure.
const OWN_TAGS = /<\/?(p|br|h2|h3|h4|ul|ol|li|strong|em|code|pre|a)(\s[^<>]*)?>/g;
function noForeignMarkup(out, what) {
  const rest = out.replace(OWN_TAGS, '');
  assert.ok(!/[<>]/.test(rest), `${what}: markup outside the renderer's own tags: ${rest.slice(0, 200)}`);
  for (const tag of out.match(OWN_TAGS) || []) {
    assert.ok(!/\son\w+\s*=/i.test(tag), `${what}: event handler attribute in ${tag}`);
    const href = /href="([^"]*)"/.exec(tag);
    if (href) assert.ok(/^https?:\/\//.test(href[1]), `${what}: link target ${href[1]}`);
  }
}

const HOSTILE = [
  '<img src=x onerror=alert(1)>',
  '<script>alert(1)</script>',
  '**<b onclick=alert(1)>bold</b>**',
  '`<svg onload=alert(1)>`',
  '# <iframe src=//evil.example>',
  '- <a href="javascript:alert(1)">x</a>',
  '1. <details open ontoggle=alert(1)>',
  '[click](javascript:alert(1))',
  '[click](JaVaScRiPt:alert(1))',
  '[click](data:text/html,<script>alert(1)</script>)',
  '[click](vbscript:msgbox(1))',
  '[click](https://ok.example/" onmouseover="alert(1))',
  '[click](https://ok.example/"onmouseover="alert(1))',
  "[click](https://ok.example/'onmouseover='alert(1))",
  '[<img src=x onerror=alert(1)>](https://ok.example/)',
  '```\n</code></pre><script>alert(1)</script>\n```',
  '```html\n<img src=x onerror=alert(1)>\n```',
  '\x00CB0\x00 <b>x</b>',
  'Error: <img src=x onerror=alert(1)>',
  // A code block inside a link target: its placeholder must not expand inside the href.
  '[x](https://ok.example/```\ncode\n```)',
  '[x](https://ok.example/?q=```js\n" onmouseover="alert(1)\n```)',
];
for (const input of HOSTILE) noForeignMarkup(render(input), JSON.stringify(input));

// A link target never holds markup, and the code block is still shown.
const fenced = render('[x](https://ok.example/```\ncode\n```)');
for (const m of fenced.matchAll(/href="([^"]*)"/g)) assert.ok(!/[<>\x00]/.test(m[1]), `markup in a link target: ${m[1]}`);
assert.ok(/<pre[^>]*><code>code\n<\/code><\/pre>/.test(fenced), fenced);

// The text the model wrote is still shown.
assert.ok(render('<img src=x onerror=alert(1)>').includes('&lt;img src=x onerror=alert(1)&gt;'));
assert.ok(render('[click](javascript:alert(1))').includes('[click](javascript:alert(1))'));
assert.ok(!render('[click](javascript:alert(1))').includes('<a '));

// Formatting still works.
assert.equal(render('**b** and *i* and `c`').replace(/ style="[^"]*"/g, ''),
  '<p><strong>b</strong> and <em>i</em> and <code>c</code></p>');
assert.match(render('# One\n## Two\n### Three'), /<h2[^>]*>One<\/h2><h3[^>]*>Two<\/h3><h4[^>]*>Three<\/h4>/);
assert.match(render('- a\n- b'), /<ul[^>]*><li[^>]*>a<\/li><li[^>]*>b<\/li><\/ul>/);
assert.match(render('1. a\n2. b'), /<ol[^>]*><li[^>]*>a<\/li><li[^>]*>b<\/li><\/ol>/);
assert.match(render('```js\nconst a = 1 < 2;\n```'), /<pre[^>]*><code>const a = 1 &lt; 2;\n<\/code><\/pre>/);

// An http(s) link keeps its query string and opens without an opener.
const link = render('[docs](https://docs.example/a?x=1&y=2)');
assert.ok(link.includes('<a href="https://docs.example/a?x=1&amp;y=2" target="_blank" rel="noopener noreferrer"'), link);
assert.ok(link.includes('>docs</a>'));

// Empty and non-string input.
assert.equal(render(''), '<br>');
assert.equal(render(null), '<br>');
assert.ok(render(42).includes('42'));

// The view renders assistant messages through this module only.
const view = readFileSync(join(root, 'views', 'assistant.js'), 'utf8');
assert.ok(view.includes("import { renderChatMarkdown } from '../lib/chat-md.js';"));
assert.ok(view.includes('isUser ? esc(content) : renderChatMarkdown(content)'));
assert.ok(!/function renderMarkdown\b/.test(view), 'the view carries no renderer of its own');

console.log('chat_md_check: ok');
