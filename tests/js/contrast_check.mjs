// Contrast of the two official themes, computed from the token values (issue #53).
//
// Reads frontend/themes/n8n-dark.json and n8n-light.json, resolves aliases
// through the :root block of base.css, and applies the WCAG 2 contrast formula.
// Asserted: 3:1 for the edge of a control and the focus ring against every
// surface they sit on, 4.5:1 for badge, pill and body text. Decorative
// hairlines are printed, not asserted. Exits non-zero on any violation.

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const here = dirname(fileURLToPath(import.meta.url));
const frontend = join(here, '..', '..', 'frontend');
const read = (...p) => readFileSync(join(frontend, ...p), 'utf8');

const baseCss = read('css', 'base.css');
const componentsCss = read('css', 'components.css');

// Custom properties of the first :root block: brand tokens plus the aliases views use.
function rootTokens(css) {
  const block = css.slice(css.indexOf(':root'), css.indexOf('\n}', css.indexOf(':root')));
  const out = {};
  for (const m of block.matchAll(/--([a-z0-9-]+):\s*([^;]+);/g)) out[m[1]] = m[2].trim();
  return out;
}
const ROOT = rootTokens(baseCss);

function tokensFor(themeId) {
  const theme = JSON.parse(read('themes', `${themeId}.json`));
  return { ...ROOT, ...theme.colors };
}

function parseColor(value, tokens, depth = 0) {
  const v = String(value).trim();
  if (depth > 8) throw new Error(`alias loop at ${v}`);
  let m = v.match(/^var\(--([a-z0-9-]+)\)$/);
  if (m) {
    if (!(m[1] in tokens)) throw new Error(`unknown token --${m[1]}`);
    return parseColor(tokens[m[1]], tokens, depth + 1);
  }
  m = v.match(/^#([0-9a-f]{6})$/i);
  if (m) return { r: parseInt(m[1].slice(0, 2), 16), g: parseInt(m[1].slice(2, 4), 16), b: parseInt(m[1].slice(4, 6), 16), a: 1 };
  m = v.match(/^rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)\s*(?:,\s*([\d.]+)\s*)?\)$/);
  if (m) return { r: +m[1], g: +m[2], b: +m[3], a: m[4] === undefined ? 1 : +m[4] };
  throw new Error(`cannot parse colour ${v}`);
}

// `over` is opaque. A translucent colour is flattened onto it first.
function flatten(c, over) {
  return { r: c.r * c.a + over.r * (1 - c.a), g: c.g * c.a + over.g * (1 - c.a), b: c.b * c.a + over.b * (1 - c.a), a: 1 };
}
function luminance({ r, g, b }) {
  const lin = (x) => { const s = x / 255; return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4; };
  return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b);
}
function ratio(a, b) {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

let failures = 0;
const rows = [];
function check(theme, label, value, minimum) {
  const ok = minimum === null || value >= minimum;
  rows.push(`${ok ? '  ok ' : ' FAIL'} ${theme.padEnd(9)} ${value.toFixed(2).padStart(5)}:1  ${minimum === null ? '(not asserted)' : `>= ${minimum}`}  ${label}`);
  if (!ok) failures++;
}

// The formula itself, against the two known ends.
const WHITE = { r: 255, g: 255, b: 255, a: 1 };
const BLACK = { r: 0, g: 0, b: 0, a: 1 };
if (Math.abs(ratio(WHITE, BLACK) - 21) > 0.001 || Math.abs(ratio(WHITE, WHITE) - 1) > 0.001) {
  console.error('FAIL contrast formula'); failures++;
}

// The declarations a check stands for. A rule that stops using the token fails here, not silently.
function ruleBody(css, selector) {
  const at = css.indexOf(`\n${selector} {`);
  if (at < 0) throw new Error(`no rule ${selector}`);
  return css.slice(at, css.indexOf('}', at));
}
function uses(css, selector, declaration, label) {
  if (!ruleBody(css, selector).includes(declaration)) { failures++; console.error(`FAIL ${label}: ${selector} should declare ${declaration}`); }
}
uses(componentsCss, 'input:not([type="checkbox"]):not([type="radio"]), select, textarea', 'border: 1px solid var(--border-control);', 'input edge');
uses(componentsCss, '.btn', 'border: 1px solid var(--border-control);', 'default button edge');
uses(baseCss, '.badge', 'background: var(--error);', 'badge fill');
uses(baseCss, '.badge', 'color: var(--bg-void);', 'badge text');
if (!('border-control' in ROOT)) { failures++; console.error('FAIL base.css defines no --border-control'); }

const SURFACES = ['bg-void', 'bg-panel', 'bg-input'];
const STATUS = ['success', 'warning', 'error', 'info'];

for (const themeId of ['n8n-dark', 'n8n-light']) {
  const t = tokensFor(themeId);
  const col = (name) => parseColor(`var(--${name})`, t);
  if (!t['border-control']) { failures++; console.error(`FAIL ${themeId} sets no border-control`); }

  for (const surface of SURFACES) {
    const bg = col(surface);
    // Edge of an input, select and default button; the focus ring.
    check(themeId, `control edge (border-control) on ${surface}`, ratio(col('border-control'), bg), 3);
    check(themeId, `focus ring (ring) on ${surface}`, ratio(col('ring'), bg), 3);
    // Text.
    check(themeId, `text-secondary on ${surface}`, ratio(flatten(col('text-secondary'), bg), bg), 4.5);
    check(themeId, `text-dim on ${surface}`, ratio(flatten(col('text-dim'), bg), bg), 4.5);
    check(themeId, `accent-text on ${surface}`, ratio(col('accent-text'), bg), 4.5);
    // Decoration: card outlines and separators. WCAG sets no minimum for these.
    check(themeId, `hairline (border-dim) on ${surface}, decorative`, ratio(col('border-dim'), bg), null);
  }

  // Global .badge: bg-void text on an error fill.
  check(themeId, '.badge text (bg-void on error)', ratio(col('bg-void'), col('error')), 4.5);
  // Status pills and chips: the status colour on its own glow, over a card and over the page.
  for (const status of STATUS) {
    for (const surface of ['bg-panel', 'bg-void']) {
      const fill = flatten(col(`${status}-glow`), col(surface));
      check(themeId, `${status} text on ${status}-glow over ${surface}`, ratio(col(status), fill), 4.5);
    }
  }
  // Neutral pill (model chips): text-secondary on bg-hover.
  check(themeId, 'pill-neutral text (text-secondary on bg-hover)', ratio(flatten(col('text-secondary'), col('bg-hover')), col('bg-hover')), 4.5);
  // Buttons.
  check(themeId, 'primary button text', ratio(col('btn-primary-fg'), col('btn-primary-bg')), 4.5);
  check(themeId, 'accent button text (on-accent on accent)', ratio(col('on-accent'), col('accent')), 4.5);
}

if (process.argv.includes('--table') || failures) console.log(rows.join('\n'));
if (failures) { console.error(`${failures} failure(s)`); process.exit(1); }
console.log(`contrast: all checks passed (${rows.length} ratios, two themes)`);
