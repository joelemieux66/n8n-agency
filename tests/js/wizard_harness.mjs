// Loads frontend/js/wizard.js in node for the wizard_*_check.mjs harnesses.
//
// The module's imports are replaced by stubs and it runs against a small DOM
// stand-in: the static wizard elements from index.html, plus one stub per start
// tag of whatever the wizard last rendered, with attribute values decoded the
// way a browser decodes them. Enough to bind handlers, fire them and read back
// what a control would hold. Not a layout or event-bubbling model.

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const here = dirname(fileURLToPath(import.meta.url));
const js = join(here, '..', '..', 'frontend', 'js');
const strip = (src) => src.replace(/^import .*$/gm, '').replace(/export\s+(async\s+)?function/g, '$1function');

const ENT = { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'" };
const decode = (s) => s.replace(/&(#x[0-9a-f]+|#\d+|[a-z]+);/gi, (m, e) => {
  if (e[0] !== '#') return e.toLowerCase() in ENT ? ENT[e.toLowerCase()] : m;
  return String.fromCodePoint(e[1].toLowerCase() === 'x' ? parseInt(e.slice(2), 16) : parseInt(e.slice(1), 10));
});

// Start tags with their attributes, read the way the HTML tokeniser reads them.
export function tags(html) {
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

// Tag names with their attribute names, in order. Two renders with the same
// shape differ in values only: no value added an element or an attribute.
export const shape = (html) => tags(html).map((t) => `${t.name}[${Object.keys(t.attrs).sort().join(',')}]`).join(' ');

const classesOf = (t) => (t.attrs.class || '').split(/\s+/).filter(Boolean);

// Selector lists of the form tag.class#id[attr="value"], comma separated.
function matches(t, selector) {
  return selector.split(',').some((part) => {
    const m = /^([a-z]*)((?:[.#][\w-]+|\[[\w-]+="[^"]*"\])*)$/i.exec(part.trim());
    if (!m || (m[1] && m[1].toLowerCase() !== t.name)) return false;
    for (const [, kind, word, key, val] of m[2].matchAll(/([.#])([\w-]+)|\[([\w-]+)="([^"]*)"\]/g)) {
      if (kind === '.' && !classesOf(t).includes(word)) return false;
      if (kind === '#' && t.attrs.id !== word) return false;
      if (key && t.attrs[key] !== val) return false;
    }
    return true;
  });
}

const textEsc = (s) => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');

export function makeDom() {
  const doc = { activeElement: null };

  function element(tag = null) {
    const listeners = {};
    const classes = new Set(tag ? classesOf(tag) : []);
    let text = '';
    let html = '';
    let kids = null;
    const el = {
      tag,
      id: tag?.attrs.id || '',
      name: tag?.attrs.name || '',
      type: tag?.attrs.type || '',
      value: tag?.attrs.value ?? '',
      checked: !!tag && 'checked' in tag.attrs,
      open: !!tag && 'open' in tag.attrs,
      disabled: false,
      hidden: false,
      scrollTop: 0,
      onclick: null,
      dataset: Object.fromEntries(Object.entries(tag?.attrs || {})
        .filter(([k]) => k.startsWith('data-')).map(([k, v]) => [k.slice(5), v])),
      style: { setProperty() {} },
      classList: {
        add: (c) => classes.add(c),
        remove: (c) => classes.delete(c),
        contains: (c) => classes.has(c),
        toggle(c, on) {
          const want = on === undefined ? !classes.has(c) : !!on;
          if (want) classes.add(c); else classes.delete(c);
          return want;
        },
      },
      get innerHTML() { return html; },
      set innerHTML(v) { html = String(v); kids = null; },
      get textContent() { return text; },
      set textContent(v) { text = v == null ? '' : String(v); this.innerHTML = textEsc(text); },
      // One stub per start tag of the current innerHTML, kept until it changes.
      get nodes() {
        if (!kids) {
          kids = tags(html).map((t) => element(t));
          kids.forEach((k, i) => {
            const cls = classesOf(k.tag)[0];
            // Descendants: the tags up to the next one of the same first class.
            const end = () => {
              const next = kids.findIndex((o, j) => j > i && cls && classesOf(o.tag)[0] === cls);
              return next === -1 ? kids.length : next;
            };
            // Markup written into the stub later wins over the tags that follow it.
            k.querySelectorAll = (sel) => (k.innerHTML ? k.nodes : kids.slice(i + 1, end()))
              .filter((o) => matches(o.tag, sel));
            k.querySelector = (sel) => k.querySelectorAll(sel)[0] || null;
            k.closest = (sel) => kids.slice(0, i + 1).reverse().find((o) => matches(o.tag, sel)) || null;
          });
        }
        return kids;
      },
      querySelectorAll(sel) { return this.nodes.filter((k) => matches(k.tag, sel)); },
      querySelector(sel) { return this.querySelectorAll(sel)[0] || null; },
      closest: () => null,
      contains: () => false,
      getClientRects: () => [],
      focus() { doc.activeElement = el; },
      // Elements a script creates and attaches: kept in order, findable by id through the document.
      children: [],
      setAttribute(name, value) { (el.attributes ||= {})[name] = String(value); },
      appendChild(child) { el.children.push(child); child.parentElement = el; return child; },
      remove() {
        const siblings = el.parentElement?.children;
        if (siblings && siblings.includes(el)) siblings.splice(siblings.indexOf(el), 1);
        el.parentElement = null;
      },
      addEventListener(type, fn) { (listeners[type] ||= []).push(fn); },
      // Runs the listeners (and onclick for a click); resolves when async ones settle.
      async fire(type, event = {}) {
        const ev = { type, target: el, defaultPrevented: false, preventDefault() { this.defaultPrevented = true; }, ...event };
        const fns = [...(listeners[type] || [])];
        if (type === 'click' && el.onclick) fns.push(el.onclick);
        for (const fn of fns) await fn(ev);
        return ev;
      },
    };
    return el;
  }

  // The elements index.html ships inside #wizard-modal.
  const fixed = {};
  for (const id of ['wizard-modal', 'wizard-close-btn', 'wizard-steps', 'wizard-step-count', 'wizard-title',
    'wizard-subtitle', 'wizard-body', 'wizard-back', 'wizard-skip', 'wizard-next']) {
    fixed[id] = element();
    fixed[id].id = id;
  }
  fixed['wizard-modal'].classList.add('hidden');
  const body = fixed['wizard-body'];
  const dialog = element();
  dialog.contains = () => false;
  const page = element();

  const docListeners = {};
  Object.assign(doc, {
    body: page,
    activeElement: page,
    createElement: () => element(),
    getElementById: (id) => fixed[id] || body.nodes.find((k) => k.tag.attrs.id === id)
      || page.children.find((k) => k.id === id) || null,
    querySelector: (sel) => (sel === '#wizard-modal .wizard-content' ? dialog : body.querySelector(sel)),
    querySelectorAll: (sel) => body.querySelectorAll(sel),
    contains: () => true,
    addEventListener(type, fn) { (docListeners[type] ||= []).push(fn); },
    removeEventListener(type, fn) { docListeners[type] = (docListeners[type] || []).filter((f) => f !== fn); },
    async fire(type, event = {}) {
      const ev = { type, defaultPrevented: false, preventDefault() { this.defaultPrevented = true; }, ...event };
      for (const fn of [...(docListeners[type] || [])]) await fn(ev);
      return ev;
    },
  });
  return { document: doc, element, fixed, body, dialog };
}

// The real escapers and link check, run against the stub document.
export function loadHtmlLib(document) {
  const src = strip(readFileSync(join(js, 'lib', 'html.js'), 'utf8'));
  return new Function('document', `${src}\n;return { esc, attr, safeUrl };`)(document);
}

// Lets pending promise callbacks and zero-delay work run.
export const settle = () => new Promise((resolve) => setImmediate(resolve));

/**
 * @param {object}   opts
 * @param {function} opts.get      async (path) => body, or throw
 * @param {function} opts.post     async (path, body) => body, or throw
 * @param {function} [opts.confirm] async (opts) => boolean, stands in for modal.openModal
 * @param {boolean}  [opts.hasInstances] window.__hasInstances
 * @param {object}   [opts.admin]  what api.adminAccess() answers: { open, tokenConfigured, unlocked }.
 *                                 The test may change it and call wizard.refresh().
 */
export function loadWizard({ get, post, confirm = async () => true, hasInstances = false,
  admin = { open: false, tokenConfigured: false, unlocked: false } }) {
  const dom = makeDom();
  const { document } = dom;
  const { esc, attr, safeUrl } = loadHtmlLib(document);
  const calls = { get: [], post: [], fetch: [], toastError: [], toastSuccess: [], confirm: [], followUps: [],
    secretFields: [], unlockDialogs: 0 };
  const window = { __hasInstances: hasInstances };
  // The real sentences from the component, with the dialog replaced by a counter.
  const adminUnlock = {
    waysForward: loadAdminUnlock({ document, access: () => admin }).waysForward,
    openDialog: async () => { calls.unlockDialogs += 1; return false; },
  };

  const modal = {
    show: (id) => document.getElementById(id).classList.remove('hidden'),
    hide: (id) => document.getElementById(id).classList.add('hidden'),
    openModal: (o) => { calls.confirm.push(o); return confirm(o); },
  };
  const toast = { error: (m) => calls.toastError.push(m), success: (m) => calls.toastSuccess.push(m) };
  // Stand-in for the secret field: the test types into it with setValue().
  const secretField = (o) => {
    let value = o.initialValue || '';
    const field = {
      opts: o,
      destroyed: false,
      getValue: () => value,
      setValue: (v) => { value = v; },
      setContext() {},
      destroy() { field.destroyed = true; o.container.innerHTML = ''; },
    };
    o.container.innerHTML = '<input type="password" class="secret-field-input">';
    calls.secretFields.push(field);
    return field;
  };
  // Deploy progress stream. A test sets EventSource.respond to answer each one.
  class EventSource {
    constructor(url) {
      this.url = url;
      EventSource.opened.push(this);
      setImmediate(() => EventSource.respond && EventSource.respond(this));
    }
    send(item) { this.onmessage({ data: JSON.stringify(item) }); }
    close() { this.closed = true; }
  }
  EventSource.opened = [];
  EventSource.respond = null;

  const src = strip(readFileSync(join(js, 'wizard.js'), 'utf8'));
  const factory = new Function(
    'get', 'post', 'apiFetch', 'eventStream', 'adminAccess', 'adminUnlock',
    'esc', 'attr', 'safeUrl', 'modal', 'toast', 'secretField', 'invalidateRefsCache', 'connectN8nGuide',
    'errorHandlerPrompt', 'document', 'window', 'navigator', 'CSS', 'MouseEvent',
    'getComputedStyle', 'setTimeout',
    `${src}\n;return { open, close, advance, render, refresh, isOpen, state, populateModelSelect,
      keyFields: () => ({ n8nKeyField, aiKeyField }) };`,
  );
  const wizard = factory(
    (path) => { calls.get.push(path); return get(path); },
    (path, body) => { calls.post.push([path, body]); return post(path, body); },
    async (path, init) => {
      calls.fetch.push([path, init]);
      return { ok: true, status: 200, json: async () => ({ connected: true }) };
    },
    (path) => new EventSource(path),
    () => admin, adminUnlock,
    esc, attr, safeUrl, modal, toast, secretField, () => {}, { open: (...a) => calls.followUps.push(['guide', ...a]) },
    { open: (...a) => calls.followUps.push(['errorHandler', ...a]) },
    document, window, { userAgent: 'node' }, { escape: (s) => String(s) },
    class MouseEvent {}, () => ({ visibility: 'visible' }), (fn) => { fn(); return 0; },
  );
  return { wizard, dom, document, window, calls, EventSource, attr, admin };
}

/**
 * frontend/js/components/admin-unlock.js against stand-ins for api.js and the toast.
 * `access()` is what api.adminAccess() answers; `api` overrides unlockAdmin, lockAdmin, onAdminAccess.
 */
export function loadAdminUnlock({ document, access, api = {}, toast = {} }) {
  const { esc } = loadHtmlLib(document);
  const src = strip(readFileSync(join(js, 'components', 'admin-unlock.js'), 'utf8'));
  return new Function(
    'adminAccess', 'unlockAdmin', 'lockAdmin', 'onAdminAccess', 'esc', 'toast', 'document', 'setTimeout',
    `${src}\n;return { waysForward, openDialog, renderControl, init };`,
  )(
    access, api.unlockAdmin || (async () => {}), api.lockAdmin || (() => {}), api.onAdminAccess || (() => () => {}),
    esc, { success() {}, info() {}, error() {}, ...toast }, document, (fn) => { fn(); return 0; },
  );
}

// Collects named failures; report() prints them and sets the exit code.
export function checker() {
  const failures = [];
  return {
    check: (name, ok) => { if (!ok) failures.push(name); },
    report() {
      if (failures.length) {
        console.error([...new Set(failures)].join('\n'));
        process.exit(1);
      }
      console.log('ok');
    },
  };
}
