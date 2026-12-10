// The bundled youtube-research module builds one link from job data (issue #53).
//
// The module runs isolated and cannot import frontend/js/lib/html.js, so it
// carries its own scheme check. This runs that function against hostile and
// ordinary values and checks the link template goes through it.
// Exits non-zero on any violation.

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const here = dirname(fileURLToPath(import.meta.url));
const src = readFileSync(join(here, '..', '..', 'modules', 'youtube-research', 'static', 'module.js'), 'utf8');

let failures = 0;
const check = (label, ok) => { if (!ok) { failures++; console.error(`FAIL ${label}`); } };

const m = src.match(/function httpUrl\(value\) \{[\s\S]*?\n\}\n/);
check('module.js defines httpUrl', !!m);
const httpUrl = m ? new Function(`${m[0]}; return httpUrl;`)() : () => '';

const BLOCKED = [
  'javascript:alert(1)', 'JaVaScRiPt:alert(1)', ' javascript:alert(1)', 'java\tscript:alert(1)', 'data:text/html,<script>1</script>',
  'vbscript:x', 'file:///etc/passwd', 'blob:https://x/1', '//evil.example/x', '/relative', 'youtube.com/watch?v=1', '', null, undefined,
];
for (const value of BLOCKED) check(`blocked: ${JSON.stringify(value)}`, httpUrl(value) === '#');

const ALLOWED = ['https://www.youtube.com/watch?v=abc', 'http://example.com/a?b=1&c=2', ' HTTPS://Example.com/x '];
for (const value of ALLOWED) {
  const out = httpUrl(value);
  check(`allowed: ${value}`, /^https?:\/\//.test(out) && ['http:', 'https:'].includes(new URL(out).protocol));
}
// A double quote cannot close the attribute the URL is written into.
for (const value of ['https://example.com/a"onmouseover="alert(1)', 'https://example.com/?q="x"', 'https://example.com/#"x"']) {
  check(`no double quote: ${value}`, !httpUrl(value).includes('"'));
}

check('the link goes through httpUrl', src.includes('href="${esc(httpUrl(job.url))}"'));
check('no href built from data without it', !/href="\$\{esc\((?!httpUrl\()/.test(src));

if (failures) { console.error(`${failures} failure(s)`); process.exit(1); }
console.log('module link: all checks passed');
