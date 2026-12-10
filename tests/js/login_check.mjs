// Behaviour checks for frontend/js/login.js against a stub page.
//
// The file is loaded the way the browser loads it, as strict-mode module code,
// so an assignment to an identifier nobody declared throws. Every link on the
// page is clicked, and the Back link is followed from each mode that shows it.
//
// Exits non-zero (failing the pytest wrapper) on any violation.

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const here = dirname(fileURLToPath(import.meta.url));
const source = readFileSync(join(here, '..', '..', 'frontend', 'js', 'login.js'), 'utf8');

const failures = [];
const check = (name, ok) => { if (!ok) failures.push(name); };
const settle = () => new Promise((resolve) => setImmediate(resolve));

function element(id) {
  const listeners = {};
  const classes = new Set();
  return {
    id, value: '', textContent: '', innerHTML: '', className: '', readOnly: false, disabled: false,
    autocomplete: '', style: {}, focused: 0,
    classList: {
      toggle(c, on) { if (on) classes.add(c); else classes.delete(c); },
      contains: (c) => classes.has(c),
    },
    get hidden() { return classes.has('hidden'); },
    focus() { this.focused += 1; },
    appendChild() {},
    addEventListener(type, fn) { (listeners[type] ||= []).push(fn); },
    async fire(type) {
      const ev = { type, preventDefault() {} };
      for (const fn of listeners[type] || []) await fn(ev);
    },
  };
}

// Loads a fresh page. `answers` maps an API path to its JSON body.
async function load(answers, search = '') {
  const elements = {};
  const document = {
    documentElement: { dataset: {}, style: { setProperty() {} } },
    getElementById: (id) => (elements[id] ||= element(id)),
    createElement: () => element(''),
  };
  const calls = [];
  const location = { search, hash: '', pathname: '/login', href: '/login', replaced: null, replace(u) { this.replaced = u; } };
  const fetch = async (path, init = {}) => {
    calls.push([path, init.body ? JSON.parse(init.body) : null]);
    const body = answers[path];
    return { ok: body !== undefined, status: body === undefined ? 404 : 200, json: async () => body ?? {} };
  };
  const storage = { getItem: () => null, setItem() {}, removeItem() {} };
  const run = new Function('document', 'location', 'history', 'fetch', 'localStorage', 'sessionStorage',
    `'use strict';\n${source}`);
  run(document, location, { replaceState() {} }, fetch, storage, storage);
  await settle();
  const $ = document.getElementById;
  return { $, calls, location, submit: () => $('login-form').fire('submit') };
}

const STATE = { mode: 'local', authenticated: false, needs_setup: false, signup: true, social: [] };
const API = {
  '/api/auth/state': STATE,
  '/api/auth/lookup': { method: 'password' },
  '/api/auth/login': { mfa_required: true, challenge: 'challenge-1' },
  '/api/auth/mfa/verify': { next: '/' },
};

// Clicks Back and reports what the page shows afterwards.
async function back(page, from) {
  let thrown = null;
  try { await page.$('link-back').fire('click'); } catch (e) { thrown = e; }
  check(`back from ${from}: no error (${thrown && thrown.message})`, thrown === null);
  check(`back from ${from}: the first step is shown`, page.$('submit').textContent === 'Continue');
  check(`back from ${from}: the Back link is hidden`, page.$('link-back').hidden);
  check(`back from ${from}: the password field is hidden`, page.$('f-password').hidden);
  check(`back from ${from}: the code field is hidden`, page.$('f-code').hidden);
  check(`back from ${from}: password cleared`, page.$('password').value === '');
  check(`back from ${from}: code cleared`, page.$('code').value === '');
  check(`back from ${from}: email editable again`, page.$('email').readOnly === false);
}

{
  // Password step, then Back.
  const page = await load(API);
  check('boot: the first step is shown', page.$('submit').textContent === 'Continue');
  page.$('email').value = 'owner@example.com';
  await page.submit();
  check('password step: reached', page.$('submit').textContent === 'Sign in' && !page.$('link-back').hidden);
  page.$('password').value = 'not-kept';
  await back(page, 'password');
}

{
  // Second-factor step, then Back: the challenge is dropped and the next submit is a lookup again.
  const page = await load(API);
  page.$('email').value = 'owner@example.com';
  await page.submit();
  page.$('password').value = 'a-password';
  await page.submit();
  check('second factor: reached', page.$('submit').textContent === 'Verify' && !page.$('f-code').hidden);
  page.$('code').value = '123456';
  await back(page, 'second factor');
  page.calls.length = 0;
  await page.submit();
  check('back from second factor: the next submit looks the email up again',
    page.calls.length === 1 && page.calls[0][0] === '/api/auth/lookup');
}

{
  // Single sign-on step, then Back: the provider is forgotten.
  const page = await load({ ...API, '/api/auth/lookup': { method: 'sso', idp_display_name: 'Example IdP', start: '/login/sso/x', breakglass: true } });
  page.$('email').value = 'owner@example.com';
  await page.submit();
  check('single sign-on: reached', page.$('submit').textContent === 'Continue with Example IdP');
  await page.$('link-breakglass').fire('click');
  check('break-glass: reached', page.$('login-title').textContent === 'Owner sign-in');
  await back(page, 'break-glass');
  check('back from break-glass: the provider button is hidden', page.$('f-sso').hidden);
}

for (const [link, title] of [['link-forgot', 'Reset password'], ['link-signup', 'Create your account']]) {
  const page = await load(API);
  let thrown = null;
  try { await page.$(link).fire('click'); } catch (e) { thrown = e; }
  check(`${link}: no error (${thrown && thrown.message})`, thrown === null);
  check(`${link}: opens its step`, page.$('login-title').textContent === title);
  await back(page, link);
}

if (failures.length) {
  console.error([...new Set(failures)].join('\n'));
  process.exit(1);
}
console.log('ok');
