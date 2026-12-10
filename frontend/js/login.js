/**
 * Login page: sign-in, first-run setup, signup (cloud), password reset, invite acceptance, SSO and social routing.
 * Modes: setup | lookup | password | sso | breakglass | mfa | forgot | reset | invite | signup | edge.
 */

const $ = (id) => document.getElementById(id);
const params = new URLSearchParams(location.search);
const fragment = new URLSearchParams(location.hash.slice(1));
const actionTokens = {};
for (const action of ['enroll', 'reset', 'invite']) {
  // Read legacy query links too, then remove credentials from browser history.
  const token = fragment.get(action) || params.get(action);
  if (token) {
    actionTokens[action] = token;
    params.delete(action);
  }
}
if (Object.keys(actionTokens).length) {
  const search = params.toString();
  history.replaceState(null, '', location.pathname + (search ? '?' + search : ''));
}
if (params.has('resumeInvite')) {
  try {
    actionTokens.invite = sessionStorage.getItem('agd_pending_invite');
    sessionStorage.removeItem('agd_pending_invite');
  } catch { /* A mailbox link can be reopened after sign-in. */ }
}
// A server redirect keeps the URL fragment, so an old `/#view` link arrives as
// `/login#view`: carry it to the app, which turns it into `/view`. Alert links
// carry a query on the hash (`/#workflows?selectId=abc`); that comes along too.
const next = withHash(safeNext(params.get('next')));

// The theme last applied in the app on this browser (themes.js stores the id).
// base.css already holds n8n Dark.
const THEMES = ['n8n-light', 'default-dark', 'default-light'];
async function applyStoredTheme() {
  let id = null;
  try { id = localStorage.getItem('agd-theme'); } catch { return; }
  if (!THEMES.includes(id)) return;
  const root = document.documentElement;
  try {
    const resp = await fetch(`/themes/${id}.json`);
    if (!resp.ok) return;
    const theme = await resp.json();
    root.dataset.theme = id;
    for (const [key, value] of Object.entries(theme.colors || {})) root.style.setProperty(`--${key}`, value);
    // Generic families stay unquoted, as in themes.js.
    const family = (name, fallback) => (!name ? null : (name === 'system-ui' || name.startsWith('ui-')) ? fallback : `"${name}", ${fallback}`);
    const body = family(theme.fonts?.body, 'system-ui, -apple-system, "Segoe UI", sans-serif');
    const mono = family(theme.fonts?.mono, 'ui-monospace, "SF Mono", Menlo, monospace');
    if (body) root.style.setProperty('--font-body', body);
    if (mono) root.style.setProperty('--font-mono', mono);
    root.style.setProperty('color-scheme', theme.scheme === 'light' ? 'light' : 'dark');
  } catch { /* stay on n8n Dark */ }
}
applyStoredTheme();

let mode = 'lookup';
let invite = null;
let sso = null; // {org, idp_display_name, start, breakglass} from lookup or a refused password login
let challenge = null; // MFA challenge from a password login that needs a second factor
let social = []; // configured social providers (cloud): [{id, label, start}]
let canSignup = false;

// Only same-origin paths. Browsers read `/\host` as `//host` and drop tabs and
// newlines from URLs, so those forms would leave the site after sign-in.
function withHash(path) {
  return path.includes('#') || !/^#[a-z][a-z0-9:-]*(\?[^#\\\x00-\x20]*)?$/i.test(location.hash) ? path : path + location.hash;
}

function safeNext(value) {
  if (!value || !value.startsWith('/') || /^\/[\/\\]/.test(value) || /[\\\x00-\x1f]/.test(value)) return '/';
  return value;
}

async function call(path, body, method = 'POST') {
  const resp = await fetch(path, {
    method,
    headers: { 'Content-Type': 'application/json' },
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    const d = data.detail;
    const err = new Error(typeof d === 'object' ? (d.detail || 'error') : (d || `HTTP ${resp.status}`));
    err.status = resp.status;
    err.detail = d;
    throw err;
  }
  return data;
}

function show(id, on) { $(id).classList.toggle('hidden', !on); }
function msg(text, kind = '') { const m = $('msg'); m.textContent = text || ''; m.className = `login-msg ${kind}`; }

const TEXT = {
  invalid_credentials: 'Wrong email or password.',
  invalid_code: 'That code is not valid.',
  challenge_expired: 'The sign-in attempt expired. Start again.',
  too_many_attempts: 'Too many attempts. Wait a minute and try again.',
  no_membership: 'This account is not a member of this installation.',
  setup_done: 'Setup is already complete. Sign in instead.',
  invalid_token: 'This link is invalid or has expired.',
  invite_invalid: 'This invite is invalid, used, or expired.',
  login_required: 'Sign in with this email first, then open the invite link again.',
  invalid_email: 'Enter a valid email address.',
  csrf_origin_mismatch: 'Request blocked: open the app from its configured URL.',
  sso_required: 'Your organization requires single sign-on for this address.',
  sso_not_provisioned: 'Your identity provider signed you in, but there is no account here yet. Ask an administrator to add you.',
  email_missing: 'The identity provider did not return an email address.',
  email_unverified: 'The identity provider did not mark your email address as verified.',
  subject_missing: 'The identity provider returned no subject.',
  user_disabled: 'This account is disabled.',
  state_mismatch: 'The sign-in attempt expired or was opened in another browser. Try again.',
  state_invalid: 'The sign-in attempt expired or was already used. Try again.',
  idp_error: 'The identity provider refused the sign-in.',
  id_token_invalid: 'The identity provider returned a token this installation could not validate.',
  id_token_missing: 'The identity provider returned no ID token.',
  idp_disabled: 'Single sign-on is not enabled for this organization.',
  no_idp: 'This organization has no identity provider configured.',
  org_not_found: 'Unknown organization.',
  discovery_failed: 'Could not reach the identity provider.',
  discovery_invalid: 'The identity provider discovery document is incomplete.',
  issuer_mismatch: 'The identity provider issuer does not match its configuration.',
  token_rejected: 'The identity provider rejected the authorization code.',
  token_failed: 'Could not reach the identity provider token endpoint.',
  client_secret_unresolved: 'The SSO client secret is not configured on this installation.',
  jwks_failed: 'Could not load the identity provider signing keys.',
  auth_mode_edge: 'This installation authenticates at the edge.',
  verify_email: 'Confirm your email address first. Check your inbox for the link.',
  signup_disabled: 'Self-service signup is not available on this installation.',
  provider_disabled: 'That sign-in provider is not configured here.',
  identity_taken: 'That account is already linked to another user.',
  no_membership: 'This account is not a member of any organization here.',
  subject_missing: 'The provider returned no account id.',
  userinfo_failed: 'Could not read your profile from the provider.',
  code_missing: 'The provider returned no authorization code.',
  weak_password: 'Choose a longer password.',
};

function explain(err) {
  const d = err.detail;
  if (d && typeof d === 'object' && d.detail === 'weak_password') return `Password rejected: ${d.hint || d.reason}.`;
  const code = (d && typeof d === 'object') ? d.detail : (typeof d === 'string' ? d : err.message);
  return TEXT[code] || code || 'Something went wrong.';
}

function ssoStart(email) {
  const q = new URLSearchParams({ next });
  if (email) q.set('login_hint', email);
  return `${sso.start}?${q}`;
}

function setMode(m) {
  mode = m;
  const title = $('login-title'), sub = $('login-sub'), submit = $('submit'), pw = $('password');
  const pwModes = ['setup', 'password', 'breakglass', 'reset', 'invite', 'enroll'];
  show('f-org', m === 'setup');
  show('f-name', m === 'setup' || m === 'enroll' || (m === 'invite' && invite && !invite.account_exists));
  show('f-email', m !== 'reset' && m !== 'enroll');
  show('f-password', pwModes.includes(m) && !(m === 'invite' && invite.account_exists));
  show('f-code', m === 'mfa');
  show('f-sso', m === 'password' && !!sso);
  show('f-social', social.length > 0 && ['lookup', 'password', 'signup'].includes(m));
  show('link-forgot', m === 'password' || m === 'breakglass');
  show('link-signup', canSignup && m === 'lookup');
  show('link-back', ['password', 'sso', 'breakglass', 'forgot', 'mfa', 'signup'].includes(m));
  show('link-breakglass', m === 'sso' && !!(sso && sso.breakglass));
  $('email').readOnly = ['password', 'sso', 'breakglass', 'invite', 'mfa'].includes(m);
  pw.autocomplete = (m === 'password' || m === 'breakglass') ? 'current-password' : 'new-password';
  $('l-password').textContent = ['setup', 'reset', 'invite', 'enroll'].includes(m) ? 'Password (12+ characters)' : 'Password';
  if (sso) $('sso-btn').textContent = `Continue with ${sso.idp_display_name}`;
  if (m === 'setup') {
    title.textContent = 'Create the owner account';
    sub.textContent = 'First run. This email is the owner login for this installation.';
    submit.textContent = 'Create account';
  } else if (m === 'lookup') {
    title.textContent = 'Sign in'; sub.textContent = ''; submit.textContent = 'Continue';
  } else if (m === 'password') {
    title.textContent = 'Sign in'; sub.textContent = ''; submit.textContent = 'Sign in';
  } else if (m === 'sso') {
    title.textContent = 'Sign in';
    sub.textContent = `Your organization signs in with ${sso.idp_display_name}.`;
    submit.textContent = `Continue with ${sso.idp_display_name}`;
  } else if (m === 'signup') {
    title.textContent = 'Create your account';
    sub.textContent = 'Your email is your permanent sign-in. A confirmation link is sent to it.';
    submit.textContent = 'Send confirmation link';
  } else if (m === 'enroll') {
    title.textContent = 'Finish creating your account';
    sub.textContent = 'Choose your display name and password.'; submit.textContent = 'Create account';
  } else if (m === 'mfa') {
    title.textContent = 'Two-factor authentication';
    sub.textContent = 'Enter the code from your authenticator app, or one of your recovery codes.';
    submit.textContent = 'Verify';
  } else if (m === 'breakglass') {
    title.textContent = 'Owner sign-in';
    sub.textContent = 'Break-glass password sign-in for organization owners.';
    submit.textContent = 'Sign in';
  } else if (m === 'forgot') {
    title.textContent = 'Reset password';
    sub.textContent = 'If the address has an account, a reset link is sent to it.';
    submit.textContent = 'Send reset link';
  } else if (m === 'reset') {
    title.textContent = 'Choose a new password'; sub.textContent = ''; submit.textContent = 'Set password';
  } else if (m === 'invite') {
    title.textContent = `Join ${invite.org_name}`;
    sub.textContent = invite.account_exists
      ? `Accept this invitation as ${invite.email}.`
      : `Create your account for ${invite.email}.`;
    submit.textContent = invite.account_exists ? 'Accept invitation' : 'Create account and join';
  } else if (m === 'edge') {
    title.textContent = 'No sign-in needed';
    sub.textContent = 'This installation authenticates at the edge. Open the app directly.';
    show('f-email', false); submit.textContent = 'Open app';
  }
  msg('');
}

function renderSocial() {
  const box = $('social-btns');
  box.innerHTML = '';
  for (const p of social) {
    const b = document.createElement('button');
    b.type = 'button'; b.className = 'btn'; b.textContent = `Continue with ${p.label}`;
    b.onclick = () => { location.href = `${p.start}?${new URLSearchParams({ next })}`; };
    box.appendChild(b);
  }
}

async function init() {
  const flash = {
    verified: ['Email confirmed. Sign in to continue.', 'ok'],
    verify: ['That confirmation link is invalid or expired.', 'err'],
    signed_out: ['Signed out.', 'ok'],
    email_change: {
      done: ['Your sign-in email was changed. Sign in with the new address.', 'ok'],
      cancelled: ['The email change was cancelled.', 'ok'],
      invalid: ['That link is invalid or expired.', 'err'],
      taken: ['That address now belongs to another account.', 'err'],
    },
  };
  let state;
  try { state = await call('/api/auth/state', null, 'GET'); } catch (e) { msg(explain(e), 'err'); return; }
  if (state.mode === 'edge') { setMode('edge'); return; }
  canSignup = !!state.signup;
  social = state.social || [];
  renderSocial();
  if (actionTokens.enroll) { setMode('enroll'); return; }
  if (state.authenticated && !actionTokens.invite && !actionTokens.reset) { location.replace(next); return; }
  if (actionTokens.reset) { setMode('reset'); return; }
  if (params.get('mfa')) { challenge = params.get('mfa'); setMode('mfa'); $('code').focus(); return; }
  if (actionTokens.invite) {
    try { invite = await call('/api/auth/invites/preview', { token: actionTokens.invite }); }
    catch (e) { setMode('lookup'); msg(explain(e), 'err'); return; }
    if (invite.account_exists && !state.authenticated) {
      try {
        sessionStorage.setItem('agd_pending_invite', actionTokens.invite);
        location.replace('/login?' + new URLSearchParams({ next: '/login?resumeInvite=1' }));
      } catch {
        setMode('lookup'); msg('Sign in, then reopen your invitation email.', 'ok');
      }
      return;
    }
    $('email').value = invite.email;
    setMode('invite');
    return;
  }
  if (state.needs_setup) { setMode('setup'); return; }
  if (params.get('signup') && canSignup) { setMode('signup'); return; }
  setMode('lookup');
  if (params.get('forgot')) setMode('forgot');
  if (params.get('verified')) msg(...flash.verified);
  else if (params.get('verify')) msg(...flash.verify);
  else if (params.get('signed_out')) msg(...flash.signed_out);
  else if (params.get('email_change')) { const f = flash.email_change[params.get('email_change')]; if (f) msg(...f); }
  else if (params.get('sso_error')) {
    const detail = params.get('sso_detail');
    msg(explain({ detail: params.get('sso_error') }) + (detail ? ` (${detail})` : ''), 'err');
  }
}

async function submit(ev) {
  ev.preventDefault();
  const email = $('email').value.trim();
  const password = $('password').value;
  const btn = $('submit');
  btn.disabled = true;
  try {
    if (mode === 'edge') { location.href = '/'; return; }
    if (mode === 'setup') {
      await call('/api/auth/setup', { email, password, display_name: $('display_name').value, org_name: $('org_name').value });
      location.replace(next); return;
    }
    if (mode === 'lookup') {
      if (!email) { msg('Enter your email.', 'err'); return; }
      const r = await call('/api/auth/lookup', { email });
      if (r.method === 'sso') { sso = r; setMode('sso'); return; }
      sso = r.sso || null;
      setMode('password');
      $('password').focus();
      return;
    }
    if (mode === 'sso') { location.href = ssoStart(email); return; }
    if (mode === 'mfa') {
      const r = await call('/api/auth/mfa/verify', { challenge, code: $('code').value.trim() });
      location.replace(params.get('mfa') ? safeNext(r.next) : next); return;
    }
    if (mode === 'signup') {
      await call('/api/auth/signup', { email });
      setMode('lookup');
      $('email').value = email;
      msg('Check your inbox and open the confirmation link, then sign in.', 'ok');
      return;
    }
    if (mode === 'enroll') {
      await call('/api/auth/signup/complete', { token: actionTokens.enroll, password, display_name: $('display_name').value });
      location.replace('/login?verified=1'); return;
    }
    if (mode === 'password' || mode === 'breakglass') {
      let r;
      try {
        r = await call('/api/auth/login', { email, password });
      } catch (e) {
        if (e.detail && typeof e.detail === 'object' && e.detail.detail === 'sso_required') {
          sso = { ...e.detail, breakglass: false };
          setMode('sso');
          msg(TEXT.sso_required, 'err');
          return;
        }
        throw e;
      }
      if (r.mfa_required) { challenge = r.challenge; setMode('mfa'); $('code').focus(); return; }
      location.replace(next); return;
    }
    if (mode === 'forgot') {
      await call('/api/auth/password/forgot', { email });
      msg('If that address has an account, a reset link is on its way.', 'ok');
      return;
    }
    if (mode === 'reset') {
      await call('/api/auth/password/reset', { token: actionTokens.reset, new_password: password });
      location.replace('/login?verified=1'); return;
    }
    if (mode === 'invite') {
      await call('/api/auth/invites/accept', {
        token: actionTokens.invite, password, display_name: $('display_name').value,
      });
      location.replace('/'); return;
    }
  } catch (e) {
    if (e.detail === 'verify_email' && canSignup) {
      msg(`${TEXT.verify_email} `, 'err');
      const a = document.createElement('a'); a.textContent = 'Resend it'; a.style.cursor = 'pointer';
      a.onclick = async () => { try { await call('/api/auth/signup/resend', { email }); msg('Sent.', 'ok'); } catch (err) { msg(explain(err), 'err'); } };
      $('msg').appendChild(a);
      return;
    }
    msg(explain(e), 'err');
  } finally {
    btn.disabled = false;
  }
}

$('login-form').addEventListener('submit', submit);
$('sso-btn').addEventListener('click', () => { location.href = ssoStart($('email').value.trim()); });
$('link-forgot').addEventListener('click', () => { setMode('forgot'); });
$('link-breakglass').addEventListener('click', () => { setMode('breakglass'); $('password').focus(); });
$('link-signup').addEventListener('click', () => { setMode('signup'); $('email').focus(); });
$('link-back').addEventListener('click', () => { sso = null; challenge = null; setMode('lookup'); $('password').value = ''; $('code').value = ''; });
init();
