#!/usr/bin/env node
// Rebuilds frontend/vendor/ from the versions pinned in frontend/vendor/versions.json.
//
//   node scripts/vendor-browser-libs.mjs            rebuild the tree; fails when a tarball hash differs from the pin
//   node scripts/vendor-browser-libs.mjs --check    write nothing; fails when the tree differs from the pinned packages
//   node scripts/vendor-browser-libs.mjs --update   after editing a version: record the new hashes, then rebuild
//   --from <dir>   use an existing `npm install --ignore-scripts` directory instead of downloading
//
// Packages come from the npm registry with --ignore-scripts. No package script runs.

import { execFileSync } from 'node:child_process';
import {
  cpSync, existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, statSync, writeFileSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, relative, sep } from 'node:path';
import { fileURLToPath } from 'node:url';

const repo = join(dirname(fileURLToPath(import.meta.url)), '..');
const vendor = join(repo, 'frontend', 'vendor');
const args = process.argv.slice(2);
const check = args.includes('--check');
const update = args.includes('--update');
const from = args.includes('--from') ? args[args.indexOf('--from') + 1] : null;

// Copies of a vendored file that a bundled module ships in its own static tree.
const MODULE_COPIES = {
  'marked/marked.esm.js': ['modules/youtube-research/static/vendor/marked.esm.js'],
};
const MONACO = 'monaco-editor';
// Locale packs of the Monaco AMD build. The UI is English only.
const MONACO_SKIP = /^nls\.messages\.[a-z-]+\.js$/;

const versions = JSON.parse(readFileSync(join(vendor, 'versions.json'), 'utf8'));
const importmap = JSON.parse(readFileSync(join(vendor, 'importmap.json'), 'utf8')).imports;

function fail(msg) {
  console.error(`vendor-browser-libs: ${msg}`);
  process.exit(1);
}

// ── 1. Fetch the pinned packages ────────────────────────────────────────────

function install() {
  const dir = mkdtempSync(join(tmpdir(), 'agency-vendor-'));
  const dependencies = Object.fromEntries(Object.entries(versions).map(([name, v]) => [name, v.version]));
  writeFileSync(join(dir, 'package.json'), JSON.stringify({ name: 'agency-vendor', private: true, dependencies }));
  execFileSync('npm', ['install', '--ignore-scripts', '--no-audit', '--no-fund'],
    { cwd: dir, stdio: ['ignore', 'ignore', 'inherit'] });
  return dir;
}

const stage = from || install();
const lock = JSON.parse(readFileSync(join(stage, 'package-lock.json'), 'utf8')).packages;

// ── 2. The lockfile must be exactly the pinned set ──────────────────────────

const problems = [];
for (const [path, entry] of Object.entries(lock)) {
  if (!path) continue;
  const name = path.replace(/^node_modules\//, '');
  const pin = versions[name];
  if (!pin) { problems.push(`${name}@${entry.version} is installed but not pinned in versions.json`); continue; }
  if (entry.version !== pin.version) problems.push(`${name}: installed ${entry.version}, pinned ${pin.version}`);
  else if (entry.integrity !== pin.integrity) {
    if (update) pin.integrity = entry.integrity;
    else problems.push(`${name}@${pin.version}: tarball hash ${entry.integrity} differs from the pin`);
  }
  if (update && entry.license) pin.license = entry.license;
}
for (const name of Object.keys(versions)) {
  if (!lock[`node_modules/${name}`]) problems.push(`${name} is pinned but was not installed`);
}
for (const name of Object.keys(importmap)) {
  if (!versions[name]) problems.push(`${name} is in importmap.json but not in versions.json`);
}
if (problems.length) fail(`\n  ${problems.join('\n  ')}`);

// ── 3. Build the tree ───────────────────────────────────────────────────────

function pkgDir(name) {
  return join(stage, 'node_modules', name);
}

// The ESM entry file of a package.
function esmEntry(name) {
  const pkg = JSON.parse(readFileSync(join(pkgDir(name), 'package.json'), 'utf8'));
  let exp = pkg.exports;
  if (exp && typeof exp === 'object' && exp['.']) exp = exp['.'];
  let entry = exp && typeof exp === 'object' ? exp.import : null;
  if (entry && typeof entry === 'object') entry = entry.default;
  entry = entry || pkg.module || pkg.main;
  if (!entry) fail(`${name}: no entry file in package.json`);
  return join(pkgDir(name), entry);
}

function flat(name) {
  return name.replace(/^@/, '').replace('/', '-');
}

function walk(dir, base = dir) {
  return readdirSync(dir, { withFileTypes: true }).flatMap((e) => {
    const p = join(dir, e.name);
    return e.isDirectory() ? walk(p, base) : [relative(base, p).split(sep).join('/')];
  });
}

function readme() {
  const rows = Object.entries(versions).map(([name, v]) => `| ${name} | ${v.version} | ${v.license} |`);
  return [
    '# Vendored browser libraries',
    '',
    'The browser loads these files from `/vendor/`. Nothing is fetched from a CDN.',
    '',
    '- `versions.json` pins each package: version and the tarball hash from the npm lockfile.',
    '- `importmap.json` maps the bare module names to files here. `frontend/index.html` carries the same map inline.',
    '- `licenses/` holds each package\'s licence file.',
    '- `cm/` and `marked/` are the packages\' own ESM builds, unchanged. `monaco/vs` is the `min/vs` folder of',
    '  `monaco-editor` without the `nls.messages.*` locale packs.',
    '',
    'Do not edit these files by hand. To upgrade a package, change its version in `versions.json` and run',
    '`node scripts/vendor-browser-libs.mjs --update`. `--check` compares this tree with the pinned packages.',
    '',
    '| Package | Version | Licence |',
    '|---|---|---|',
    ...rows,
    '',
  ].join('\n');
}

// Target path (relative to frontend/vendor) -> source file or content.
const files = new Map();
for (const [name, target] of Object.entries(importmap)) {
  files.set(target.replace(/^\/vendor\//, ''), { src: esmEntry(name) });
}
const monacoRoot = join(pkgDir(MONACO), 'min', 'vs');
for (const rel of walk(monacoRoot)) {
  if (!rel.includes('/') && MONACO_SKIP.test(rel)) continue;
  files.set(`monaco/vs/${rel}`, { src: join(monacoRoot, rel) });
}
for (const name of Object.keys(versions)) {
  const licence = readdirSync(pkgDir(name)).find((f) => /^licen[cs]e/i.test(f));
  if (!licence) fail(`${name}: no licence file in the package`);
  files.set(`licenses/${flat(name)}.txt`, { src: join(pkgDir(name), licence) });
}
files.set(`licenses/${MONACO}-ThirdPartyNotices.txt`, { src: join(pkgDir(MONACO), 'ThirdPartyNotices.txt') });
files.set('README.md', { text: readme() });
files.set('versions.json', { text: `${JSON.stringify(versions, null, 2)}\n` });
files.set('importmap.json', { text: readFileSync(join(vendor, 'importmap.json'), 'utf8') });

const bytes = (f) => (f.src ? readFileSync(f.src) : Buffer.from(f.text));

// ── 4. Compare or write ─────────────────────────────────────────────────────

const diffs = [];
function compare(path, want) {
  if (!existsSync(path) || !statSync(path).isFile()) diffs.push(`missing: ${relative(repo, path)}`);
  else if (!readFileSync(path).equals(want)) diffs.push(`differs: ${relative(repo, path)}`);
}

if (check) {
  for (const [rel, f] of files) compare(join(vendor, rel), bytes(f));
  for (const rel of walk(vendor)) if (!files.has(rel)) diffs.push(`not from a pinned package: frontend/vendor/${rel}`);
  for (const [rel, copies] of Object.entries(MODULE_COPIES)) {
    for (const copy of copies) compare(join(repo, copy), bytes(files.get(rel)));
  }
} else {
  for (const sub of ['cm', 'marked', 'monaco', 'licenses']) rmSync(join(vendor, sub), { recursive: true, force: true });
  for (const [rel, f] of files) {
    const target = join(vendor, rel);
    mkdirSync(dirname(target), { recursive: true });
    if (f.src) cpSync(f.src, target); else writeFileSync(target, f.text);
  }
  for (const [rel, copies] of Object.entries(MODULE_COPIES)) {
    for (const copy of copies) {
      mkdirSync(dirname(join(repo, copy)), { recursive: true });
      cpSync(join(vendor, rel), join(repo, copy));
    }
  }
}

if (!from) rmSync(stage, { recursive: true, force: true });
if (diffs.length) fail(`the tree differs from the pinned packages\n  ${diffs.join('\n  ')}`);
console.log(`vendor-browser-libs: ${files.size} files ${check ? 'match' : 'written from'} ${Object.keys(versions).length} pinned packages`);
