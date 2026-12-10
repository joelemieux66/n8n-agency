// Monaco web workers start from the app's own origin and need no eval.
//
// views/codelab.js points Monaco at /vendor/monaco/vs and names the worker file
// with MonacoEnvironment.getWorkerUrl, so the browser runs
// new Worker('/vendor/monaco/vs/base/worker/workerMain.js') with no blob: or
// data: bootstrap. This harness boots that file the same way in a worker-like
// vm context where eval and new Function are refused (what a
// Content-Security-Policy without 'unsafe-eval' does), then drives the
// handshake the editor sends and loads each language worker.
//
//   1. codelab.js configures the same-origin base and worker file.
//   2. The worker initialises and loads json, typescript, css and html.
//   3. Every script it loads comes from /vendor/monaco/ through importScripts.
//
// Exits non-zero (failing the pytest wrapper) on any violation.

import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';

const here = dirname(fileURLToPath(import.meta.url));
const frontend = join(here, '..', '..', 'frontend');
const failures = [];

// ── 1. Code Lab configuration ───────────────────────────────────────────────

const codelab = readFileSync(join(frontend, 'js', 'views', 'codelab.js'), 'utf8');
const base = /const MONACO_BASE = '([^']+)'/.exec(codelab)?.[1];
if (base !== '/vendor/monaco/vs') failures.push(`codelab.js MONACO_BASE is ${base}`);
if (!/MonacoEnvironment\s*=\s*\{\s*getWorkerUrl:\s*\(\)\s*=>\s*`\$\{MONACO_BASE\}\/base\/worker\/workerMain\.js`/.test(codelab)) {
  failures.push('codelab.js does not set MonacoEnvironment.getWorkerUrl to the vendored workerMain.js');
}
if (!/paths:\s*\{\s*vs:\s*MONACO_BASE\s*\}/.test(codelab)) failures.push('codelab.js does not point the loader at MONACO_BASE');

// ── 2. Boot the worker ──────────────────────────────────────────────────────

const ORIGIN = 'http://agency.test';
const WORKER_URL = `${ORIGIN}/vendor/monaco/vs/base/worker/workerMain.js`;
const loaded = [];
const posted = [];

function read(url) {
  const u = new URL(url, WORKER_URL);
  if (u.origin !== ORIGIN || !u.pathname.startsWith('/vendor/monaco/')) throw new Error(`worker asked for ${u.href}`);
  loaded.push(u.pathname);
  return { code: readFileSync(join(frontend, u.pathname), 'utf8'), url: u.href };
}

const scope = {
  console: { ...console, error: (...a) => failures.push(`worker console.error: ${String(a[0]).slice(0, 200)}`) },
  setTimeout, clearTimeout, setInterval, clearInterval, queueMicrotask,
  URL, URLSearchParams, TextDecoder, TextEncoder, performance,
  origin: ORIGIN,
  location: new URL(WORKER_URL),
  navigator: { userAgent: 'node', language: 'en' },
  postMessage: (m) => posted.push(m),
  fetch: () => { failures.push('the worker used fetch, so it found eval allowed'); return Promise.reject(new Error('no fetch')); },
};
scope.self = scope;
scope.globalThis = scope;
const context = vm.createContext(scope, { codeGeneration: { strings: false, wasm: false } });
scope.importScripts = (...urls) => {
  for (const url of urls) {
    const s = read(url);
    vm.runInContext(s.code, context, { filename: s.url });
  }
};

const send = (data) => scope.onmessage({ data, ports: [] });
const reply = async (seq) => {
  for (let i = 0; i < 200 && !posted.some((m) => m.seq === seq); i++) await new Promise((r) => setTimeout(r, 25));
  return posted.find((m) => m.seq === seq);
};

try {
  const main = read(WORKER_URL);
  vm.runInContext(main.code, context, { filename: main.url });

  // The first message names the module that owns the message protocol.
  send('vs/base/common/worker/simpleWorker');
  // The page sends its loader config; the worker must ignore baseUrl and paths.vs.
  send({ vsWorker: 1, req: '1', channel: 'default', method: '$initialize', type: 0,
    args: [1, { baseUrl: `${ORIGIN}/`, paths: { vs: '/vendor/monaco/vs' } }, 'vs/editor/common/services/editorSimpleWorker'] });
  const init = await reply('1');
  if (!init || init.err) failures.push(`$initialize failed: ${JSON.stringify(init)}`);

  const LANGUAGES = [
    ['vs/language/json/jsonWorker', 'json', 'doValidation'],
    ['vs/language/typescript/tsWorker', 'javascript', 'getSyntacticDiagnostics'],
    ['vs/language/css/cssWorker', 'css', 'doValidation'],
    ['vs/language/html/htmlWorker', 'html', 'doComplete'],
  ];
  for (const [i, [moduleId, languageId, method]] of LANGUAGES.entries()) {
    const seq = String(i + 2);
    send({ vsWorker: 1, req: seq, channel: 'default', method: '$loadForeignModule', type: 0,
      args: [moduleId, { languageId, languageSettings: {}, compilerOptions: {}, extraLibs: {}, options: {} }, []] });
    const r = await reply(seq);
    if (!r || r.err || !Array.isArray(r.res) || !r.res.includes(method)) {
      failures.push(`${moduleId} did not load: ${JSON.stringify(r).slice(0, 300)}`);
    }
  }
} catch (e) {
  failures.push(`worker boot failed: ${e.message}`);
}

// ── 3. What it loaded ───────────────────────────────────────────────────────

for (const f of ['json/jsonWorker.js', 'typescript/tsWorker.js', 'css/cssWorker.js', 'html/htmlWorker.js']) {
  if (!loaded.includes(`/vendor/monaco/vs/language/${f}`)) failures.push(`the worker never loaded vs/language/${f}`);
}

if (failures.length) {
  console.error(failures.join('\n'));
  process.exit(1);
}
console.log('monaco worker check: ok');
process.exit(0);
