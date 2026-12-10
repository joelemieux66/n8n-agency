/**
 * Settings > Account: profile, sign-in email, password, sign-in methods, two-factor, sessions, sign out.
 */

import { get, post, patch, del } from '../api.js';
import * as toast from '../components/toast.js';
import { esc, attr } from '../lib/html.js';

export async function renderAccount(el) {
  let me;
  try { me = await get('/api/auth/me'); } catch (e) {
    el.innerHTML = `<div class="card"><p style="font-size:13px;color:var(--text-secondary)">${esc(e.message)}</p></div>`;
    return;
  }
  const primary = me.emails.find(x => x.kind === 'primary');
  const aliases = me.emails.filter(x => x.kind === 'alias');
  const hasPassword = me.identities.some(i => i.provider === 'password');
  el.innerHTML = `
    <div class="card" style="margin-bottom:16px">
      <div class="card-header"><span class="card-title">Profile</span></div>
      <div style="display:grid;grid-template-columns:1fr auto;gap:10px;align-items:end;max-width:520px">
        <div><label style="font-size:12px;color:var(--text-secondary)">Display name</label>
          <input id="acct-name" type="text" maxlength="120" value="${attr(me.display_name)}" style="width:100%"></div>
        <button class="btn btn-sm" id="acct-save-name">Save</button>
      </div>
      <p style="font-size:12px;color:var(--text-dim);margin-top:10px">
        Role in this organization: <strong>${esc(me.org_role || 'none')}</strong>.
        Signed in with ${esc(me.auth_method)}${me.fresh ? '' : ' (re-enter your password for sensitive changes)'}.
      </p>
    </div>

    <div class="card" style="margin-bottom:16px">
      <div class="card-header"><span class="card-title">Sign-in email</span></div>
      <p style="font-size:13px;margin-bottom:6px"><strong>${esc(primary?.email || '')}</strong>
        ${primary?.verified_at ? '<span style="font-size:11px;color:var(--success)">verified</span>'
          : '<span style="font-size:11px;color:var(--warning)">unverified</span> <button class="btn btn-sm btn-ghost" id="acct-verify">Send verification</button>'}
      </p>
      ${aliases.length ? `<p style="font-size:12px;color:var(--text-secondary)">Previous addresses (still sign in): ${aliases.map(a =>
        `<code>${esc(a.email)}</code> <button class="btn btn-sm btn-ghost acct-rm-alias" data-email="${attr(a.email)}" title="Remove">×</button>`).join(' ')}</p>` : ''}
      <div style="display:grid;grid-template-columns:1fr auto;gap:10px;align-items:end;max-width:520px;margin-top:10px">
        <div><label style="font-size:12px;color:var(--text-secondary)">Change to</label>
          <input id="acct-new-email" type="email" placeholder="new@address.com" style="width:100%"></div>
        <button class="btn btn-sm" id="acct-change-email">Request change</button>
      </div>
      <p style="font-size:11px;color:var(--text-dim);margin-top:8px">The new address gets a confirmation link; the old one can cancel within 24 hours. The old address keeps working as a sign-in alias.</p>
      <div id="acct-email-msg" style="font-size:12px;margin-top:6px"></div>
    </div>

    <div class="card" style="margin-bottom:16px">
      <div class="card-header"><span class="card-title">Password</span></div>
      <div style="display:grid;gap:10px;max-width:520px">
        ${hasPassword ? `<div><label style="font-size:12px;color:var(--text-secondary)">Current password</label>
          <input id="acct-pw-current" type="password" autocomplete="current-password" style="width:100%"></div>` : ''}
        <div><label style="font-size:12px;color:var(--text-secondary)">New password (12+ characters)</label>
          <input id="acct-pw-new" type="password" autocomplete="new-password" minlength="12" style="width:100%"></div>
        <div><button class="btn btn-sm" id="acct-pw-save">${hasPassword ? 'Change password' : 'Set password'}</button></div>
      </div>
      <p style="font-size:11px;color:var(--text-dim);margin-top:8px">Changing it signs out every other session.</p>
    </div>

    <div class="card" style="margin-bottom:16px" id="acct-methods-card">
      <div class="card-header"><span class="card-title">Sign-in methods</span></div>
      <table class="data-table" style="width:100%;font-size:12px"><tbody>
        ${me.identities.map(i => `<tr><td><strong>${esc(providerLabel(i.provider, me))}</strong></td>
          <td style="color:var(--text-secondary)">${i.provider === 'password' ? '' : esc(i.subject)}</td>
          <td>last used ${esc(i.last_used_at || 'never')}</td>
          <td style="text-align:right">${i.provider === 'password' || me.identities.length < 2 ? '' : `<button class="btn btn-sm btn-ghost acct-unlink" data-provider="${attr(i.provider)}">Remove</button>`}</td></tr>`).join('')}
      </tbody></table>
      ${(me.social_providers || []).filter(p => !me.identities.some(i => i.provider === p.id)).length ? `<div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:10px">
        ${(me.social_providers || []).filter(p => !me.identities.some(i => i.provider === p.id)).map(p => `<button class="btn btn-sm acct-link" data-provider="${attr(p.id)}" data-start="${attr(p.start)}">Link ${esc(p.label)}</button>`).join('')}
      </div>` : ''}
      <p style="font-size:11px;color:var(--text-dim);margin-top:8px">Every method resolves to this one account; the email above stays the login identity. Linking opens the provider in a popup.</p>
    </div>

    <div class="card" style="margin-bottom:16px" id="acct-mfa-card">
      <div class="card-header"><span class="card-title">Two-factor authentication</span></div>
      ${me.mfa_enrollment_required ? '<p style="font-size:13px;color:var(--warning);margin-bottom:8px">Your organization requires two-factor authentication. Enable it here to continue.</p>' : ''}
      <p style="font-size:13px;margin-bottom:8px">${me.mfa_enabled
        ? `<strong>On.</strong> Authenticator app (TOTP). Recovery codes left: ${me.recovery_codes_left}.`
        : (hasPassword ? '<strong>Off.</strong> Add an authenticator app as a second factor for password sign-in.' : '<strong>Not applicable.</strong> This account signs in through an identity provider.')}</p>
      <div style="display:flex;gap:8px;flex-wrap:wrap">
        ${me.mfa_enabled
          ? '<button class="btn btn-sm" id="acct-mfa-regen">New recovery codes</button><button class="btn btn-sm btn-ghost" id="acct-mfa-disable">Turn off</button>'
          : (hasPassword ? '<button class="btn btn-sm" id="acct-mfa-enable">Turn on</button>' : '')}
      </div>
      <div id="acct-mfa-box" style="margin-top:10px"></div>
    </div>

    <div class="card" style="margin-bottom:16px">
      <div class="card-header"><span class="card-title">Sessions</span></div>
      <div id="acct-sessions"></div>
    </div>

    <div class="card">
      <div class="card-header"><span class="card-title">Sign out</span></div>
      <button class="btn btn-sm btn-ghost" id="acct-logout">Sign out of this session</button>
    </div>`;

  el.querySelector('#acct-save-name').onclick = async () => {
    try { await patch('/api/auth/me', { display_name: el.querySelector('#acct-name').value }); toast.success('Saved'); }
    catch (e) { toast.error(e.message); }
  };
  el.querySelector('#acct-verify')?.addEventListener('click', async () => {
    try {
      const r = await post('/api/auth/verify/send', {});
      toast.success(r.delivered ? 'Verification email sent' : 'Email could not be delivered. Contact your administrator.');
    } catch (e) { toast.error(e.message); }
  });
  el.querySelectorAll('.acct-rm-alias').forEach(b => b.onclick = async () => {
    try { await stepUp(() => post('/api/auth/email/remove-alias', { email: b.dataset.email })); renderAccount(el); }
    catch (e) { toast.error(e.message); }
  });
  el.querySelector('#acct-change-email').onclick = async () => {
    const m = el.querySelector('#acct-email-msg');
    try {
      const r = await stepUp(() => post('/api/auth/email/change', { new_email: el.querySelector('#acct-new-email').value }));
      m.textContent = r.delivered ? 'Confirmation sent to the new address.' : 'Email could not be delivered. Contact your administrator.';
    } catch (e) { m.textContent = e.message; }
  };
  el.querySelector('#acct-pw-save').onclick = async () => {
    try {
      const r = await stepUp(() => post('/api/auth/password/change', {
        current_password: el.querySelector('#acct-pw-current')?.value || '',
        new_password: el.querySelector('#acct-pw-new').value,
      }));
      toast.success(`Password changed; ${r.sessions_revoked} other session(s) signed out`);
      renderAccount(el);
    } catch (e) { toast.error(e.message); }
  };
  el.querySelectorAll('.acct-link').forEach(b => b.onclick = async () => {
    try { await ssoPopup('link', orgId(), b.dataset.start); toast.success('Linked'); renderAccount(el); }
    catch (e) { toast.error(/identity_taken/.test(e.message) ? 'That account is already linked to another user.' : e.message); }
  });
  el.querySelectorAll('.acct-unlink').forEach(b => b.onclick = async () => {
    if (!confirm(`Remove ${b.dataset.provider} as a sign-in method?`)) return;
    try { await stepUp(() => del(`/api/auth/identities/${encodeURIComponent(b.dataset.provider)}`)); renderAccount(el); }
    catch (e) { toast.error(e.message); }
  });
  const mfaBox = el.querySelector('#acct-mfa-box');
  const showCodes = (codes, note) => {
    mfaBox.innerHTML = `<p style="font-size:12px;color:var(--text-secondary)">${esc(note)} Each code works once. Store them somewhere safe; they are not shown again.</p>
      <pre style="font-size:13px;line-height:1.6;padding:10px;background:var(--bg-elevated);border-radius:6px;user-select:all">${codes.map(esc).join('\n')}</pre>
      <button class="btn btn-sm" id="acct-mfa-done">Done</button>`;
    mfaBox.querySelector('#acct-mfa-done').onclick = () => renderAccount(el);
  };
  el.querySelector('#acct-mfa-enable')?.addEventListener('click', async () => {
    let r;
    try { r = await stepUp(() => post('/api/auth/mfa/enroll', {})); } catch (e) { toast.error(e.message); return; }
    mfaBox.innerHTML = `<div style="display:grid;grid-template-columns:auto 1fr;gap:16px;align-items:start;max-width:620px">
        <div style="background:#fff;padding:6px;border-radius:6px;line-height:0">${r.qr_svg}</div>
        <div style="font-size:12px;color:var(--text-secondary)">
          <p>Scan the code with your authenticator app, or enter this key by hand:</p>
          <p style="margin:6px 0"><code style="user-select:all">${esc(r.secret)}</code></p>
          <label style="display:block;margin-top:8px">Code from the app
            <input id="acct-mfa-code" type="text" inputmode="numeric" autocomplete="one-time-code" maxlength="8" style="width:100%"></label>
          <div style="margin-top:8px;display:flex;gap:8px"><button class="btn btn-sm" id="acct-mfa-confirm">Confirm and turn on</button>
            <button class="btn btn-sm btn-ghost" id="acct-mfa-cancel">Cancel</button></div>
          <div id="acct-mfa-msg" style="margin-top:6px"></div>
        </div></div>`;
    mfaBox.querySelector('#acct-mfa-cancel').onclick = () => { mfaBox.innerHTML = ''; };
    mfaBox.querySelector('#acct-mfa-confirm').onclick = async () => {
      const m = mfaBox.querySelector('#acct-mfa-msg');
      try {
        const c = await stepUp(() => post('/api/auth/mfa/confirm', { code: mfaBox.querySelector('#acct-mfa-code').value.trim() }));
        toast.success(`Two-factor authentication is on; ${c.sessions_revoked} other session(s) signed out`);
        showCodes(c.recovery_codes, 'Recovery codes for when the app is unavailable.');
      } catch (e) { m.textContent = /invalid_code/.test(e.message) ? 'That code did not match. Check the time on your device and try again.' : e.message; }
    };
  });
  el.querySelector('#acct-mfa-regen')?.addEventListener('click', async () => {
    const code = prompt('Enter a code from your authenticator app (or a recovery code) to issue new recovery codes');
    if (!code) return;
    try {
      const r = await stepUp(() => post('/api/auth/mfa/recovery/regenerate', { code: code.trim() }));
      showCodes(r.recovery_codes, 'New recovery codes. The previous set no longer works.');
    } catch (e) { toast.error(/invalid_code/.test(e.message) ? 'That code is not valid.' : e.message); }
  });
  el.querySelector('#acct-mfa-disable')?.addEventListener('click', async () => {
    const code = prompt('Enter a code from your authenticator app (or a recovery code) to turn two-factor authentication off');
    if (!code) return;
    try {
      await stepUp(() => post('/api/auth/mfa/disable', { code: code.trim() }));
      toast.success('Two-factor authentication is off');
      renderAccount(el);
    } catch (e) { toast.error(/invalid_code/.test(e.message) ? 'That code is not valid.' : e.message); }
  });
  el.querySelector('#acct-logout').onclick = async () => {
    let r = {};
    try { r = await post('/api/auth/logout', {}); } catch { /* cookie cleared anyway */ }
    location.href = r.redirect || '/login';
  };
  await renderSessions(el.querySelector('#acct-sessions'));
}

async function renderSessions(box) {
  let rows = [];
  try { rows = (await get('/api/auth/sessions')).sessions; } catch (e) { box.textContent = e.message; return; }
  box.innerHTML = `<table class="data-table" style="width:100%;font-size:12px">
    <thead><tr><th>Signed in</th><th>Last seen</th><th>IP</th><th>Browser</th><th></th></tr></thead>
    <tbody>${rows.map(s => `<tr>
      <td>${esc(s.created_at)}${s.current ? ' <span style="color:var(--accent-text)">(this one)</span>' : ''}</td>
      <td>${esc(s.last_seen_at)}</td><td>${esc(s.ip)}</td>
      <td title="${attr(s.user_agent)}">${esc(s.user_agent.slice(0, 48))}</td>
      <td>${s.current ? '' : `<button class="btn btn-sm btn-ghost sess-revoke" data-id="${attr(s.id)}">Sign out</button>`}</td>
    </tr>`).join('')}</tbody></table>`;
  box.querySelectorAll('.sess-revoke').forEach(b => b.onclick = async () => {
    try { await del(`/api/auth/sessions/${b.dataset.id}`); renderSessions(box); } catch (e) { toast.error(e.message); }
  });
}

const SOCIAL_LABELS = { google: 'Google', microsoft: 'Microsoft', github: 'GitHub', password: 'Password' };

function providerLabel(provider, me) {
  if (SOCIAL_LABELS[provider]) return SOCIAL_LABELS[provider];
  const kind = provider.split(':')[0];
  return kind === 'oidc' || kind === 'saml' ? `Organization SSO (${kind.toUpperCase()})` : provider;
}

/** The active org's id (routes) and slug (SSO start paths). */
export const orgId = () => window.__auth?.user?.org_id || 'default';
export const orgSlug = () => window.__auth?.user?.org_slug || orgId();

/** Run a sensitive call; on step_up_required, ask for the password, re-auth, retry once. */
export async function stepUp(fn) {
  try { return await fn(); }
  catch (e) {
    if (e.status !== 403 || !/step_up_required/.test(e.message)) throw e;
    const method = (window.__auth?.user || {}).auth_method;
    if (method === 'oidc' || method === 'saml') {
      await ssoPopup('stepup', orgSlug(), `/api/auth/${method}/${encodeURIComponent(orgSlug())}/start`);
      return fn();
    }
    const pw = prompt('Re-enter your password to continue');
    if (!pw) throw new Error('Cancelled');
    try { await post('/api/auth/reauth', { password: pw }); }
    catch (err) {
      if (/mfa_code_required/.test(err.message)) {
        const code = prompt('Enter the code from your authenticator app (or a recovery code)');
        if (!code) throw new Error('Cancelled');
        await post('/api/auth/reauth', { password: pw, code: code.trim() });
        return fn();
      }
      if (!/no_password/.test(err.message)) throw err;
      const start = (err.detail && err.detail.sso) ? String(err.detail.sso).split('?')[0] : undefined;
      await ssoPopup('stepup', orgSlug(), start);
    }
    return fn();
  }
}

/** Open an IdP or social provider in a popup for `purpose` (test | stepup | link); resolves with the callback's message.
 *  `start` is the start path (`/api/auth/<oidc|saml>/<org>/start`, `/api/auth/oauth/github/start`); org OIDC when not given. */
export function ssoPopup(purpose, org = 'default', start) {
  return new Promise((resolve, reject) => {
    const base = start || `/api/auth/oidc/${encodeURIComponent(org)}/start`;
    const w = window.open(`${base}?purpose=${purpose}`, 'agd-sso', 'width=540,height=680');
    if (!w) { reject(new Error('Popup blocked')); return; }
    const done = (fn, v) => { window.removeEventListener('message', onMsg); clearInterval(timer); fn(v); };
    const onMsg = (ev) => {
      if (ev.origin !== location.origin || !ev.data || ev.data.type !== 'agd-sso') return;
      if (ev.data.ok) done(resolve, ev.data);
      else done(reject, new Error(`${ev.data.error}${ev.data.detail ? ': ' + ev.data.detail : ''}`));
    };
    window.addEventListener('message', onMsg);
    const timer = setInterval(() => { if (w.closed) done(reject, new Error('Cancelled')); }, 500);
  });
}
