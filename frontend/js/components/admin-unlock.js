/**
 * Installation administration on an open install (edge mode with the gate off).
 *
 * Three pieces: the unlock dialog (one password field for the admin token), the
 * Unlock / Lock control in the sidebar account menu, and the notice shown when
 * a route asked for an installation administrator. The token itself stays in
 * api.js; this file only hands it over once, from the field to unlockAdmin().
 */

import { adminAccess, unlockAdmin, lockAdmin, onAdminAccess } from '../api.js';
import { esc } from '../lib/html.js';
import * as toast from './toast.js';

const WHAT_NEEDS_IT = 'Secrets, containers and clusters, modules, MCP servers, assistant and agent settings, the Harness vault, backup settings and parts of the setup wizard need an installation administrator.';

/** Plain sentences for the current state: what is locked and the two ways forward. */
export function waysForward(access = adminAccess()) {
  const local = 'Set AGD_AUTH_MODE=local on the server and restart, then sign in with an account.';
  if (!access.tokenConfigured) {
    return {
      lead: `This install is open: everyone who reaches it is an operator. ${WHAT_NEEDS_IT} This install has no admin token, so nothing can unlock them yet.`,
      ways: ['Set AGD_ADMIN_TOKEN on the server and restart, then unlock here with that token.', local],
    };
  }
  return {
    lead: `This install is open: everyone who reaches it is an operator. ${WHAT_NEEDS_IT}`,
    ways: ['Unlock installation administration with the admin token (AGD_ADMIN_TOKEN).', local],
  };
}

let dialogOpen = null;  // the promise of the dialog on screen, so a second request joins it

/** Opens the unlock dialog. Resolves true once the token was accepted, false when dismissed. */
export function openDialog() {
  if (dialogOpen) return dialogOpen;
  const opener = document.activeElement;
  dialogOpen = new Promise((resolve) => {
    const root = document.createElement('div');
    root.className = 'modal';
    root.setAttribute('role', 'dialog');
    root.setAttribute('aria-modal', 'true');
    root.setAttribute('aria-labelledby', 'admin-unlock-title');
    root.innerHTML = `
      <form class="modal-content" id="admin-unlock-form" autocomplete="off">
        <h2 id="admin-unlock-title">Unlock installation administration</h2>
        <p>Enter the admin token of this install (AGD_ADMIN_TOKEN). It is kept in this page's memory only and sent with this page's requests to the app. Lock, reload or close the page and it is gone.</p>
        <label class="admin-unlock-label" for="admin-unlock-token">Admin token</label>
        <input type="password" id="admin-unlock-token" class="admin-unlock-input" autocomplete="off" spellcheck="false">
        <p class="admin-unlock-error" id="admin-unlock-error" role="alert"></p>
        <div class="admin-unlock-actions">
          <button type="button" class="btn btn-sm" id="admin-unlock-cancel">Cancel</button>
          <button type="submit" class="btn btn-sm btn-primary" id="admin-unlock-submit">Unlock</button>
        </div>
      </form>`;
    const input = root.querySelector('#admin-unlock-token');
    const error = root.querySelector('#admin-unlock-error');
    const submit = root.querySelector('#admin-unlock-submit');

    const finish = (ok) => {
      input.value = '';
      document.removeEventListener('keydown', onKey);
      root.remove();
      dialogOpen = null;
      if (opener && typeof opener.focus === 'function' && document.contains(opener)) opener.focus();
      resolve(ok);
    };
    const onKey = (e) => {
      if (e.key === 'Escape') { finish(false); return; }
      if (e.key !== 'Tab') return;
      const stops = [input, root.querySelector('#admin-unlock-cancel'), submit].filter(el => !el.disabled);
      const first = stops[0], last = stops[stops.length - 1];
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
    };

    root.querySelector('#admin-unlock-form').addEventListener('submit', async (e) => {
      e.preventDefault();
      submit.disabled = true;
      error.textContent = '';
      try {
        await unlockAdmin(input.value);
        finish(true);
      } catch (err) {
        error.textContent = err.message;
        submit.disabled = false;
        input.value = '';
        input.focus();
      }
    });
    root.querySelector('#admin-unlock-cancel').addEventListener('click', () => finish(false));
    root.addEventListener('click', (e) => { if (e.target === root) finish(false); });
    document.addEventListener('keydown', onKey);
    document.body.appendChild(root);
    setTimeout(() => input.focus(), 0);
  });
  return dialogOpen;
}

// ── Sidebar control ─────────────────────────────────────────────────────────

/** Fills #admin-access in the account menu. Hidden unless the install is open. */
export function renderControl() {
  const box = document.getElementById('admin-access');
  if (!box) return;
  const access = adminAccess();
  if (!access.open) { box.hidden = true; box.innerHTML = ''; return; }
  box.hidden = false;
  const state = access.unlocked
    ? 'Unlocked for this page.'
    : access.tokenConfigured
      ? 'Locked. Everyone here is an operator.'
      : 'Locked. Needs AGD_ADMIN_TOKEN set on the server, or AGD_AUTH_MODE=local.';
  const action = access.unlocked
    ? '<button type="button" class="btn btn-sm" id="admin-lock-btn">Lock</button>'
    : access.tokenConfigured
      ? '<button type="button" class="btn btn-sm" id="admin-unlock-btn">Unlock installation administration</button>'
      : '';
  box.innerHTML = `
    <span class="sb-field-label">Installation administration</span>
    <span class="sb-note">${esc(state)}</span>
    ${action}`;
  box.querySelector('#admin-unlock-btn')?.addEventListener('click', () => { openDialog(); });
  box.querySelector('#admin-lock-btn')?.addEventListener('click', () => { lockAdmin(); });
}

// ── Notice ──────────────────────────────────────────────────────────────────

let dismissed = false;  // the notice was closed by hand; the sidebar control remains

function hideNotice() {
  document.getElementById('admin-notice')?.remove();
}

function showNotice() {
  if (dismissed || document.getElementById('admin-notice')) return;
  const access = adminAccess();
  if (!access.open || access.unlocked) return;
  // The setup wizard says the same in place, on the step that needs it.
  const wizard = document.getElementById('wizard-modal');
  if (wizard && !wizard.classList.contains('hidden')) return;
  const { lead, ways } = waysForward(access);
  const bar = document.createElement('div');
  bar.id = 'admin-notice';
  bar.className = 'admin-notice';
  bar.setAttribute('role', 'status');
  bar.innerHTML = `
    <p class="admin-notice-title">This page needs an installation administrator</p>
    <p>${esc(lead)}</p>
    <ol>${ways.map(w => `<li>${esc(w)}</li>`).join('')}</ol>
    <div class="admin-notice-actions">
      ${access.tokenConfigured ? '<button type="button" class="btn btn-sm btn-primary" id="admin-notice-unlock">Unlock installation administration</button>' : ''}
      <button type="button" class="btn btn-sm btn-ghost" id="admin-notice-dismiss">Dismiss</button>
    </div>`;
  bar.querySelector('#admin-notice-unlock')?.addEventListener('click', () => { openDialog(); });
  bar.querySelector('#admin-notice-dismiss').addEventListener('click', () => { dismissed = true; hideNotice(); });
  document.body.appendChild(bar);
}

/**
 * Wires the control and the notice. `onChange()` runs after an unlock or a lock,
 * so the app can render the current view again with the new authority.
 */
export function init({ onChange = () => {} } = {}) {
  renderControl();
  onAdminAccess((reason) => {
    if (reason === 'needed') { showNotice(); return; }
    hideNotice();
    renderControl();
    if (reason === 'unlocked') { dismissed = false; toast.success('Installation administration unlocked for this page'); }
    if (reason === 'locked') toast.info('Installation administration locked');
    if (reason === 'rejected') toast.error('The admin token was refused, so it was dropped. Unlock again to continue.');
    onChange(reason);
  });
}
