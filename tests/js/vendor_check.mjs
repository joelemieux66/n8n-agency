// Vendored browser libraries (frontend/vendor) and the import map that resolves them.
//
//   1. The inline import map in frontend/index.html equals vendor/importmap.json
//      and comes before the first module script.
//   2. Every mapped file exists, every mapped package is pinned in versions.json,
//      and vendor/README.md lists every pin.
//   3. Every module name a vendored file or a file under frontend/js imports is
//      a key of the map (or a relative path that exists).
//   4. The module graph links and runs: marked renders, a CodeMirror state with
//      the Notes editor's extensions builds. Skipped on a node without
//      module.registerHooks.
//   5. A bundled module's own copy of a vendored file equals the vendored file.
//
// Exits non-zero (failing the pytest wrapper) on any violation.

import { existsSync, readdirSync, readFileSync } from 'node:fs';
import * as nodeModule from 'node:module';
import { dirname, join, relative } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const repo = join(here, '..', '..');
const frontend = join(repo, 'frontend');
const vendor = join(frontend, 'vendor');
const failures = [];

const importmap = JSON.parse(readFileSync(join(vendor, 'importmap.json'), 'utf8'));
const versions = JSON.parse(readFileSync(join(vendor, 'versions.json'), 'utf8'));
const mapped = importmap.imports;

function files(dir, ext) {
  return readdirSync(dir, { withFileTypes: true }).flatMap((e) => {
    const p = join(dir, e.name);
    return e.isDirectory() ? files(p, ext) : e.name.endsWith(ext) ? [p] : [];
  });
}

// ── 1. Inline map ───────────────────────────────────────────────────────────

const html = readFileSync(join(frontend, 'index.html'), 'utf8');
const inline = /<script type="importmap">([\s\S]*?)<\/script>/.exec(html);
if (!inline) {
  failures.push('index.html has no <script type="importmap">');
} else {
  let parsed = null;
  try { parsed = JSON.parse(inline[1]); } catch (e) { failures.push(`index.html import map is not JSON: ${e.message}`); }
  if (parsed && JSON.stringify(parsed) !== JSON.stringify(importmap)) {
    failures.push('index.html import map differs from frontend/vendor/importmap.json');
  }
  const firstModule = html.indexOf('<script type="module"');
  if (firstModule !== -1 && firstModule < inline.index) failures.push('index.html: the import map must come before the first module script');
}

// ── 2. Files and pins ───────────────────────────────────────────────────────

const readme = readFileSync(join(vendor, 'README.md'), 'utf8');
for (const [name, target] of Object.entries(mapped)) {
  if (!target.startsWith('/vendor/')) failures.push(`${name} maps to ${target}, outside /vendor/`);
  else if (!existsSync(join(frontend, target))) failures.push(`${name} maps to ${target}, which does not exist`);
  if (!versions[name]) failures.push(`${name} is mapped but not pinned in versions.json`);
}
for (const [name, pin] of Object.entries(versions)) {
  if (!/^\d+\.\d+\.\d+$/.test(pin.version)) failures.push(`${name}: version ${pin.version} is not an exact version`);
  if (!/^sha512-/.test(pin.integrity || '')) failures.push(`${name}: no sha512 hash`);
  if (name !== 'monaco-editor' && !mapped[name]) failures.push(`${name} is pinned but not in the import map`);
  if (!readme.includes(`| ${name} | ${pin.version} | ${pin.license} |`)) failures.push(`vendor/README.md does not list ${name} ${pin.version}`);
}
for (const f of ['loader.js', 'editor/editor.main.js', 'editor/editor.main.css', 'base/worker/workerMain.js']) {
  if (!existsSync(join(vendor, 'monaco', 'vs', f))) failures.push(`vendor/monaco/vs/${f} is missing`);
}

// ── 3. Imported names ───────────────────────────────────────────────────────

// Static import/export statements at the start of a line, and import('literal').
const STATIC = /^[ \t]*(?:import|export)\b[^'"`;]*?\bfrom\s*(['"])([^'"\n]+)\1|^[ \t]*import\s*(['"])([^'"\n]+)\3/gm;
const DYNAMIC = /\bimport\s*\(\s*(['"])([^'"\n]+)\1\s*\)/g;

function specifiers(text, dynamic) {
  const out = [];
  for (const m of text.matchAll(STATIC)) out.push(m[2] || m[4]);
  if (dynamic) for (const m of text.matchAll(DYNAMIC)) out.push(m[2]);
  return out;
}

function checkImports(file, dynamic) {
  for (const spec of specifiers(readFileSync(file, 'utf8'), dynamic)) {
    const rel = relative(repo, file);
    if (spec.startsWith('.')) {
      if (!existsSync(join(dirname(file), spec.split('?')[0]))) failures.push(`${rel} imports ${spec}, which does not exist`);
    } else if (spec.startsWith('/')) {
      if (!existsSync(join(frontend, spec.split('?')[0]))) failures.push(`${rel} imports ${spec}, which does not exist`);
    } else if (!mapped[spec]) {
      failures.push(`${rel} imports "${spec}", which is not in the import map`);
    }
  }
}

// Vendored files are scanned for static imports only: their text holds code samples.
for (const file of [...files(join(vendor, 'cm'), '.js'), ...files(join(vendor, 'marked'), '.js')]) checkImports(file, false);
for (const file of files(join(frontend, 'js'), '.js')) checkImports(file, true);

// ── 4. The graph links and runs ─────────────────────────────────────────────

if (typeof nodeModule.registerHooks === 'function' && !failures.length) {
  nodeModule.registerHooks({
    resolve(specifier, context, nextResolve) {
      if (mapped[specifier]) return { url: pathToFileURL(join(frontend, mapped[specifier])).href, shortCircuit: true };
      return nextResolve(specifier, context);
    },
    // The vendored files are ESM under a tree with no package.json.
    load(url, context, nextLoad) {
      if (url.startsWith(pathToFileURL(vendor).href)) return nextLoad(url, { ...context, format: 'module' });
      return nextLoad(url, context);
    },
  });
  try {
    const { marked } = await import('marked');
    const out = marked.parse('# Title\n\n- item', { breaks: true });
    if (!out.includes('<h1>Title</h1>') || !out.includes('<li>item</li>')) failures.push(`marked rendered ${JSON.stringify(out)}`);

    // The same five imports as ensureCodeMirror() in views/notes.js.
    const [meta, state, view, commands, md] = await Promise.all([
      import('codemirror'), import('@codemirror/state'), import('@codemirror/view'),
      import('@codemirror/commands'), import('@codemirror/lang-markdown'),
    ]);
    const editorState = state.EditorState.create({
      doc: '# note\n\nbody',
      extensions: [
        meta.basicSetup, md.markdown(), view.EditorView.lineWrapping,
        view.keymap.of([...commands.defaultKeymap, ...commands.historyKeymap, commands.indentWithTab]),
      ],
    });
    if (editorState.doc.lines !== 3) failures.push('CodeMirror state did not build');
    if (typeof view.EditorView !== 'function' || meta.EditorView !== view.EditorView) {
      failures.push('codemirror and @codemirror/view resolve to different copies of EditorView');
    }
  } catch (e) {
    failures.push(`the vendored module graph does not load: ${e.message}`);
  }
} else if (typeof nodeModule.registerHooks !== 'function') {
  console.log('vendor check: module.registerHooks is unavailable, link check skipped');
}

// ── 5. Module copies ────────────────────────────────────────────────────────

const COPIES = [['marked/marked.esm.js', 'modules/youtube-research/static/vendor/marked.esm.js']];
for (const [src, copy] of COPIES) {
  if (!existsSync(join(repo, copy))) failures.push(`${copy} is missing`);
  else if (!readFileSync(join(vendor, src)).equals(readFileSync(join(repo, copy)))) failures.push(`${copy} differs from frontend/vendor/${src}`);
}

if (failures.length) {
  console.error(failures.join('\n'));
  process.exit(1);
}
console.log('vendor check: ok');
