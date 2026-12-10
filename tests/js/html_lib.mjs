// The real escape helpers from frontend/js/lib/html.js, for harnesses that
// evaluate a view with its import lines stripped.

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const here = dirname(fileURLToPath(import.meta.url));
const src = readFileSync(join(here, '..', '..', 'frontend', 'js', 'lib', 'html.js'), 'utf8')
  .replace(/export\s+function/g, 'function');

// Text-node escaping as a browser does it for textContent -> innerHTML.
const textEsc = (s) => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
const textDocument = {
  createElement: () => ({
    innerHTML: '',
    set textContent(v) { this.innerHTML = textEsc(v == null ? '' : v); },
  }),
};

// Pass the harness's own stub document, or none for the text-only stub.
export function loadHtmlLib(document = textDocument) {
  return new Function('document', `${src}\n;return { esc, attr, jsStr, safeUrl, fmtMd };`)(document);
}
