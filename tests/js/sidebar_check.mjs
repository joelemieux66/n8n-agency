// Checks for the sidebar in frontend/js/app.js and frontend/js/community-modules.js,
// and for the attribute sinks fixed with it.
//
// Functions are cut out of the source by name and run against a minimal DOM:
//
//   1. The instance switcher names no instance as current when the workspace
//      excludes the active one.
//   2. The account button name carries the account and the connection state.
//   3. The dashboards tree opens by default only when a saved dashboard exists.
//   4. The Settings "show in sidebar" toggle hides a community module's nav entry.
//   5. A theme id and an instance colour cannot leave their attribute.
//   6. Every sidebar entry opens a registered view, no entry is a Settings tab
//      shortcut, and the Settings tabs those shortcuts opened are still there.
//
// Exits non-zero (failing the pytest wrapper) on any violation.

import { existsSync, readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const here = dirname(fileURLToPath(import.meta.url));
const read = (...p) => readFileSync(join(here, '..', '..', 'frontend', 'js', ...p), 'utf8');
const SRC = {
  app: read('app.js'),
  community: read('community-modules.js'),
  html: read('lib', 'html.js'),
  settings: read('views', 'settings.js'),
  dashboard: read('views', 'dashboard.js'),
  importView: read('views', 'import.js'),
};

// Source of one top-level function, without its export keyword.
function fn(src, name) {
  const m = new RegExp(`^(?:export\\s+)?((?:async\\s+)?function ${name}\\()`, 'm').exec(src);
  if (!m) throw new Error(`function ${name} not found`);
  const start = m.index + m[0].length - m[1].length;
  const lineEnd = src.indexOf('\n', start);
  const line = src.slice(start, lineEnd);
  const opens = line.split('{').length;
  if (opens > 1 && opens === line.split('}').length) return line;
  return src.slice(start, src.indexOf('\n}\n', start) + 2);
}
const fns = (src, ...names) => names.map((n) => fn(src, n)).join('\n');
// The shared escape helpers every view imports.
const HTML = fns(SRC.html, 'esc', 'attr', 'jsStr');
// The long-list helpers (filter bar, search text, bounded fan-out), as the views import them.
const LISTFILTER = read('lib', 'listfilter.js').replace(/^import .*$/gm, '').replace(/export\s+/g, '');

const failures = [];
const check = (name, ok) => { if (!ok) failures.push(name); };

const HOSTILE = [
  'x" onmouseover="window.pwned=1',
  "');window.pwned=1;//",
  '&quot; onmouseover=&quot;window.pwned=1',
  '</button><img src=x onerror=window.pwned=1>',
  'Plain & Sons <b>',
];

// Text-node escaping as a browser does it for textContent -> innerHTML.
const textEsc = (s) => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
function element() {
  let text = '';
  return {
    innerHTML: '', hidden: false, title: '', className: '', attrs: {}, style: {}, dataset: {}, children: [],
    set textContent(v) { text = v == null ? '' : String(v); this.innerHTML = textEsc(text); },
    get textContent() { return text; },
    setAttribute(k, v) { this.attrs[k] = String(v); },
    removeAttribute(k) { delete this.attrs[k]; },
    appendChild(c) { this.children.push(c); },
    addEventListener() {},
    querySelector() { return null; },
    querySelectorAll() { return []; },
  };
}
// Stands in for any node or call the code under test touches but the checks do not read.
const any = new Proxy(function () {}, {
  get: (t, k) => (k === 'then' ? undefined : any),
  set: () => true,
  apply: () => any,
});
function storage(init = {}) {
  const store = new Map(Object.entries(init));
  return { getItem: (k) => (store.has(k) ? store.get(k) : null), setItem: (k, v) => store.set(k, String(v)) };
}

const ENT = { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'" };
const decode = (s) => s.replace(/&(#x[0-9a-f]+|#\d+|[a-z]+);/gi, (m, e) => {
  if (e[0] !== '#') return e.toLowerCase() in ENT ? ENT[e.toLowerCase()] : m;
  return String.fromCodePoint(e[1].toLowerCase() === 'x' ? parseInt(e.slice(2), 16) : parseInt(e.slice(1), 10));
});

// Tags with their attributes, read the way the HTML tokeniser reads a start tag.
function tags(html) {
  const out = [];
  let i = 0;
  while ((i = html.indexOf('<', i)) !== -1) {
    const m = /^<([a-zA-Z][^\s/>]*)/.exec(html.slice(i));
    if (!m) { i += 1; continue; }
    const tag = { name: m[1].toLowerCase(), attrs: {} };
    i += m[0].length;
    for (;;) {
      while (/[\s/]/.test(html[i] || '')) i += 1;
      if (i >= html.length || html[i] === '>') { i += 1; break; }
      let name = '';
      while (i < html.length && !/[\s/>=]/.test(html[i])) name += html[i++];
      while (/\s/.test(html[i] || '')) i += 1;
      let value = '';
      if (html[i] === '=') {
        i += 1;
        while (/\s/.test(html[i] || '')) i += 1;
        const q = html[i];
        if (q === '"' || q === "'") {
          const end = html.indexOf(q, i + 1);
          value = html.slice(i + 1, end === -1 ? html.length : end);
          i = end === -1 ? html.length : end + 1;
        } else {
          while (i < html.length && !/[\s>]/.test(html[i])) value += html[i++];
        }
      }
      tag.attrs[name.toLowerCase()] = decode(value);
    }
    out.push(tag);
  }
  return out;
}
const attrNames = (t) => Object.keys(t.attrs).sort().join(',');

// ── 1. Instance switcher ────────────────────────────────────────────────────

{
  const el = element();
  const window = { __n8nUrl: 'https://kept.example' };
  let listed = [];
  const loadInstances = new Function(
    'get', 'setScopeIds', 'document', 'window',
    `${HTML}\n${fns(SRC.app, 'instanceOpenUrl', 'loadInstances')}\nreturn loadInstances;`,
  )(async () => ({ instances: listed }), () => {},
    { createElement: () => element(), getElementById: (id) => (id === 'instance-selector' ? el : null) }, window);

  const dev = { id: 'dev', name: 'dev', url: 'https://dev.example', color: '#0f0', active: false };
  const prod = { id: 'prod', name: 'prod', url: 'https://prod.example', color: HOSTILE[0], active: true };
  const nameOf = (html) => (/<span class="sb-switch-name">([^<]*)<\/span>/.exec(html) || [])[1];

  listed = [dev, { ...prod, id: 'stage', name: 'stage', active: false }];
  await loadInstances();
  let found = tags(el.innerHTML);
  let summary = found.find((t) => t.name === 'summary');
  check('none active: header names no instance', nameOf(el.innerHTML) === 'None in this workspace');
  check('none active: label names no instance',
    summary && summary.attrs['aria-label'] === 'No instance in this workspace selected. Switch instance');
  check('none active: no row is current', !found.some((t) => 'aria-current' in t.attrs));
  check('none active: no row has the active class',
    !found.some((t) => /\bactive\b/.test(t.attrs.class || '')) && !el.innerHTML.includes('sb-check'));
  check('none active: both instances are listed', found.filter((t) => t.name === 'button' && t.attrs.onclick).length === 3);
  check('none active: n8n URL is left alone', window.__n8nUrl === 'https://kept.example');

  listed = [dev, prod];
  await loadInstances();
  found = tags(el.innerHTML);
  summary = found.find((t) => t.name === 'summary');
  const current = found.filter((t) => 'aria-current' in t.attrs);
  check('active: header names it', nameOf(el.innerHTML) === 'prod');
  check('active: label names it', summary && summary.attrs['aria-label'] === 'Instance: prod. Switch instance');
  check('active: one row is current', current.length === 1 && current[0].attrs.onclick === "window.__switchInstance('prod')");
  check('active: n8n URL follows it', window.__n8nUrl === 'https://prod.example');
  const dots = found.filter((t) => t.name === 'span' && t.attrs.class === 'instance-dot');
  check('switcher colour stays inside style',
    dots.length === 3 && dots.every((t) => attrNames(t) === 'class,style') && dots[0].attrs.style === `background:${HOSTILE[0]}`);
}

// ── 2. Account button name ──────────────────────────────────────────────────

{
  const summary = element();
  const statusDot = element();
  const connLabel = element();
  const document = {
    querySelector: (sel) => (sel === '#sb-account > summary' ? summary : any),
    getElementById: () => any,
    createElement: (tag) => (tag === 'span' ? element() : any),
  };
  const { setConnState, renderAuthUser } = new Function(
    'document', 'statusDot', 'connLabel', 'post', 'toast', 'location',
    `let accountName = '';\nlet connState = 'Disconnected';\n${HTML}\n${fns(SRC.app, 'syncAccountLabel', 'setConnState', 'renderAuthUser')}\nreturn { setConnState, renderAuthUser };`,
  )(document, statusDot, connLabel, async () => ({}), any, {});

  setConnState(false);
  check('edge mode: name carries the connection state', summary.attrs['aria-label'] === 'Account and preferences. Reconnecting…');
  renderAuthUser({ mode: 'local', user: { display_name: 'Ada', email: 'ada@example.com' }, orgs: [] });
  check('signed in: name keeps the connection state', summary.attrs['aria-label'] === 'Ada: account and preferences. Reconnecting…');
  setConnState(true);
  check('connected: name keeps the account', summary.attrs['aria-label'] === 'Ada: account and preferences. Connected');
  check('connected: dot and label follow',
    statusDot.className === 'status-dot online' && statusDot.title === 'Connected' && connLabel.textContent === 'Connected');
  setConnState(false);
  check('dropped: dot and label follow',
    statusDot.className === 'status-dot offline' && statusDot.title === 'Reconnecting…' && connLabel.textContent === 'Reconnecting…');
}

// ── 3. Dashboards tree default ──────────────────────────────────────────────

{
  const dashTreeOpen = new Function(`${fns(SRC.app, 'hasSavedDashboards', 'dashTreeOpen')}\nreturn dashTreeOpen;`)();
  const main = { id: 'main', name: 'Main' };
  const saved = { id: 'dash-1', name: 'Ops' };
  check('no choice, only Main: closed', dashTreeOpen(null, [main]) === false);
  check('no choice, saved dashboard: open', dashTreeOpen(null, [main, saved]) === true);
  check('stored closed wins', dashTreeOpen('false', [main, saved]) === false);
  check('stored open wins', dashTreeOpen('true', [main]) === true);
}

// ── 4. Community module visibility ──────────────────────────────────────────

{
  const made = [];
  const bottom = element();
  const inserted = [];
  const nav = {
    querySelector: (sel) => (sel === '.nav-group-bottom' ? bottom : null),
    insertBefore: (node, ref) => inserted.push([node, ref]),
    appendChild: (node) => inserted.push([node, null]),
  };
  const document = {
    querySelector: (sel) => (sel === '.sidebar-nav' ? nav : null),
    createElement: () => {
      const el = element();
      const label = element();
      el.querySelector = (sel) => (sel === '.nav-label' ? label : null);
      el.label = label;
      made.push(el);
      return el;
    },
    querySelectorAll: (sel) => {
      const buttons = made.filter((el) => el.className.split(' ').includes('nav-btn'));
      if (sel === '.nav-btn') return buttons;
      if (sel === '.nav-btn[data-module-nav]') return buttons.filter((el) => 'moduleNav' in el.dataset);
      throw new Error(`unexpected selector ${sel}`);
    },
  };
  const localStorage = storage();
  const renderCommunityNav = new Function('document', 'window', `${fn(SRC.community, 'renderCommunityNav')}\nreturn renderCommunityNav;`)(document, {});
  const { applyModuleVisibility, setModuleNavVisible } = new Function(
    'document', 'localStorage',
    `${fns(SRC.app, 'applyModuleVisibility', 'setModuleNavVisible')}\nreturn { applyModuleVisibility, setModuleNavVisible };`,
  )(document, localStorage);

  renderCommunityNav([{ module_id: 'alpha', label: 'Alpha' }, { module_id: 'beta', label: HOSTILE[3] }]);
  const [group, alpha, beta] = made;
  check('one button per module', made.length === 3 && group.children.length === 2);
  check('button carries the view and the module id',
    alpha.dataset.view === 'community:alpha' && alpha.dataset.moduleNav === 'alpha' && beta.dataset.moduleNav === 'beta');
  check('label is set as text', beta.label.textContent === HOSTILE[3] && !beta.innerHTML.includes('onerror'));
  check('group sits before the bottom group', inserted.length === 1 && inserted[0][0] === group && inserted[0][1] === bottom);

  setModuleNavVisible('alpha', false);
  check('toggle off hides the module', alpha.style.display === 'none' && beta.style.display === '');
  check('choice is stored', localStorage.getItem('nav-modules-hidden') === '["alpha"]');
  alpha.style.display = '';
  applyModuleVisibility();
  check('stored choice applies again after a reload', alpha.style.display === 'none');
  setModuleNavVisible('alpha', true);
  check('toggle on shows the module', alpha.style.display === '' && localStorage.getItem('nav-modules-hidden') === '[]');
}

// ── 5. Attribute sinks ──────────────────────────────────────────────────────

// Theme picker: the option value is the theme id, built from a user-supplied name.
{
  const select = element();
  const themes = HOSTILE.map((s, i) => ({ id: s, name: `Theme ${i}` }));
  const loadThemeDropdown = new Function(
    'get', 'getCurrentTheme', 'setActiveTheme', 'document',
    `${HTML}\n${fns(SRC.app, 'loadThemeDropdown')}\nreturn loadThemeDropdown;`,
  )(async () => ({ themes }), () => HOSTILE[1], async () => {},
    { createElement: () => element(), getElementById: (id) => (id === 'theme-select' ? select : null) });
  await loadThemeDropdown();
  const options = tags(select.innerHTML);
  check('one option per theme, nothing else', options.length === themes.length && options.every((t) => t.name === 'option'));
  options.forEach((t, i) => {
    check(`theme id stays inside value (${i})`, t.attrs.value === themes[i].id);
    check(`theme option has no extra attribute (${i})`, attrNames(t) === (i === 1 ? 'selected,value' : 'value'));
  });
}

const dotOf = (html) => tags(html).find((t) => t.name === 'span' && /\binstance-dot\b/.test(t.attrs.class || ''));

// Settings > Instances: the dot in the first cell of a row.
for (const color of HOSTILE) {
  const list = element();
  const loadInstances = new Function(
    'get', 'fetchWorkspaces', 'document', 'window', '_matchContainer', '_capabilityChip', '_topologyLine', '_fillTopologies', '_fillHealth',
    `${HTML}\n${LISTFILTER}\n${fns(SRC.settings, 'loadInstances')}\nreturn loadInstances;`,
  )(async (path) => (path === '/api/n8n/instances' ? { instances: [{ id: 'i1', name: 'one', url: 'https://one.example', color }] } : {}),
    async () => [], { createElement: () => element(), getElementById: (id) => (id === 'inst-list' ? list : null) },
    {}, () => null, () => '', () => '', () => {}, () => {});
  await loadInstances();
  const dot = dotOf(list.innerHTML);
  check(`settings: colour stays inside style (${color})`,
    dot && dot.attrs.style === `background:${color};cursor:pointer` && attrNames(dot) === 'class,onclick,style,title');
}

// Import: the dot on each target button.
for (const color of HOSTILE) {
  const container = element();
  const src = SRC.importView.replace(/^import .*$/gm, '').replace(/export\s+(async\s+)?function/g, '$1function');
  const render = new Function('get', 'post', 'toast', 'document', 'window', `${HTML}\n${src}\nreturn render;`)(
    async () => ({ instances: [{ id: 'i1', name: 'one', color, active: true }] }), async () => ({}), any,
    { createElement: () => element(), getElementById: () => any, querySelector: () => any, querySelectorAll: () => [] }, {});
  try { await render(container); } catch { /* wiring past the markup is not under test */ }
  const dot = dotOf(container.innerHTML);
  check(`import: colour stays inside style (${color})`,
    dot && dot.attrs.style === `background:${color}` && attrNames(dot) === 'class,style');
}

// Dashboard welcome card: the dot on each sign-in button.
for (const color of HOSTILE) {
  const buttons = [];
  const document = {
    createElement: (tag) => { const el = element(); if (tag === 'button') buttons.push(el); return el; },
    createTextNode: () => ({}),
    getElementById: (id) => (id === 'welcome-n8n-slot' || id === 'welcome-buttons' ? element() : any),
  };
  const renderWelcomeSignIn = new Function(
    'document', 'localStorage', 'window', 'WELCOME_KEY', 'WELCOME_EMPTY_KEY',
    `${HTML}\n${fns(SRC.dashboard, 'renderWelcomeSignIn')}\nreturn renderWelcomeSignIn;`,
  )(document, storage(), {}, 'k1', 'k2');
  renderWelcomeSignIn([{ id: 'i1', name: 'one', color, has_login: true }]);
  const dot = buttons.length === 1 && dotOf(buttons[0].innerHTML);
  check(`dashboard: colour stays inside style (${color})`,
    dot && dot.attrs.style === `background:${color}` && attrNames(dot) === 'class,style' && tags(buttons[0].innerHTML).length === 1);
}

// ── 6. Sidebar entries and the views behind them ────────────────────────────

{
  const index = readFileSync(join(here, '..', '..', 'frontend', 'index.html'), 'utf8');
  const navViews = tags(index).filter((t) => /\bnav-btn\b/.test(t.attrs.class || '') && 'data-view' in t.attrs)
    .map((t) => t.attrs['data-view']);
  const table = /const views = Object\.assign\(Object\.create\(null\), \{([^]*?)\n\}\);/.exec(SRC.app);
  if (!table) throw new Error('views table not found in app.js');
  const viewIds = [...table[1].matchAll(/^  '?([a-z-]+)'?:/gm)].map((m) => m[1]);

  check('sidebar has entries', navViews.length > 10 && new Set(navViews).size === navViews.length);
  for (const v of navViews) check(`sidebar entry ${v} opens a registered view`, viewIds.includes(v));
  for (const v of ['instances', 'ai-settings', 'mcp-servers']) check(`no sidebar shortcut ${v}`, !navViews.includes(v));
  for (const v of ['knowledge-connectors', 'knowledge-instructions', 'second-brain', 'observability', 'langgraph']) {
    check(`${v} is not a view`, !viewIds.includes(v));
  }
  check('Settings keeps its sidebar entry', navViews.includes('settings'));
  for (const tab of ['instances', 'assistant', 'mcp']) {
    check(`Settings tab ${tab} is still there`, SRC.settings.includes(`data-tab="${tab}" onclick="window.__settingsTab('${tab}')"`));
  }
  // A view file app.js imports must exist, or the whole app fails to load.
  for (const m of SRC.app.matchAll(/^import .* from '(\.\/[^']+)';$/gm)) {
    check(`app.js import ${m[1]} exists`, existsSync(join(here, '..', '..', 'frontend', 'js', m[1])));
  }
}

if (failures.length) {
  console.error([...new Set(failures)].join('\n'));
  process.exit(1);
}
console.log('ok');
