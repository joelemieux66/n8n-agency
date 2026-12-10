// Brand rules that are easy to break one line at a time (issue #53).
//
//   1. No hard-coded hex colour in frontend/js: views use the tokens in base.css.
//      The few literals that must stay are listed below with the reason.
//   2. An uppercase label uses the mono face ("mono only in caps").
//   3. One ellipsis style in visible copy: the single character.
//   4. No "N/A" placeholder in view copy.
// Exits non-zero on any violation.

import { readFileSync, readdirSync, statSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join, relative } from 'node:path';

const here = dirname(fileURLToPath(import.meta.url));
const frontend = join(here, '..', '..', 'frontend');

function walk(dir, ext, out = []) {
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) walk(p, ext, out);
    else if (ext.some((e) => name.endsWith(e))) out.push(p);
  }
  return out;
}
const rel = (p) => relative(frontend, p).split('\\').join('/');
const jsFiles = walk(join(frontend, 'js'), ['.js']);
const cssFiles = walk(join(frontend, 'css'), ['.css']);
const htmlFiles = ['index.html', 'login.html'].map((f) => join(frontend, f));

let failures = 0;
const fail = (msg) => { failures++; console.error(`FAIL ${msg}`); };
const isComment = (line) => /^\s*(\/\/|\*|\/\*)/.test(line);

// ── 1. hex colours ────────────────────────────────────────────────────────────
// file -> [pattern a line must match to be allowed, why]
const HEX_ALLOWED = {
  'js/views/settings.js': [/COLORS = \[|cred-color|c === \(color \|\| /, 'instance colour palette and the stored colour value: data, not theme'],
  'js/views/settings-workspaces.js': [/COLORS = \[/, 'workspace colour palette: data, not theme'],
  'js/views/codelab.js': [/'editor(\.|Cursor|LineNumber)[A-Za-z.]*': '#/, 'Monaco theme: the editor API takes literals, not CSS variables'],
  'js/components/coachmarks.js': [/<rect [^>]*fill="#(fff|000)"/, 'SVG mask: white shows, black hides'],
  'js/views/settings-account.js': [/background:#fff;padding:6px/, 'QR code needs a white quiet zone in every theme'],
};
const HEX = /#[0-9a-fA-F]{3,8}\b/g;
for (const file of jsFiles) {
  const name = rel(file);
  const allowed = HEX_ALLOWED[name];
  readFileSync(file, 'utf8').split('\n').forEach((line, i) => {
    if (isComment(line)) return;
    const hits = (line.match(HEX) || []).filter((h) => [4, 5, 7, 9].includes(h.length));
    if (!hits.length) return;
    // Entities, selectors and ids share the shape of a short hex colour.
    const stripped = line.replace(/&#\d+;|&#x[0-9a-fA-F]+;/g, '');
    const real = (stripped.match(HEX) || []).filter((h) => [4, 5, 7, 9].includes(h.length)
      && !new RegExp(`${h}[g-zG-Z_-]`).test(stripped)
      && !new RegExp(`(querySelector(All)?\\(['"\`][^)]*|anchor: '|href=")${h}`).test(stripped));
    if (!real.length) return;
    if (allowed && allowed[0].test(line)) return;
    fail(`hex colour ${real.join(', ')} in ${name}:${i + 1}; use a token from css/base.css`);
  });
}

// ── 2. uppercase labels use the mono face ─────────────────────────────────────
const UPPER = /text-transform:\s*uppercase/;
for (const file of [...jsFiles, ...htmlFiles]) {
  const lines = readFileSync(file, 'utf8').split('\n');
  lines.forEach((line, i) => {
    if (!UPPER.test(line) || line.includes('font-mono')) return;
    // A declaration inside a multi-line rule: the rule may set the face on another line.
    let a = i; while (a > 0 && !lines[a].includes('{')) a--;
    let b = i; while (b < lines.length - 1 && !lines[b].includes('}')) b++;
    if (lines.slice(a, b + 1).some((l) => l.includes('font-mono'))) return;
    fail(`uppercase without --font-mono in ${rel(file)}:${i + 1}`);
  });
}
for (const file of cssFiles) {
  const css = readFileSync(file, 'utf8').replace(/\/\*[\s\S]*?\*\//g, (c) => c.replace(/[^\n]/g, ' '));
  for (const m of css.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    if (UPPER.test(m[2]) && !m[2].includes('font-mono')) {
      const lineNo = css.slice(0, m.index + m[1].length).split('\n').length;
      fail(`uppercase without --font-mono in ${rel(file)}:${lineNo} (${m[1].trim().split('\n').pop().trim()})`);
    }
  }
}

// ── 3. one ellipsis style, 4. no N/A ──────────────────────────────────────────
const DOTS = /[A-Za-z0-9>)]\.\.\.(['"`<)\s]|$)/;
for (const file of [...jsFiles, ...htmlFiles]) {
  readFileSync(file, 'utf8').split('\n').forEach((line, i) => {
    if (isComment(line)) return;
    const code = line.split(' // ')[0];
    if (DOTS.test(code)) fail(`three dots in ${rel(file)}:${i + 1}; use the ellipsis character`);
    if (/['"`>]N\/A['"`<]/.test(code)) fail(`"N/A" in ${rel(file)}:${i + 1}; show nothing instead`);
  });
}

if (failures) { console.error(`${failures} failure(s)`); process.exit(1); }
console.log('brand rules: all checks passed');
