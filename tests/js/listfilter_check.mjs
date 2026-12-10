// Long-list helper used at fleet scale: CSV in and out, and the filter bar markup.
// Run: node tests/js/listfilter_check.mjs

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { loadHtmlLib } from './html_lib.mjs';

const here = dirname(fileURLToPath(import.meta.url));
const { attr, esc } = loadHtmlLib();
const src = readFileSync(join(here, '..', '..', 'frontend', 'js', 'lib', 'listfilter.js'), 'utf8')
  .replace(/^import .*$/m, '').replace(/export\s+/g, '');
const lib = new Function('attr', 'esc',
  `${src}\n;return { parseCsv, toCsv, fromCsvCell, EXPORT_MARK, filterBar, searchText, THRESHOLD };`)(attr, esc);

// Round trip: quotes, commas, newlines, a byte-order mark, CRLF, blank lines.
const rows = [['instance_id', 'instance', 'crm_url'], ['sim-0001', 'SIM 0001 · Bluepeak, Inc.', 'https://a.example/"x"'],
  ['sim-0002', 'two\nlines', '']];
assert.deepEqual(lib.parseCsv(lib.toCsv(rows)), rows);
assert.deepEqual(lib.parseCsv('﻿a,b\r\n\r\n1,2\n'), [['a', 'b'], ['1', '2']]);
assert.deepEqual(lib.parseCsv('a,"b ""q"" c"'), [['a', 'b "q" c']]);
assert.deepEqual(lib.parseCsv(''), []);

// A cell a spreadsheet would run as a formula is neutralised.
for (const bad of ['=HYPERLINK("x")', '+1', '-2', '@SUM(A1)']) {
  const out = lib.parseCsv(lib.toCsv([[bad]]))[0][0];
  assert.equal(out, `'${bad}`, `formula cell ${bad}`);
}

// Export then import gives every value back, apostrophe-led ones included.
for (const v of ['=x', "'=foo", "''+1", "'plain", 'plain', '']) {
  assert.equal(lib.fromCsvCell(lib.parseCsv(lib.toCsv([[v, 'k']]))[0][0]), v, `round trip ${v}`);
}
// A file this app did not export keeps its cells as written.
assert.equal(lib.fromCsvCell("'=x", false), "'=x");

// Below the threshold there is no bar; above it, labels are escaped.
assert.equal(lib.filterBar('x', lib.THRESHOLD - 1), '');
const bar = lib.filterBar('x"><img>', 500, { placeholder: '<b>', statuses: [['a"', '<i>A</i>']], initial: 'a"' });
assert.ok(!/<img|<b>|<i>/.test(bar), `unescaped markup in bar: ${bar}`);
assert.ok(bar.includes('selected'), 'initial status is selected');

assert.equal(lib.searchText('SIM 0001', null, 'Group A'), 'sim 0001 group a');
console.log('listfilter ok');
