/**
 * Settings > Organization: name, members, invites, domains, single sign-on, API keys, ingest tokens, leave.
 * Members see the summary and the leave button; the rest is admin and owner only.
 */

import { get, post, put, patch, del } from '../api.js';
import * as toast from '../components/toast.js';
import { stepUp, ssoPopup, orgId } from './settings-account.js';
import { esc, attr, safeUrl } from '../lib/html.js';

let ORG = 'default'; // the active org id, read when the tab renders
const ORG_ROLES = ['owner', 'admin', 'member'];
const WS_ROLES = ['viewer', 'operator', 'admin'];
const label = (t) => `<label style="font-size:12px;color:var(--text-secondary)">${t}</label>`;

export async function renderOrganization(el) {
  ORG = orgId();
  let org;
  try { org = await get(`/api/orgs/${ORG}`); } catch (e) {
    el.innerHTML = `<div class="card"><p style="font-size:13px;color:var(--text-secondary)">${esc(e.message)}</p></div>`;
    return;
  }
  const isAdmin = org.my_role === 'owner' || org.my_role === 'admin';
  const canLeave = !(org.my_role === 'owner' && (org.owners || 1) <= 1);
  el.innerHTML = `
    <div class="card" style="margin-bottom:16px">
      <div class="card-header"><span class="card-title">Organization</span></div>
      <div style="display:grid;grid-template-columns:1fr auto;gap:10px;align-items:end;max-width:520px">
        <div>${label('Name')}
          <input id="org-name" type="text" maxlength="120" value="${attr(org.name)}" style="width:100%" ${isAdmin ? '' : 'disabled'}></div>
        ${isAdmin ? '<button class="btn btn-sm" id="org-save">Save</button>' : ''}
      </div>
      <p style="font-size:12px;color:var(--text-dim);margin-top:10px">Members: ${org.members} · SSO: ${esc(org.sso_mode)} · Your role: <strong>${esc(org.my_role)}</strong>${org.personal ? ' · personal organization' : ''}</p>
      ${org.cloud ? `<div style="margin-top:10px;display:flex;gap:8px;align-items:center">
        <button class="btn btn-sm btn-ghost" id="org-leave" ${canLeave ? '' : 'disabled title="The last owner cannot leave"'}>Leave organization</button>
        <span style="font-size:11px;color:var(--text-dim)">${canLeave ? 'Your sessions here end and your API keys in this organization are disabled.' : 'Add another owner before leaving.'}</span>
      </div>` : ''}
    </div>
    ${isAdmin ? `
    <div class="card" style="margin-bottom:16px">
      <div class="card-header"><span class="card-title">Members</span></div>
      <div id="org-members"></div>
    </div>
    <div class="card" style="margin-bottom:16px">
      <div class="card-header"><span class="card-title">Invites</span></div>
      <div style="display:grid;grid-template-columns:2fr 1fr 1fr auto;gap:8px;align-items:end;max-width:760px">
        <div>${label('Email')}<input id="inv-email" type="email" style="width:100%"></div>
        <div>${label('Org role')}
          <select id="inv-role" style="width:100%"><option value="member">member</option><option value="admin">admin</option></select></div>
        <div>${label('Workspaces (all)')}
          <select id="inv-ws" style="width:100%">${WS_ROLES.map(r => `<option value="${r}">${r}</option>`).join('')}</select></div>
        <button class="btn btn-sm" id="inv-send">Invite</button>
      </div>
      <div id="inv-msg" style="font-size:12px;margin-top:8px;word-break:break-all"></div>
      <div id="org-invites" style="margin-top:12px"></div>
    </div>
    <div class="card" style="margin-bottom:16px">
      <div class="card-header"><span class="card-title">Email domains</span></div>
      <p style="font-size:12px;color:var(--text-secondary);margin-bottom:10px">A verified domain routes its addresses to your identity provider and lets SSO be required for them. Publish the TXT record shown, then verify.</p>
      <div style="display:grid;grid-template-columns:2fr auto;gap:8px;align-items:end;max-width:520px">
        <div>${label('Domain')}<input id="dom-name" type="text" placeholder="example.com" style="width:100%"></div>
        <button class="btn btn-sm" id="dom-add">Add</button>
      </div>
      <div id="org-domains" style="margin-top:12px"></div>
    </div>
    <div class="card" style="margin-bottom:16px">
      <div class="card-header"><span class="card-title">Single sign-on</span></div>
      <div id="org-sso"></div>
    </div>
    <div class="card" style="margin-bottom:16px">
      <div class="card-header"><span class="card-title">Pending SSO sign-ins</span></div>
      <p style="font-size:12px;color:var(--text-secondary);margin-bottom:10px">People your identity provider asserted who have no membership here. Invite them, or turn on automatic provisioning.</p>
      <div id="org-pending"></div>
    </div>
    <div class="card" style="margin-bottom:16px">
      <div class="card-header"><span class="card-title">API keys</span></div>
      <p style="font-size:12px;color:var(--text-secondary);margin-bottom:10px">Keys for <code>/api/v1</code> (<code>X-API-Key</code>). The value is shown once.</p>
      <div style="display:grid;grid-template-columns:2fr 1fr auto;gap:8px;align-items:end;max-width:600px">
        <div>${label('Name')}<input id="key-name" type="text" style="width:100%"></div>
        <div>${label('Scope')}
          <select id="key-scope" style="width:100%"><option value="read">read</option><option value="trigger">trigger</option><option value="admin">admin</option></select></div>
        <button class="btn btn-sm" id="key-create">Create</button>
      </div>
      <div id="key-msg" style="font-size:12px;margin-top:8px;word-break:break-all"></div>
      <div id="org-keys" style="margin-top:12px"></div>
    </div>
    <div class="card">
      <div class="card-header"><span class="card-title">Ingest tokens</span></div>
      <p style="font-size:12px;color:var(--text-secondary);margin-bottom:10px">Tokens for machine ingest into this organization: the error and message webhooks (<code>X-AGD-Webhook-Token</code>) and the OTLP trace receiver (<code>X-AGD-OTel-Token</code>). What they send is filed under this organization. The value is shown once.</p>
      <div style="display:grid;grid-template-columns:2fr 1fr auto;gap:8px;align-items:end;max-width:600px">
        <div>${label('Name')}<input id="ing-name" type="text" style="width:100%"></div>
        <div>${label('Kind')}
          <select id="ing-kind" style="width:100%"><option value="webhook">webhook</option><option value="otel">otel</option></select></div>
        <button class="btn btn-sm" id="ing-create">Create</button>
      </div>
      <div id="ing-msg" style="font-size:12px;margin-top:8px;word-break:break-all"></div>
      <div id="org-ingest" style="margin-top:12px"></div>
    </div>` : ''}`;

  el.querySelector('#org-leave')?.addEventListener('click', async () => {
    if (!confirm(`Leave ${org.name}?`)) return;
    try {
      const r = await post(`/api/orgs/${ORG}/leave`, {});
      location.href = r.switched_to ? '/' : '/login';
    } catch (e) { toast.error(e.message === 'last_owner' ? 'Add another owner before leaving.' : e.message); }
  });
  if (!isAdmin) return;
  el.querySelector('#org-save').onclick = async () => {
    try { await patch(`/api/orgs/${ORG}`, { name: el.querySelector('#org-name').value }); toast.success('Saved'); }
    catch (e) { toast.error(e.message); }
  };
  el.querySelector('#inv-send').onclick = async () => {
    const m = el.querySelector('#inv-msg');
    try {
      const r = await post(`/api/orgs/${ORG}/invites`, {
        email: el.querySelector('#inv-email').value, org_role: el.querySelector('#inv-role').value,
        workspace_roles: { '*': el.querySelector('#inv-ws').value },
      });
      m.innerHTML = r.emailed ? `Invite emailed to ${esc(r.email)}.`
        : !r.link ? 'Email delivery failed. Ask your administrator to check the mail provider.'
        : `No email provider. Send this link to ${esc(r.email)}: <code>${esc(location.origin + r.link)}</code>`;
      el.querySelector('#inv-email').value = '';
      renderInvites(el.querySelector('#org-invites'));
    } catch (e) {
      m.textContent = e.message;
    }
  };
  el.querySelector('#dom-add').onclick = async () => {
    try {
      await post(`/api/orgs/${ORG}/domains`, { domain: el.querySelector('#dom-name').value });
      el.querySelector('#dom-name').value = '';
      renderDomains(el.querySelector('#org-domains'));
    } catch (e) { toast.error(e.message); }
  };
  el.querySelector('#key-create').onclick = async () => {
    const m = el.querySelector('#key-msg');
    try {
      const r = await stepUp(() => post(`/api/orgs/${ORG}/api-keys`, {
        name: el.querySelector('#key-name').value, scopes: [el.querySelector('#key-scope').value],
      }));
      m.innerHTML = `Copy it now, it is not shown again: <code>${esc(r.key)}</code>`;
      el.querySelector('#key-name').value = '';
      renderKeys(el.querySelector('#org-keys'));
    } catch (e) { m.textContent = e.message; }
  };
  el.querySelector('#ing-create').onclick = async () => {
    const m = el.querySelector('#ing-msg');
    try {
      const r = await stepUp(() => post(`/api/orgs/${ORG}/ingest-tokens`, {
        name: el.querySelector('#ing-name').value, kind: el.querySelector('#ing-kind').value,
      }));
      m.innerHTML = `Copy it now, it is not shown again: <code>${esc(r.token)}</code> (send it as <code>${esc(r.header)}</code> or a Bearer).`;
      el.querySelector('#ing-name').value = '';
      renderIngestTokens(el.querySelector('#org-ingest'));
    } catch (e) { m.textContent = e.message; }
  };
  await Promise.all([
    renderMembers(el.querySelector('#org-members'), org.my_role, org.cloud),
    renderInvites(el.querySelector('#org-invites')),
    renderDomains(el.querySelector('#org-domains')),
    renderSso(el.querySelector('#org-sso'), org),
    renderPending(el.querySelector('#org-pending')),
    renderKeys(el.querySelector('#org-keys')),
    renderIngestTokens(el.querySelector('#org-ingest')),
  ]);
}

async function renderIngestTokens(box) {
  let rows = [];
  try { rows = (await get(`/api/orgs/${ORG}/ingest-tokens`)).ingest_tokens; } catch (e) { box.textContent = e.message; return; }
  const live = rows.filter(t => !t.disabled_at);
  if (!live.length) { box.innerHTML = '<p style="font-size:12px;color:var(--text-dim)">No ingest tokens.</p>'; return; }
  box.innerHTML = `<table class="data-table" style="width:100%;font-size:12px">
    <thead><tr><th>Name</th><th>Kind</th><th>Prefix</th><th>Created</th><th>Last used</th><th></th></tr></thead>
    <tbody>${live.map(t => `<tr><td>${esc(t.name)}</td><td>${esc(t.kind)}</td><td><code>${esc(t.token_prefix)}…</code></td>
      <td>${esc(t.created_at)}</td><td>${esc(t.last_used_at || 'never')}</td>
      <td><button class="btn btn-sm btn-ghost ing-del" data-id="${attr(t.id)}">Disable</button></td></tr>`).join('')}</tbody></table>`;
  box.querySelectorAll('.ing-del').forEach(b => b.onclick = async () => {
    try { await del(`/api/orgs/${ORG}/ingest-tokens/${b.dataset.id}`); renderIngestTokens(box); } catch (e) { toast.error(e.message); }
  });
}

async function renderMembers(box, myRole, cloud) {
  let rows = [];
  try { rows = (await get(`/api/orgs/${ORG}/members`)).members; } catch (e) { box.textContent = e.message; return; }
  box.innerHTML = `<table class="data-table" style="width:100%;font-size:12px">
    <thead><tr><th>Member</th><th>Org role</th><th>Workspaces</th><th>2FA</th><th>Last login</th><th></th></tr></thead>
    <tbody>${rows.map(m => `<tr data-id="${attr(m.user_id)}">
      <td><strong>${esc(m.display_name)}</strong><br><span style="color:var(--text-secondary)">${esc(m.email || '(no email)')}</span>
        ${m.has_password ? '' : ' <span style="font-size:10px;color:var(--text-dim)">no password</span>'}
        ${m.managed_by === 'idp' ? ' <span style="font-size:10px;color:var(--text-dim)" title="Roles come from the identity provider group mapping">managed by IdP</span>' : ''}</td>
      <td><select class="mem-role" ${m.managed_by === 'idp' || (m.org_role === 'owner' && myRole !== 'owner') ? 'disabled' : ''}>
        ${ORG_ROLES.map(r => `<option value="${r}" ${r === m.org_role ? 'selected' : ''} ${r === 'owner' && myRole !== 'owner' ? 'disabled' : ''}>${r}</option>`).join('')}</select></td>
      <td>${m.org_role === 'member' ? `<select class="mem-ws" ${m.managed_by === 'idp' ? 'disabled' : ''}>${m.workspace_roles['*'] ? '' : `<option value="" selected disabled>${Object.keys(m.workspace_roles).length ? 'per workspace' : 'none'}</option>`}${WS_ROLES.map(r => `<option value="${r}" ${(m.workspace_roles['*'] || '') === r ? 'selected' : ''}>${r} (all)</option>`).join('')}</select>` : '<span style="color:var(--text-dim)">all (admin)</span>'}</td>
      <td>${m.mfa_enabled ? 'on' : '<span style="color:var(--text-dim)">off</span>'}${!cloud && m.mfa_enabled && myRole === 'owner' && m.org_role !== 'owner' ? ' <button class="btn btn-sm btn-ghost mem-mfa-reset" title="Clear the second factor (lost phone); the member is emailed and signed out">Reset</button>' : ''}</td>
      <td>${esc(m.last_login_at || 'never')}</td>
      <td><button class="btn btn-sm btn-ghost mem-sessions" title="Sign out everywhere">Sign out</button>
          <button class="btn btn-sm btn-ghost mem-remove" title="Remove from organization">Remove</button></td>
    </tr>`).join('')}</tbody></table>`;
  box.querySelectorAll('tr[data-id]').forEach(tr => {
    const id = tr.dataset.id;
    tr.querySelector('.mem-role').onchange = async (e) => {
      try { await patch(`/api/orgs/${ORG}/members/${id}`, { org_role: e.target.value }); toast.success('Role updated'); renderMembers(box, myRole, cloud); }
      catch (err) { toast.error(err.message); renderMembers(box, myRole, cloud); }
    };
    tr.querySelector('.mem-ws')?.addEventListener('change', async (e) => {
      try { await patch(`/api/orgs/${ORG}/members/${id}`, { workspace_roles: { '*': e.target.value } }); toast.success('Workspace role updated'); }
      catch (err) { toast.error(err.message); }
    });
    tr.querySelector('.mem-mfa-reset')?.addEventListener('click', async () => {
      if (!confirm('Reset two-factor authentication for this member? They are signed out everywhere and must enroll again.')) return;
      try { const r = await stepUp(() => post(`/api/orgs/${ORG}/members/${id}/mfa/reset`, {})); toast.success(`2FA reset; ${r.sessions_revoked} session(s) signed out`); renderMembers(box, myRole, cloud); }
      catch (err) { toast.error(err.message); }
    });
    tr.querySelector('.mem-sessions').onclick = async () => {
      try { const r = await post(`/api/orgs/${ORG}/members/${id}/sessions/revoke`, {}); toast.success(`${r.sessions_revoked} session(s) signed out`); }
      catch (err) { toast.error(err.message); }
    };
    tr.querySelector('.mem-remove').onclick = async () => {
      if (!confirm('Remove this member? Their sessions end and their API keys are disabled.')) return;
      try { await del(`/api/orgs/${ORG}/members/${id}`); toast.success('Member removed'); renderMembers(box, myRole, cloud); }
      catch (err) { toast.error(err.message); }
    };
  });
}

async function renderInvites(box) {
  let rows = [];
  try { rows = (await get(`/api/orgs/${ORG}/invites`)).invites; } catch (e) { box.textContent = e.message; return; }
  if (!rows.length) { box.innerHTML = '<p style="font-size:12px;color:var(--text-dim)">No pending invites.</p>'; return; }
  box.innerHTML = `<table class="data-table" style="width:100%;font-size:12px">
    <thead><tr><th>Email</th><th>Role</th><th>Expires</th><th></th></tr></thead>
    <tbody>${rows.map(i => `<tr><td>${esc(i.email)}</td><td>${esc(i.org_role)} / ${esc(i.workspace_roles['*'] || 'none')}</td>
      <td>${esc(i.expires_at)}</td><td><button class="btn btn-sm btn-ghost inv-revoke" data-id="${attr(i.id)}">Revoke</button></td></tr>`).join('')}</tbody></table>`;
  box.querySelectorAll('.inv-revoke').forEach(b => b.onclick = async () => {
    try { await del(`/api/orgs/${ORG}/invites/${b.dataset.id}`); renderInvites(box); } catch (e) { toast.error(e.message); }
  });
}

async function renderDomains(box) {
  let rows = [];
  try { rows = (await get(`/api/orgs/${ORG}/domains`)).domains; } catch (e) { box.textContent = e.message; return; }
  if (!rows.length) { box.innerHTML = '<p style="font-size:12px;color:var(--text-dim)">No domains claimed.</p>'; return; }
  box.innerHTML = `<table class="data-table" style="width:100%;font-size:12px">
    <thead><tr><th>Domain</th><th>Status</th><th>TXT record</th><th></th></tr></thead>
    <tbody>${rows.map(d => `<tr data-domain="${attr(d.domain)}">
      <td><strong>${esc(d.domain)}</strong></td>
      <td>${d.verified ? `<span style="color:var(--success)">verified</span> <span style="color:var(--text-dim)">${esc(d.verified_at)}</span>` : '<span style="color:var(--warning)">unverified</span>'}</td>
      <td style="word-break:break-all">${d.verified ? '' : `<code>${esc(d.txt_name)}</code> = <code>${esc(d.verify_token)}</code>`}</td>
      <td>${d.verified ? '' : '<button class="btn btn-sm dom-verify">Verify</button>'} <button class="btn btn-sm btn-ghost dom-remove">Remove</button></td>
    </tr>`).join('')}</tbody></table>`;
  box.querySelectorAll('tr[data-domain]').forEach(tr => {
    const d = tr.dataset.domain;
    tr.querySelector('.dom-verify')?.addEventListener('click', async () => {
      try {
        const r = await post(`/api/orgs/${ORG}/domains/${encodeURIComponent(d)}/verify`, {});
        if (r.ok) { toast.success(`${d} verified`); renderDomains(box); }
        else toast.error({ txt_missing: 'TXT record not found yet. DNS can take a few minutes.', claimed_elsewhere: 'Another organization already verified this domain.' }[r.reason] || r.reason);
      } catch (e) { toast.error(e.message); }
    });
    tr.querySelector('.dom-remove').onclick = async () => {
      if (!confirm(`Remove ${d}? Addresses on it stop routing to SSO.`)) return;
      try { await del(`/api/orgs/${ORG}/domains/${encodeURIComponent(d)}`); renderDomains(box); } catch (e) { toast.error(e.message); }
    };
  });
}

async function renderSso(box, org) {
  let idp = null;
  try { idp = (await get(`/api/orgs/${ORG}/idp`)).idp; } catch (e) { box.textContent = e.message; return; }
  const v = (k, d = '') => attr(idp ? (idp[k] ?? d) : d);
  const checked = (k) => (idp && idp[k]) ? 'checked' : '';
  const isOwner = org.my_role === 'owner';
  const missing = org.sso_prerequisites_missing || [];
  const missingText = { verified_domain: 'a verified domain', enabled_idp: 'an enabled identity provider', recent_test: 'a successful test in the last 24 hours' };
  const lastTest = idp && idp.last_test ? `${idp.last_test.ok ? 'passed' : 'failed'} ${esc(idp.last_test.at)}${idp.last_test.email ? ` as ${esc(idp.last_test.email)}` : ''}${idp.last_test.groups && idp.last_test.groups.length ? ` · groups: ${esc(idp.last_test.groups.join(', '))}` : ''}${idp.last_test.matched_rule ? ` · rule: ${esc(idp.last_test.matched_rule)}` : ''}` : 'never';
  const kind = idp ? idp.kind : 'oidc';
  const origin = location.origin;
  const slug = org.slug || ORG;
  const spUrls = idp && idp.kind === 'saml' ? idp : {
    sp_entity_id: `${origin}/api/auth/saml/${slug}/metadata`, sp_acs_url: `${origin}/api/auth/saml/${slug}/acs`,
    sp_slo_url: `${origin}/api/auth/saml/${slug}/slo`, sp_metadata_url: `${origin}/api/auth/saml/${slug}/metadata`,
  };
  box.innerHTML = `
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px;max-width:760px">
      <div>${label('Protocol')}<select id="idp-kind" style="width:100%">
        <option value="oidc" ${kind === 'oidc' ? 'selected' : ''}>OpenID Connect</option>
        <option value="saml" ${kind === 'saml' ? 'selected' : ''}>SAML 2.0</option></select></div>
      <div>${label('Display name')}<input id="idp-name" type="text" value="${v('display_name', 'SSO')}" style="width:100%"></div>
    </div>
    <div id="idp-oidc" style="${kind === 'oidc' ? '' : 'display:none'}">
    <p style="font-size:12px;color:var(--text-secondary);margin:10px 0">OpenID Connect provider (Entra ID, Okta, Cloudflare Access, Google Workspace, Keycloak). Register this redirect URI at the provider:
      <code>${idp && idp.kind === 'oidc' ? esc(idp.redirect_uri) : esc(origin + '/api/auth/oidc/' + slug + '/callback')}</code>. Direct sign-in link: <code>${esc(origin)}/login/sso/${esc(slug)}</code>.</p>
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px;max-width:760px">
      <div>${label('Issuer URL')}<input id="idp-issuer" type="url" placeholder="https://login.example.com" value="${v('issuer')}" style="width:100%"></div>
      <div>${label('Client ID')}<input id="idp-client" type="text" value="${v('client_id')}" style="width:100%"></div>
      <div>${label(`Client secret ${idp && idp.client_secret_set ? '(set; leave blank to keep)' : ''}`)}<input id="idp-secret" type="password" autocomplete="new-password" style="width:100%"></div>
      <div>${label('Discovery URL (optional)')}<input id="idp-discovery" type="url" value="${v('discovery_url')}" placeholder="issuer + /.well-known/openid-configuration" style="width:100%"></div>
      <div>${label('Scopes')}<input id="idp-scopes" type="text" value="${v('scopes', 'openid email profile')}" style="width:100%"></div>
    </div>
    </div>
    <div id="idp-saml" style="${kind === 'saml' ? '' : 'display:none'}">
    <p style="font-size:12px;color:var(--text-secondary);margin:10px 0">SAML 2.0 provider (Entra ID, Okta, ADFS, OneLogin, Google Workspace). Give the provider these values, or its admin can import the SP metadata:</p>
    <table style="font-size:12px;margin-bottom:10px"><tbody>
      <tr><td style="padding:2px 10px 2px 0;color:var(--text-dim)">SP entity ID / audience</td><td><code>${esc(spUrls.sp_entity_id)}</code></td></tr>
      <tr><td style="padding:2px 10px 2px 0;color:var(--text-dim)">Reply URL (ACS)</td><td><code>${esc(spUrls.sp_acs_url)}</code></td></tr>
      <tr><td style="padding:2px 10px 2px 0;color:var(--text-dim)">Logout URL (SLO)</td><td><code>${esc(spUrls.sp_slo_url)}</code></td></tr>
      <tr><td style="padding:2px 10px 2px 0;color:var(--text-dim)">SP metadata</td><td>${idp && idp.kind === 'saml' ? `<a href="${attr(safeUrl(spUrls.sp_metadata_url))}" target="_blank" rel="noopener">${esc(spUrls.sp_metadata_url)}</a> · signing cert SHA-256 <code>${esc((idp.sp_cert_fingerprint || '').slice(0, 29))}…</code>` : 'available after the first save'}</td></tr>
      <tr><td style="padding:2px 10px 2px 0;color:var(--text-dim)">Direct sign-in link</td><td><code>${esc(origin)}/login/sso/${esc(slug)}</code></td></tr>
    </tbody></table>
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px;max-width:760px">
      <div>${label('IdP metadata URL (fetched on save)')}<input id="saml-metadata-url" type="url" value="${v('metadata_url')}" placeholder="https://login.microsoftonline.com/<tenant>/federationmetadata/2007-06/federationmetadata.xml" style="width:100%"></div>
      <div>${label('Name ID format')}<select id="saml-nameid" style="width:100%">${['unspecified', 'persistent', 'emailAddress', 'transient'].map(f => `<option value="${f}" ${(idp?.name_id_format || 'unspecified') === f ? 'selected' : ''}>${f}</option>`).join('')}</select></div>
      <div style="grid-column:1 / span 2">${label('IdP metadata XML (paste instead of a URL; applied on save)')}<textarea id="saml-metadata-xml" rows="3" style="width:100%;font-family:monospace;font-size:11px" placeholder="<EntityDescriptor ...>"></textarea></div>
      <div>${label('IdP entity ID')}<input id="saml-entity" type="text" value="${v('entity_id')}" placeholder="from metadata, or type it" style="width:100%"></div>
      <div>${label('IdP sign-on URL (HTTP-Redirect)')}<input id="saml-sso" type="url" value="${v('idp_sso_url')}" style="width:100%"></div>
      <div>${label('IdP logout URL (optional)')}<input id="saml-slo" type="url" value="${v('slo_url')}" style="width:100%"></div>
      <div>${label('Clock skew (seconds)')}<input id="saml-skew" type="number" min="0" max="3600" value="${v('clock_skew_sec', 120)}" style="width:100%"></div>
      <div style="grid-column:1 / span 2">${label(`IdP signing certificate(s) PEM ${idp && idp.kind === 'saml' && idp.x509cert_fingerprints?.length ? `(${idp.x509cert_fingerprints.length} on file; leave blank to keep)` : ''}`)}<textarea id="saml-cert" rows="3" style="width:100%;font-family:monospace;font-size:11px" placeholder="-----BEGIN CERTIFICATE-----"></textarea></div>
    </div>
    <div style="display:flex;gap:18px;flex-wrap:wrap;margin-top:10px;font-size:12px">
      <label><input type="checkbox" id="saml-want-assertion" ${idp && idp.kind === 'saml' ? (idp.want_assertions_signed ? 'checked' : '') : 'checked'}> Require signed assertions</label>
      <label><input type="checkbox" id="saml-want-response" ${checked('want_response_signed')}> Require signed responses</label>
      <label><input type="checkbox" id="saml-idp-init" ${checked('allow_idp_initiated')}> Accept IdP-initiated sign-in (portal tiles)</label>
    </div>
    </div>
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px;max-width:760px;margin-top:10px">
      <div>${label('Email claim / attribute')}<input id="idp-attr-email" type="text" value="${attr(idp?.attribute_map?.email || 'email')}" style="width:100%"></div>
      <div>${label('Groups claim / attribute')}<input id="idp-attr-groups" type="text" value="${attr(idp?.attribute_map?.groups || 'groups')}" style="width:100%"></div>
    </div>
    <div style="margin-top:10px;max-width:760px">${label('Group to role mapping (JSON list, first match wins; owner is never mapped)')}
      <textarea id="idp-rules" rows="3" style="width:100%;font-family:monospace;font-size:12px" placeholder='[{"group": "agd-admins", "org_role": "admin"}, {"group": "ops", "org_role": "member", "workspace_roles": {"*": "operator"}}]'>${esc(JSON.stringify(idp?.group_role_map || [], null, 0))}</textarea></div>
    <div style="display:flex;gap:18px;flex-wrap:wrap;margin-top:10px;font-size:12px">
      <label><input type="checkbox" id="idp-jit" ${checked('jit_provisioning')}> Create accounts and memberships automatically (JIT)</label>
      <label><input type="checkbox" id="idp-rplogout" ${checked('rp_logout')}> Sign out of the provider too (OIDC RP-initiated logout, SAML single logout)</label>
      <label><input type="checkbox" id="idp-enabled" ${checked('enabled')}> Enabled</label>
    </div>
    <div style="display:flex;gap:8px;margin-top:12px;align-items:center;flex-wrap:wrap">
      <button class="btn btn-sm" id="idp-save">Save provider</button>
      <button class="btn btn-sm" id="idp-test" ${idp ? '' : 'disabled'}>Test sign-in</button>
      ${idp && isOwner ? '<button class="btn btn-sm btn-ghost" id="idp-delete">Remove provider</button>' : ''}
      <span style="font-size:12px;color:var(--text-dim)">Last test: ${lastTest}</span>
    </div>
    <div id="idp-msg" style="font-size:12px;margin-top:8px"></div>
    <hr style="border:0;border-top:1px solid var(--border);margin:16px 0">
    <div style="display:grid;grid-template-columns:1fr 1fr 1fr;gap:10px;max-width:760px">
      <div>${label('Enforcement')}
        <select id="sso-mode" style="width:100%" ${isOwner ? '' : 'disabled'}>
          ${['off', 'optional', 'required'].map(m => `<option value="${m}" ${org.sso_mode === m ? 'selected' : ''}>${m}</option>`).join('')}
        </select></div>
      <div>${label('Session idle (minutes, blank = default)')}<input id="sso-idle" type="number" min="5" value="${org.session_idle_sec ? Math.round(org.session_idle_sec / 60) : ''}" style="width:100%" ${isOwner ? '' : 'disabled'}></div>
      <div>${label('Session maximum (hours, blank = default)')}<input id="sso-max" type="number" min="1" value="${org.session_max_sec ? Math.round(org.session_max_sec / 3600) : ''}" style="width:100%" ${isOwner ? '' : 'disabled'}></div>
    </div>
    <p style="font-size:12px;color:var(--text-secondary);margin-top:8px"><strong>off</strong>: password only. <strong>optional</strong>: password or provider. <strong>required</strong>: addresses on verified domains must use the provider${missing.length ? ` (needs ${missing.map(m => missingText[m] || m).join(', ')})` : ''}.</p>
    <label style="font-size:12px;display:block;margin-top:6px"><input type="checkbox" id="sso-breakglass" ${org.sso_breakglass_owners ? 'checked' : ''} ${isOwner ? '' : 'disabled'}> Owners keep password sign-in (break-glass). Turning this off means a provider outage locks the organization until support intervenes.</label>
    <label style="font-size:12px;display:block;margin-top:6px"><input type="checkbox" id="sso-mfa-required" ${org.mfa_required ? 'checked' : ''} ${isOwner ? '' : 'disabled'}> Require two-factor authentication for password sign-in. Members without it are held at the account page until they enroll; sessions from the identity provider satisfy it. You must be enrolled yourself first.</label>
    ${isOwner ? '<div style="margin-top:10px"><button class="btn btn-sm" id="sso-save">Save enforcement</button></div>' : '<p style="font-size:11px;color:var(--text-dim);margin-top:6px">Only owners change enforcement and session policy.</p>'}
    <div id="sso-msg" style="font-size:12px;margin-top:8px"></div>`;

  const m = box.querySelector('#idp-msg');
  const $k = (id) => box.querySelector(id);
  $k('#idp-kind').onchange = () => {
    const k = $k('#idp-kind').value;
    $k('#idp-oidc').style.display = k === 'oidc' ? '' : 'none';
    $k('#idp-saml').style.display = k === 'saml' ? '' : 'none';
  };
  $k('#idp-save').onclick = async () => {
    let rules;
    try { rules = JSON.parse($k('#idp-rules').value || '[]'); } catch { m.textContent = 'Group mapping is not valid JSON.'; return; }
    const k = $k('#idp-kind').value;
    const body = {
      kind: k, display_name: $k('#idp-name').value,
      attribute_map: { email: $k('#idp-attr-email').value, groups: $k('#idp-attr-groups').value },
      group_role_map: rules, jit_provisioning: $k('#idp-jit').checked,
      rp_logout: $k('#idp-rplogout').checked, enabled: $k('#idp-enabled').checked,
    };
    if (k === 'oidc') {
      Object.assign(body, {
        issuer: $k('#idp-issuer').value, client_id: $k('#idp-client').value,
        discovery_url: $k('#idp-discovery').value, scopes: $k('#idp-scopes').value,
      });
      const secret = $k('#idp-secret').value;
      if (secret) body.client_secret = secret;
    } else {
      Object.assign(body, {
        metadata_url: $k('#saml-metadata-url').value, metadata_xml: $k('#saml-metadata-xml').value,
        entity_id: $k('#saml-entity').value, sso_url: $k('#saml-sso').value, slo_url: $k('#saml-slo').value,
        x509cert: $k('#saml-cert').value, name_id_format: $k('#saml-nameid').value,
        clock_skew_sec: Number($k('#saml-skew').value || 120),
        want_assertions_signed: $k('#saml-want-assertion').checked,
        want_response_signed: $k('#saml-want-response').checked,
        allow_idp_initiated: $k('#saml-idp-init').checked,
      });
    }
    try {
      await stepUp(() => put(`/api/orgs/${ORG}/idp`, body));
      toast.success('Provider saved');
      renderOrganizationSso(box);
    } catch (e) { m.textContent = e.detail?.message || e.message; }
  };
  box.querySelector('#idp-test').onclick = async () => {
    m.textContent = 'Complete the sign-in in the popup window.';
    try {
      const r = await ssoPopup('test', ORG, idp.start);
      const s = r.summary || {};
      m.textContent = `Test passed as ${s.email || s.subject}${s.groups && s.groups.length ? ` with groups ${s.groups.join(', ')}` : ''}${s.matched_rule ? ` (rule: ${s.matched_rule})` : ''}.`;
      renderOrganizationSso(box);
    } catch (e) { m.textContent = `Test failed: ${e.message}`; }
  };
  box.querySelector('#idp-delete')?.addEventListener('click', async () => {
    if (!confirm('Remove the identity provider? Members who only sign in through it lose access.')) return;
    try { await stepUp(() => del(`/api/orgs/${ORG}/idp`)); renderOrganizationSso(box); } catch (e) { toast.error(e.message); }
  });
  box.querySelector('#sso-save')?.addEventListener('click', async () => {
    const sm = box.querySelector('#sso-msg');
    const modeSel = box.querySelector('#sso-mode').value;
    const idle = box.querySelector('#sso-idle').value, max = box.querySelector('#sso-max').value;
    const body = {
      sso_breakglass_owners: box.querySelector('#sso-breakglass').checked,
      session_idle_sec: idle === '' ? 0 : Math.round(Number(idle) * 60),
      session_max_sec: max === '' ? 0 : Math.round(Number(max) * 3600),
    };
    const mfaReq = box.querySelector('#sso-mfa-required').checked;
    if (mfaReq !== !!org.mfa_required) body.mfa_required = mfaReq;
    if (modeSel !== org.sso_mode) {
      body.sso_mode = modeSel;
      if (modeSel === 'required') {
        if (!confirm('Require SSO? Addresses on your verified domains can no longer sign in with a password (owners excepted while break-glass is on).')) return;
        body.confirm = true;
      }
    }
    try {
      await stepUp(() => patch(`/api/orgs/${ORG}`, body));
      toast.success('Enforcement saved');
      renderOrganizationSso(box);
    } catch (e) {
      const d = e.detail;
      sm.textContent = (d && d.detail === 'sso_prerequisites' ? `Cannot require SSO yet: needs ${d.missing.map(x => missingText[x] || x).join(', ')}.`
        : (e.message === 'enroll_first' ? 'Turn on two-factor authentication for your own account (Settings › Account) before requiring it.' : e.message));
    }
  });
}

async function renderOrganizationSso(box) {
  try { renderSso(box, await get(`/api/orgs/${ORG}`)); } catch (e) { toast.error(e.message); }
}

async function renderPending(box) {
  let rows = [];
  try { rows = (await get(`/api/orgs/${ORG}/sso/pending`)).pending; } catch (e) { box.textContent = e.message; return; }
  if (!rows.length) { box.innerHTML = '<p style="font-size:12px;color:var(--text-dim)">Nothing pending.</p>'; return; }
  box.innerHTML = `<table class="data-table" style="width:100%;font-size:12px">
    <thead><tr><th>Email</th><th>Name</th><th>Groups</th><th>Attempts</th><th>Last seen</th><th></th></tr></thead>
    <tbody>${rows.map(p => `<tr><td>${esc(p.email)}</td><td>${esc(p.display_name)}</td><td>${esc(p.groups.join(', '))}</td>
      <td>${p.attempts}</td><td>${esc(p.last_seen_at)}</td>
      <td><button class="btn btn-sm btn-ghost pend-dismiss" data-email="${attr(p.email)}">Dismiss</button></td></tr>`).join('')}</tbody></table>`;
  box.querySelectorAll('.pend-dismiss').forEach(b => b.onclick = async () => {
    try { await del(`/api/orgs/${ORG}/sso/pending/${encodeURIComponent(b.dataset.email)}`); renderPending(box); } catch (e) { toast.error(e.message); }
  });
}

async function renderKeys(box) {
  let rows = [];
  try { rows = (await get(`/api/orgs/${ORG}/api-keys`)).api_keys; } catch (e) { box.textContent = e.message; return; }
  if (!rows.length) { box.innerHTML = '<p style="font-size:12px;color:var(--text-dim)">No API keys.</p>'; return; }
  box.innerHTML = `<table class="data-table" style="width:100%;font-size:12px">
    <thead><tr><th>Name</th><th>Prefix</th><th>Scopes</th><th>Created</th><th>Last used</th><th></th></tr></thead>
    <tbody>${rows.map(k => `<tr><td>${esc(k.name)}</td><td><code>${esc(k.key_prefix)}…</code></td><td>${esc(k.scopes.join(', '))}</td>
      <td>${esc(k.created_at)}</td><td>${esc(k.last_used_at || 'never')}</td>
      <td><button class="btn btn-sm btn-ghost key-del" data-id="${attr(k.id)}">Disable</button></td></tr>`).join('')}</tbody></table>`;
  box.querySelectorAll('.key-del').forEach(b => b.onclick = async () => {
    try { await del(`/api/orgs/${ORG}/api-keys/${b.dataset.id}`); renderKeys(box); } catch (e) { toast.error(e.message); }
  });
}
