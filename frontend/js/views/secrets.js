/**
 * Secrets view — tabbed interface for the local encrypted store and Infisical.
 *
 * Local Store tab: AgeniusDesk's own Fernet-encrypted secrets.json.
 *   Reference secrets as $NAME (or $NAME.field for compound) in API key fields.
 *   Supports n8n credential mirroring and per-instance scope gating.
 *
 * Infisical tab: direct CRUD against the self-hosted Infisical vault.
 *   Requires INFISICAL_TOKEN + INFISICAL_PROJECT_ID in .env.
 *   Supports add, edit, rotate (generates new random token), and delete.
 */

import { apiFetch, del, get, patch, post, put } from '../api.js';
import * as toast from '../components/toast.js';
import { esc, attr, jsStr } from '../lib/html.js';
import { invalidateRefsCache } from '../components/secretfield.js';

// ── Local store state ─────────────────────────────────────────────────────────
let _instances = [];
let _typesByInstance = {};
let _mirrorsByInstance = {};
let _templates = {};

// ── Infisical state ───────────────────────────────────────────────────────────
let _infInstances = null;
let _infStatus = null;
let _infEnv = '';
let _infPath = '';

// ── Agent Vault state ─────────────────────────────────────────────────────────
let _vaultToken = null;
let _vaultId = null;
let _vaultTabLoaded = false;

// ── Tab style helpers ─────────────────────────────────────────────────────────
const TAB_ACTIVE = 'background:var(--bg-input);color:var(--text-primary);border-bottom:2px solid var(--accent)';
const TAB_IDLE   = 'background:transparent;color:var(--text-secondary);border-bottom:2px solid transparent';

// ═════════════════════════════════════════════════════════════════════════════
// render()
// ═════════════════════════════════════════════════════════════════════════════

export async function render(container) {
  container.innerHTML = `
    <div class="section-header">
      <h2 class="section-title">Secrets</h2>
      <p style="font-size:12px;color:var(--text-secondary);margin-top:4px">
        Manage credentials in the local encrypted store or directly in Infisical.
      </p>
    </div>

    <div style="display:flex;gap:0;border-bottom:1px solid var(--border-dim);margin-bottom:20px">
      <button class="secrets-tab" data-tab="local"
              style="padding:8px 18px;border:none;cursor:pointer;font-size:13px;transition:color .15s;${TAB_ACTIVE}">
        Local Store
      </button>
      <button class="secrets-tab" data-tab="infisical"
              style="padding:8px 18px;border:none;cursor:pointer;font-size:13px;transition:color .15s;${TAB_IDLE}">
        Infisical
      </button>
      <button class="secrets-tab" data-tab="vault"
              style="padding:8px 18px;border:none;cursor:pointer;font-size:13px;transition:color .15s;${TAB_IDLE}">
        Agent Vault
      </button>
    </div>

    <!-- ── Local Store tab ─────────────────────────────────────────────────── -->
    <div id="tab-local">
      <div class="grid-2">
        <div class="card">
          <div class="card-header">
            <span class="card-title">Stored secrets</span>
            <!-- TODO F2 impl: cross-tab action menu (visual stub only).
                 Spec: docs/specs/f-secrets-architecture.md §4.
                 Each row will get this kebab; values stay encrypted, only metadata moves.
            -->
          </div>
          <p style="font-size:12px;color:var(--text-secondary);margin-bottom:12px">
            Encrypted at rest. Reference as <code>$NAME</code> or <code>$NAME.field</code> in API key fields.
          </p>
          <div id="secrets-list"><div class="spinner"></div></div>
        </div>

        <div class="card">
          <div class="card-header">
            <span class="card-title">Add secret</span>
          </div>
          <form id="add-secret-form">
            <label>
              Name
              <input type="text" id="secret-name" placeholder="e.g. N8N_PROD_KEY" required
                     pattern="[A-Za-z_][A-Za-z0-9_]*" title="Letters, numbers, underscores. No spaces.">
              <small>Becomes <code>$NAME</code>. Compound fields addressable as <code>$NAME.fieldName</code>.</small>
            </label>
            <label>
              Type
              <select id="secret-type" style="background:var(--bg-input);border:1px solid var(--border-control);border-radius:var(--radius);padding:6px 8px;color:var(--text-primary)">
                <option value="api_key">API Key / Token</option>
              </select>
              <small id="secret-type-hint" style="color:var(--text-dim)"></small>
            </label>
            <div id="secret-fields"></div>
            <button type="submit" class="btn btn-primary">Save secret</button>
          </form>
        </div>
      </div>
    </div>

    <!-- ── Agent Vault tab ───────────────────────────────────────────────── -->
    <div id="tab-vault" hidden>
      <div id="vault-root">
        <div style="display:flex;align-items:center;gap:10px;margin-bottom:16px">
          <div>
            <div style="font-size:15px;font-weight:500">Agent Vault</div>
            <div style="font-size:11px;color:var(--text-dim)">Encrypted credential broker for Python agents</div>
          </div>
          <span id="vault-status-badge" style="margin-left:auto;font-size:10px;padding:3px 9px;border-radius:10px;font-weight:500;background:var(--info-glow);color:var(--text-secondary)">Checking…</span>
        </div>
        <div id="vault-body"><div style="color:var(--text-dim);font-size:12px">Loading…</div></div>
      </div>
    </div>

    <!-- ── Infisical tab ───────────────────────────────────────────────────── -->
    <div id="tab-infisical" hidden>
      <div id="inf-status-bar" style="margin-bottom:12px"></div>

      <div id="inf-controls" style="display:none;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:16px">
        <input id="inf-env-input" placeholder="env (prod)"
               style="width:110px;background:var(--bg-input);border:1px solid var(--border-control);border-radius:var(--radius);padding:5px 8px;color:var(--text-primary);font-size:12px">
        <div id="inf-breadcrumb" style="display:flex;align-items:center;gap:4px;flex-wrap:wrap;font-size:12px;font-family:var(--font-mono);flex:1;min-width:200px"></div>
        <button id="inf-refresh" class="btn btn-sm btn-ghost">Refresh</button>
      </div>

      <div id="inf-main" hidden class="grid-2">
        <div class="card">
          <div class="card-header">
            <span class="card-title">Vault contents</span>
            <span id="inf-count" style="font-size:11px;color:var(--text-dim);margin-left:10px;margin-right:auto"></span>
            <!-- TODO F2 impl: per-row "Copy to Local Store" / "Mirror to Agent Vault" kebab.
                 Spec: docs/specs/f-secrets-architecture.md §4. Visual stub only.
            -->
          </div>
          <div id="inf-folders"></div>
          <div id="inf-list"><div class="spinner"></div></div>
        </div>

        <div class="card">
          <div class="card-header">
            <span class="card-title">Add to Vault</span>
            <span style="font-size:11px;color:var(--text-dim)">Adding to <code id="inf-add-target" style="color:var(--text-secondary);font-family:var(--font-mono)">/</code></span>
          </div>
          <form id="inf-add-form">
            <label>
              Name
              <input id="inf-add-name" placeholder="GOOGLE_CLIENT_ID" required
                     pattern="[A-Za-z_][A-Za-z0-9_]*" title="Letters, numbers, underscores. No spaces."
                     style="text-transform:uppercase;font-family:var(--font-mono)">
              <small>Uppercased automatically.</small>
            </label>
            <label>
              Value
              <input type="password" id="inf-add-value" placeholder="Paste secret value" required>
            </label>
            <label>
              Comment <span style="color:var(--text-dim);font-size:11px">(optional)</span>
              <input id="inf-add-comment" placeholder="What this is used for">
            </label>
            <button type="submit" class="btn btn-primary">Add to Infisical</button>
          </form>
        </div>
      </div>
    </div>
  `;

  // ── Tab switching ──────────────────────────────────────────────────────────
  container.querySelectorAll('.secrets-tab').forEach((btn) => {
    btn.addEventListener('click', () => {
      container.querySelectorAll('.secrets-tab').forEach((b) => (b.style.cssText = `padding:8px 18px;border:none;cursor:pointer;font-size:13px;transition:color .15s;${TAB_IDLE}`));
      btn.style.cssText = `padding:8px 18px;border:none;cursor:pointer;font-size:13px;transition:color .15s;${TAB_ACTIVE}`;
      const tab = btn.dataset.tab;
      document.getElementById('tab-local').hidden = tab !== 'local';
      document.getElementById('tab-infisical').hidden = tab !== 'infisical';
      document.getElementById('tab-vault').hidden = tab !== 'vault';
      if (tab === 'infisical' && !_infStatus) loadInfisical();
      if (tab === 'vault' && !_vaultTabLoaded) { _vaultTabLoaded = true; _vaultRefresh(); }
    });
  });

  // Wire Infisical add form unconditionally so it never does a native form POST.
  document.getElementById('inf-add-form')?.addEventListener('submit', handleInfisicalAdd);

  // ── Local store init ───────────────────────────────────────────────────────
  try {
    const data = await get('/api/admin/secret-templates');
    _templates = data.templates || {};
  } catch {
    _templates = {};
  }
  populateTypePicker();
  renderTypeFields('api_key');
  document.getElementById('secret-type').addEventListener('change', (e) => renderTypeFields(e.target.value));
  document.getElementById('add-secret-form').addEventListener('submit', handleSubmit);
  loadSecrets();
}


// ═════════════════════════════════════════════════════════════════════════════
// LOCAL STORE
// ═════════════════════════════════════════════════════════════════════════════

function populateTypePicker() {
  const sel = document.getElementById('secret-type');
  if (!sel) return;
  const preferredOrder = ['api_key', 'oauth2_client', 'connectwise_manage', 'aws', 'azure_ad', 'custom'];
  const keys = Object.keys(_templates);
  keys.sort((a, b) => {
    const ai = preferredOrder.indexOf(a);
    const bi = preferredOrder.indexOf(b);
    if (ai === -1 && bi === -1) return a.localeCompare(b);
    if (ai === -1) return 1;
    if (bi === -1) return -1;
    return ai - bi;
  });
  sel.innerHTML = keys.map(k => `<option value="${attr(k)}">${esc(_templates[k].label || k)}</option>`).join('')
    || '<option value="api_key">API Key / Token</option>';
}

function renderTypeFields(type) {
  const host = document.getElementById('secret-fields');
  const hint = document.getElementById('secret-type-hint');
  if (!host) return;
  const tpl = _templates[type];
  hint.textContent = tpl && tpl.description ? tpl.description : '';

  if (!tpl || type === 'api_key') {
    host.innerHTML = `
      <label>
        Value
        <input type="password" id="sf-value" class="secret-field-input" data-field="value"
               placeholder="Paste your API key or token" required>
      </label>
    `;
    return;
  }

  if (type === 'custom') {
    host.innerHTML = `
      <div style="display:flex;flex-direction:column;gap:6px" id="custom-field-rows"></div>
      <button type="button" id="custom-field-add" class="btn btn-sm btn-ghost" style="margin-top:6px">+ Add field</button>
    `;
    const addRow = () => {
      const row = document.createElement('div');
      row.style.cssText = 'display:grid;grid-template-columns:1fr 2fr auto;gap:6px;align-items:center';
      row.innerHTML = `
        <input type="text" class="custom-field-name" placeholder="field name"
               style="background:var(--bg-input);border:1px solid var(--border-control);border-radius:var(--radius);padding:4px 6px;color:var(--text-primary);font-size:12px">
        <input type="password" class="custom-field-value" placeholder="value"
               style="background:var(--bg-input);border:1px solid var(--border-control);border-radius:var(--radius);padding:4px 6px;color:var(--text-primary);font-size:12px">
        <button type="button" class="btn btn-sm btn-ghost custom-field-remove" aria-label="Remove field">&times;</button>
      `;
      row.querySelector('.custom-field-remove').addEventListener('click', () => row.remove());
      document.getElementById('custom-field-rows').appendChild(row);
    };
    document.getElementById('custom-field-add').addEventListener('click', addRow);
    addRow();
    return;
  }

  const fields = tpl.fields || [];
  host.innerHTML = fields.map(f => {
    const input_type = f.secret ? 'password' : 'text';
    const required = f.secret ? 'required' : '';
    const def = f.default != null ? attr(f.default) : '';
    const secretBadge = f.secret
      ? '<span style="font-size:10px;color:var(--text-dim);margin-left:6px">encrypted</span>'
      : '';
    return `
      <label>
        ${esc(f.label || f.name)} ${secretBadge}
        <input type="${input_type}" class="secret-field-input" data-field="${attr(f.name)}"
               placeholder="${attr(f.label || f.name)}" value="${def}" ${required}>
      </label>
    `;
  }).join('');
}

async function handleSubmit(e) {
  e.preventDefault();
  const name = document.getElementById('secret-name').value.trim().toUpperCase().replace(/[^A-Z0-9_]/g, '_');
  const type = document.getElementById('secret-type').value;

  let payload;
  if (type === 'api_key') {
    const value = (document.querySelector('.secret-field-input[data-field="value"]')?.value || '').trim();
    if (!value) { toast.error('Value is required'); return; }
    payload = { name, value };
  } else if (type === 'custom') {
    const rows = document.querySelectorAll('#custom-field-rows > div');
    const fields = {};
    rows.forEach((row) => {
      const key = (row.querySelector('.custom-field-name')?.value || '').trim();
      const val = row.querySelector('.custom-field-value')?.value || '';
      if (key && val) fields[key] = val;
    });
    if (!Object.keys(fields).length) { toast.error('Add at least one field'); return; }
    payload = { name, type: 'custom', fields };
  } else {
    const inputs = document.querySelectorAll('.secret-field-input');
    const fields = {};
    inputs.forEach((inp) => {
      const k = inp.dataset.field;
      const v = inp.value;
      if (k && v !== '') fields[k] = v;
    });
    if (!Object.keys(fields).length) { toast.error('Fill at least one field'); return; }
    payload = { name, type, fields };
  }

  try {
    await post('/api/admin/secrets', payload);
    invalidateRefsCache();
    toast.success(`Secret "$${name}" saved.`);
    document.getElementById('add-secret-form').reset();
    document.getElementById('secret-type').value = 'api_key';
    renderTypeFields('api_key');
    loadSecrets();
  } catch (err) {
    toast.error(err.message);
  }
}

async function loadSecrets() {
  const el = document.getElementById('secrets-list');
  if (!el) return;
  try {
    const [secretsData, instancesData] = await Promise.all([
      get('/api/admin/secrets'),
      get('/api/n8n/instances').catch(() => ({ instances: [] })),
    ]);
    const secrets = secretsData.secrets || [];
    _instances = instancesData.instances || [];

    _typesByInstance = {};
    _mirrorsByInstance = {};
    await Promise.all(_instances.map(async (inst) => {
      const [typesRes, mapRes] = await Promise.all([
        get(`/api/n8n-credentials/${inst.id}/mappings`).catch(() => ({ types: [] })),
        get(`/api/n8n-credentials/${inst.id}/mapped`).catch(() => ({ mirrors: {} })),
      ]);
      _typesByInstance[inst.id] = typesRes.types || [];
      _mirrorsByInstance[inst.id] = mapRes.mirrors || {};
    }));

    if (!secrets.length) {
      el.innerHTML = '<div class="empty-state"><p>No secrets stored yet. Add one to get started.</p></div>';
      return;
    }

    el.innerHTML = secrets.map(s => renderSecretRow(s)).join('');
    wireRowHandlers(el);
    wireSyncHandlers(el);
  } catch {
    el.innerHTML = '<div class="empty-state"><p>Could not load secrets</p></div>';
  }
}

function renderSecretRow(s) {
  const canSync = _instances.some(inst => (_typesByInstance[inst.id] || []).length > 0);
  const isCompound = s.kind === 'compound';
  const typeBadge = isCompound
    ? `<span class="secret-type-badge" style="font-size:10px;padding:2px 6px;border-radius:var(--radius);background:var(--bg-input);color:var(--text-dim);font-family:var(--font-mono)">${esc(s.type_label || s.type || 'compound')}</span>`
    : '';
  const hintLine = isCompound
    ? `<span style="font-size:11px;color:var(--text-dim)">${(s.fields || []).length} fields</span>`
    : `<span style="font-size:11px;color:var(--text-dim);font-family:var(--font-mono)">${esc(s.hint || '')}</span>`;
  const expandBtn = isCompound
    ? `<button class="btn btn-sm btn-ghost secret-expand-toggle" data-name="${attr(s.name)}" title="Show fields">▾</button>`
    : '';
  // Scope editor UI is hidden pre-beta: scopes are only consulted by the n8n
  // credential mirror in `n8n_credentials/router.py`, not by general secret
  // resolution in `_resolve_secret_ref`. Surfacing an editor here over-promises
  // a security boundary the resolver does not enforce. See code-review-2026-04-23
  // (P0-2). Backend PUT /secrets/{name}/scope stays available for the mirror.
  const scopeRow = '';

  return `
    <div class="secret-block" data-secret="${attr(s.name)}">
      <div class="secret-line">
        <code class="secret-line-name" title="$${attr(s.name)}">$${esc(s.name)}</code>
        <span class="secret-line-meta">${typeBadge}${hintLine}</span>
        <div class="secret-line-actions">
        ${expandBtn}
        <button class="btn btn-sm btn-ghost" onclick="window.__copyRef('${jsStr(s.name)}', this)" title="Copy $${attr(s.name)} to clipboard">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 01-2-2V4a2 2 0 012-2h9a2 2 0 012 2v1"/></svg>
          Copy
        </button>
        <button class="btn btn-sm btn-ghost" onclick="window._mirrorToVault('${jsStr(s.name)}','local')" title="Mirror to Agent Vault">Mirror to Vault</button>
        ${canSync ? `<button class="btn btn-sm btn-ghost secret-sync-toggle" data-name="${attr(s.name)}" title="Mirror this secret into an n8n instance as a typed credential">Sync to n8n</button>` : ''}
        <button class="btn btn-sm btn-ghost btn-danger" onclick="window.__deleteSecretStandalone('${jsStr(s.name)}')">Remove</button>
        </div>
      </div>
      ${scopeRow}
      ${isCompound ? renderCompoundFields(s) : ''}
      ${canSync ? renderSyncPanel(s) : ''}
    </div>
  `;
}

function renderScopeEditor(s) {
  const allowed = Array.isArray(s.allowed_instances) ? s.allowed_instances : [];
  const appliesAll = allowed.length === 0;
  const chips = appliesAll
    ? `<span class="scope-pill-all" style="font-size:10px;padding:2px 6px;border-radius:var(--radius);background:var(--bg-input);color:var(--text-dim)">All instances</span>`
    : allowed.map((id) => {
        const inst = _instances.find((i) => i.id === id);
        const label = inst ? inst.name || inst.id : id;
        return `
          <span class="scope-chip" data-instance="${attr(id)}" style="display:inline-flex;align-items:center;gap:4px;font-size:10px;padding:2px 6px;border-radius:var(--radius);background:var(--bg-input);color:var(--text-primary)">
            ${esc(label)}
            <button class="scope-chip-remove" data-secret="${attr(s.name)}" data-instance="${attr(id)}" aria-label="Remove"
                    style="background:none;border:none;color:var(--text-dim);cursor:pointer;padding:0;font-size:12px;line-height:1">×</button>
          </span>
        `;
      }).join('');
  const available = _instances.filter((inst) => !allowed.includes(inst.id));
  const addMenu = available.length
    ? `<select class="scope-chip-add" data-secret="${attr(s.name)}" style="background:var(--bg-input);border:1px solid var(--border-control);border-radius:var(--radius);padding:2px 6px;color:var(--text-dim);font-size:11px">
        <option value="">+ Add instance</option>
        ${available.map((inst) => `<option value="${attr(inst.id)}">${esc(inst.name || inst.id)}</option>`).join('')}
      </select>`
    : '';
  return `
    <div class="secret-scope" data-secret="${attr(s.name)}" style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;padding:4px 0 8px 0;font-size:11px">
      <span style="color:var(--text-dim);margin-right:4px">Applies to:</span>
      ${chips}
      ${addMenu}
    </div>
  `;
}

function renderCompoundFields(s) {
  const rows = (s.fields || []).map(f => `
    <div style="display:grid;grid-template-columns:minmax(120px,200px) minmax(100px,180px) auto 1fr;gap:8px;padding:4px 0;align-items:center;font-size:12px">
      <code style="font-size:12px;color:var(--text-secondary)">$${esc(s.name)}.${esc(f.name)}</code>
      <span style="font-size:11px;color:var(--text-dim)">${esc(f.label || f.name)}</span>
      <span style="font-size:11px;color:var(--text-dim);font-family:var(--font-mono)">${esc(f.hint || '')}</span>
      <button class="btn btn-sm btn-ghost secret-field-copy" data-ref="$${attr(s.name)}.${attr(f.name)}" title="Copy $${attr(s.name)}.${attr(f.name)}">Copy</button>
    </div>
  `).join('');
  return `
    <div class="secret-fields-panel" data-name="${attr(s.name)}" hidden style="padding:8px 12px;background:var(--bg-void);border:1px solid var(--border-dim);border-radius:var(--radius);margin:0 0 8px">
      <div style="font-size:11px;color:var(--text-dim);margin-bottom:6px">Reference individual fields with <code>$${esc(s.name)}.fieldName</code>.</div>
      ${rows}
    </div>
  `;
}

function wireRowHandlers(root) {
  root.querySelectorAll('.secret-expand-toggle').forEach((btn) => {
    btn.addEventListener('click', () => {
      const name = btn.dataset.name;
      const panel = root.querySelector(`.secret-fields-panel[data-name="${CSS.escape(name)}"]`);
      if (!panel) return;
      panel.hidden = !panel.hidden;
      btn.textContent = panel.hidden ? '▾' : '▴';
    });
  });
  root.querySelectorAll('.secret-field-copy').forEach((btn) => {
    btn.addEventListener('click', () => {
      const ref = btn.dataset.ref || '';
      if (!ref) return;
      navigator.clipboard.writeText(ref).then(() => {
        const original = btn.textContent;
        btn.textContent = 'Copied';
        setTimeout(() => { btn.textContent = original; }, 1200);
      });
    });
  });
  root.querySelectorAll('.scope-chip-remove').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const name = btn.dataset.secret;
      const instId = btn.dataset.instance;
      const current = await fetchScope(name);
      await updateScope(name, current.filter((id) => id !== instId));
      loadSecrets();
    });
  });
  root.querySelectorAll('.scope-chip-add').forEach((sel) => {
    sel.addEventListener('change', async () => {
      const name = sel.dataset.secret;
      const instId = sel.value;
      if (!instId) return;
      const current = await fetchScope(name);
      if (!current.includes(instId)) current.push(instId);
      await updateScope(name, current);
      loadSecrets();
    });
  });
}

async function fetchScope(name) {
  try {
    const r = await get(`/api/admin/secrets/${encodeURIComponent(name)}/scope`);
    return Array.isArray(r.allowed_instances) ? r.allowed_instances : [];
  } catch { return []; }
}

async function updateScope(name, allowed) {
  try {
    await put(`/api/admin/secrets/${encodeURIComponent(name)}/scope`, { allowed_instances: allowed });
  } catch (err) {
    toast.error(err.message || 'Failed to update scope');
  }
}

function renderSyncPanel(s) {
  const secretName = typeof s === 'string' ? s : s.name;
  const allowed = (s && Array.isArray(s.allowed_instances)) ? s.allowed_instances : [];
  const scopedInstances = allowed.length ? _instances.filter((inst) => allowed.includes(inst.id)) : _instances;
  if (!scopedInstances.length) {
    return `
      <div class="secret-sync-panel" data-name="${attr(secretName)}" hidden style="padding:10px 12px;background:var(--bg-void);border:1px solid var(--border-dim);border-radius:var(--radius);margin:0 0 8px">
        <div style="font-size:11px;color:var(--text-dim)">No instances in this secret's scope. Add one via "Applies to" above to enable mirroring.</div>
      </div>
    `;
  }
  const rows = scopedInstances.map((inst) => {
    const types = _typesByInstance[inst.id] || [];
    const mirrored = (_mirrorsByInstance[inst.id] || {})[secretName] || null;
    const detected = mirrored?.credential_type || detectTypeIn(secretName, types);
    // Template rollouts into n8n projects create the credential in each project (key "<secret>@<project>").
    const inProjects = Object.values(_mirrorsByInstance[inst.id] || {})
      .filter(m => m && m.project_id && m.secret_name === secretName);
    const projectNote = inProjects.length
      ? ` <span style="color:var(--text-dim);font-size:11px" title="${attr(inProjects.map(m => `${m.credential_name || m.credential_id} (project ${m.project_id})`).join(', '))}">· also in ${inProjects.length} project${inProjects.length === 1 ? '' : 's'}, from template rollouts</span>`
      : '';
    const statusLine = (mirrored
      ? `<span style="color:var(--success);font-size:11px">Mirrored${(mirrored.credential_name || mirrored.credential_id) ? `: ${esc(mirrored.credential_name || mirrored.credential_id)}` : ''}</span>`
      : `<span style="color:var(--text-dim);font-size:11px">Not mirrored</span>`) + projectNote;
    return `
      <div class="secret-sync-row" data-instance="${attr(inst.id)}" data-secret="${attr(secretName)}"
           style="display:grid;grid-template-columns:minmax(120px,1fr) minmax(140px,1fr) 90px 1fr 80px;gap:8px;padding:6px 0;align-items:center;font-size:12px">
        <span style="font-family:var(--font-mono);color:var(--text-secondary);font-size:12px">${esc(inst.name || inst.id)}</span>
        <select class="secret-sync-type" style="background:var(--bg-input);border:1px solid var(--border-control);border-radius:var(--radius);padding:4px 8px;color:var(--text-primary);font-size:11px">
          <option value="">(pick type)</option>
          ${types.map(t => `<option value="${attr(t.type)}" ${t.type === detected ? 'selected' : ''}>${esc(t.display_name)}</option>`).join('')}
        </select>
        <button class="btn btn-sm secret-sync-btn" style="font-size:11px;padding:4px 8px">${mirrored ? 'Re-mirror' : 'Mirror'}</button>
        <span class="secret-sync-status">${statusLine}</span>
        ${mirrored ? `<button class="btn btn-sm btn-ghost btn-danger secret-unlink-btn" style="font-size:11px;padding:4px 8px" title="Delete the mirrored credential in n8n and forget the mapping">Unlink</button>` : `<span></span>`}
      </div>
    `;
  }).join('');
  return `
    <div class="secret-sync-panel" data-name="${attr(secretName)}" hidden style="padding:10px 12px;background:var(--bg-void);border:1px solid var(--border-dim);border-radius:var(--radius);margin:0 0 8px">
      <div style="font-size:11px;color:var(--text-dim);margin-bottom:6px">Mirror <code>$${esc(secretName)}</code> into n8n as a typed credential. Pick the credential type per instance.</div>
      ${rows}
    </div>
  `;
}

function detectTypeIn(secretName, types) {
  const upper = (secretName || '').toUpperCase();
  for (const t of types) {
    for (const p of (t.name_patterns || [])) {
      if (upper.includes(p.toUpperCase())) return t.type;
    }
  }
  return '';
}

function wireSyncHandlers(root) {
  root.querySelectorAll('.secret-sync-toggle').forEach((btn) => {
    btn.addEventListener('click', () => {
      const name = btn.dataset.name;
      const panel = root.querySelector(`.secret-sync-panel[data-name="${CSS.escape(name)}"]`);
      if (!panel) return;
      panel.hidden = !panel.hidden;
      btn.textContent = panel.hidden ? 'Sync to n8n' : 'Close';
    });
  });

  root.querySelectorAll('.secret-sync-btn').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const row = btn.closest('.secret-sync-row');
      const instanceId = row.dataset.instance;
      const secretName = row.dataset.secret;
      const typeSel = row.querySelector('.secret-sync-type');
      const statusEl = row.querySelector('.secret-sync-status');
      const credType = typeSel.value;
      if (!credType) {
        statusEl.innerHTML = `<span style="color:var(--warning);font-size:11px">Pick a credential type first</span>`;
        return;
      }
      btn.disabled = true;
      const prevLabel = btn.textContent;
      btn.textContent = 'Mirroring…';
      statusEl.innerHTML = `<span style="color:var(--text-dim);font-size:11px">Working…</span>`;
      try {
        const r = await post(`/api/n8n-credentials/${instanceId}/mirror`, {
          items: [{ secret_name: secretName, credential_type: credType, skip: false }],
        });
        const result = (r.results || [])[0] || { status: 'error', error: 'No result' };
        if (result.status === 'ok') {
          statusEl.innerHTML = `<span style="color:var(--success);font-size:11px">Mirrored${(result.credential_name || result.credential_id) ? `: ${esc(result.credential_name || result.credential_id)}` : ''}</span>`;
          btn.textContent = 'Re-mirror';
          _mirrorsByInstance[instanceId] = _mirrorsByInstance[instanceId] || {};
          _mirrorsByInstance[instanceId][secretName] = {
            credential_id: result.credential_id,
            credential_name: result.credential_name,
            credential_type: result.credential_type,
          };
          if (!row.querySelector('.secret-unlink-btn')) {
            const placeholder = row.lastElementChild;
            if (placeholder && placeholder.tagName === 'SPAN') {
              const unlink = document.createElement('button');
              unlink.className = 'btn btn-sm btn-ghost btn-danger secret-unlink-btn';
              unlink.style.cssText = 'font-size:11px;padding:4px 8px';
              unlink.title = 'Delete the mirrored credential in n8n and forget the mapping';
              unlink.textContent = 'Unlink';
              unlink.addEventListener('click', () => handleUnlink(row));
              placeholder.replaceWith(unlink);
            }
          }
        } else {
          const err = (result.error || 'failed').toString().slice(0, 200);
          statusEl.innerHTML = `<span style="color:var(--error);font-size:11px">Failed: ${esc(err)}</span>`;
          btn.textContent = prevLabel;
        }
      } catch (e) {
        statusEl.innerHTML = `<span style="color:var(--error);font-size:11px">Failed: ${esc(e.message)}</span>`;
        btn.textContent = prevLabel;
      } finally {
        btn.disabled = false;
      }
    });
  });

  root.querySelectorAll('.secret-unlink-btn').forEach((btn) => {
    btn.addEventListener('click', () => handleUnlink(btn.closest('.secret-sync-row')));
  });
}

async function handleUnlink(row) {
  const instanceId = row.dataset.instance;
  const secretName = row.dataset.secret;
  const statusEl = row.querySelector('.secret-sync-status');
  const mirrored = (_mirrorsByInstance[instanceId] || {})[secretName];
  if (!mirrored) return;
  if (!confirm(`Delete the n8n credential mirrored from $${secretName} on this instance?`)) return;
  try {
    const r = await del(`/api/n8n-credentials/${instanceId}/${secretName}`);
    delete _mirrorsByInstance[instanceId][secretName];
    statusEl.innerHTML = `<span style="color:var(--text-dim);font-size:11px">Not mirrored</span>`;
    const btn = row.querySelector('.secret-sync-btn');
    if (btn) btn.textContent = 'Mirror';
    const unlinkBtn = row.querySelector('.secret-unlink-btn');
    if (unlinkBtn) unlinkBtn.replaceWith(document.createElement('span'));
    if (r && r.n8n_error) {
      toast.error(`Mapping cleared. n8n delete failed: ${r.n8n_error.slice(0, 120)}`);
    } else {
      toast.success('Unlinked');
    }
  } catch (e) {
    statusEl.innerHTML = `<span style="color:var(--error);font-size:11px">Unlink failed: ${esc(e.message)}</span>`;
  }
}

window.__deleteSecretStandalone = async (name) => {
  if (!confirm(`Delete secret "$${name}"? Anything using it will stop working.`)) return;
  try {
    await del(`/api/admin/secrets/${name}`);
    invalidateRefsCache();
    toast.success(`Deleted "$${name}"`);
    loadSecrets();
  } catch (err) {
    toast.error(err.message);
  }
};

if (typeof window.__copyRef !== 'function') {
  window.__copyRef = (name, btn) => {
    navigator.clipboard.writeText(`$${name}`).then(() => {
      const original = btn.innerHTML;
      btn.innerHTML = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="var(--success)" stroke-width="2"><polyline points="20 6 9 17 4 12"/></svg> Copied';
      setTimeout(() => { btn.innerHTML = original; }, 1500);
    });
  };
}


// ═════════════════════════════════════════════════════════════════════════════
// INFISICAL TAB
// ═════════════════════════════════════════════════════════════════════════════

async function loadInfisical() {
  const statusBar = document.getElementById('inf-status-bar');
  const controls = document.getElementById('inf-controls');
  const main = document.getElementById('inf-main');
  if (!statusBar) return;

  statusBar.innerHTML = '<div class="spinner"></div>';

  try {
    _infStatus = await get('/api/admin/infisical/status');
  } catch (e) {
    statusBar.innerHTML = `<div style="padding:10px 14px;background:var(--bg-panel);border:1px solid var(--error);border-radius:var(--radius);font-size:12px;color:var(--error)">Could not reach backend: ${esc(e.message)}</div>`;
    return;
  }

  if (!_infStatus.configured) {
    statusBar.innerHTML = `
      <div style="padding:14px 16px;background:var(--bg-panel);border:1px solid var(--border-dim);border-radius:var(--radius)">
        <div style="font-size:13px;font-weight:500;color:var(--text-primary);margin-bottom:6px">Infisical not configured</div>
        <div style="font-size:12px;color:var(--text-secondary);line-height:1.6">
          Add these to your <code>.env</code> file and restart the dashboard container:
        </div>
        <pre style="margin-top:10px;padding:10px 12px;background:var(--bg-void);border-radius:var(--radius);font-size:11px;line-height:1.7">INFISICAL_HOST=http://10.99.0.68:8080
INFISICAL_TOKEN=&lt;service-token-or-machine-identity-token&gt;
INFISICAL_PROJECT_ID=&lt;project-id-from-infisical-settings&gt;
INFISICAL_ENV=prod
INFISICAL_PATH=/agenius</pre>
      </div>
    `;
    return;
  }

  if (_infStatus.error) {
    statusBar.innerHTML = `
      <div style="padding:10px 14px;background:var(--bg-panel);border:1px solid var(--error);border-radius:var(--radius);font-size:12px">
        <span style="color:var(--error);font-weight:500">Connection error:</span>
        <span style="color:var(--text-secondary);margin-left:6px">${esc(_infStatus.error)}</span>
      </div>
    `;
    return;
  }

  // Connected.
  statusBar.innerHTML = `
    <div style="display:flex;align-items:center;gap:8px;padding:8px 12px;background:var(--bg-panel);border:1px solid var(--border-dim);border-radius:var(--radius);font-size:12px">
      <span style="width:8px;height:8px;border-radius:50%;background:var(--success);flex-shrink:0"></span>
      <span style="color:var(--text-secondary)">Connected to</span>
      <code style="color:var(--text-primary)">${esc(_infStatus.host)}</code>
      <span style="color:var(--text-dim)">·</span>
      <span style="color:var(--text-dim)">project <code>${esc(_infStatus.project_id)}</code></span>
    </div>
  `;

  _infEnv = _infStatus.env || 'prod';
  // Start in the folder the server is configured for, not at the project root.
  _infPath = normalizePath(_infStatus.path || '/');

  const envInput = document.getElementById('inf-env-input');
  if (envInput) envInput.value = _infEnv;

  controls.style.display = 'flex';
  main.hidden = false;

  renderBreadcrumb();

  document.getElementById('inf-refresh')?.addEventListener('click', () => {
    _infEnv = envInput?.value.trim() || _infEnv;
    loadInfisicalContents();
  });

  envInput?.addEventListener('change', () => {
    _infEnv = envInput.value.trim() || _infEnv;
    loadInfisicalContents();
  });

  loadInfisicalContents();
}

function normalizePath(p) {
  if (!p || p === '/') return '/';
  const parts = p.split('/').filter(Boolean);
  return '/' + parts.join('/');
}

function navigateTo(path) {
  _infPath = normalizePath(path);
  renderBreadcrumb();
  loadInfisicalContents();
}

function renderBreadcrumb() {
  const bc = document.getElementById('inf-breadcrumb');
  const target = document.getElementById('inf-add-target');
  if (target) target.textContent = _infPath;
  if (!bc) return;
  const parts = _infPath.split('/').filter(Boolean);
  const root = `<a href="#" data-path="/" class="inf-crumb" style="color:var(--text-secondary);text-decoration:none">/</a>`;
  const segs = parts.map((seg, i) => {
    const full = '/' + parts.slice(0, i + 1).join('/');
    const isLast = i === parts.length - 1;
    const color = isLast ? 'var(--text-primary)' : 'var(--text-secondary)';
    const weight = isLast ? '500' : '400';
    return `
      <span style="color:var(--text-dim)">&rsaquo;</span>
      <a href="#" data-path="${attr(full)}" class="inf-crumb" style="color:${color};font-weight:${weight};text-decoration:none">${esc(seg)}</a>
    `;
  }).join('');
  bc.innerHTML = root + segs;
  bc.querySelectorAll('.inf-crumb').forEach((a) => {
    a.addEventListener('click', (e) => {
      e.preventDefault();
      navigateTo(a.dataset.path);
    });
  });
}

async function loadInfisicalContents() {
  const folders = document.getElementById('inf-folders');
  const list = document.getElementById('inf-list');
  const count = document.getElementById('inf-count');
  if (!list || !folders) return;
  folders.innerHTML = '';
  list.innerHTML = '<div class="spinner"></div>';
  try {
    const qs = new URLSearchParams({ env: _infEnv, path: _infPath }).toString();
    const [folderData, secretData] = await Promise.all([
      get(`/api/admin/infisical/folders?${qs}`).catch(() => ({ folders: [] })),
      get(`/api/admin/infisical/secrets?${qs}`),
    ]);
    const folderNames = folderData.folders || [];
    const secrets = secretData.secrets || [];

    if (count) {
      const fCount = folderNames.length;
      const sCount = secrets.length;
      count.textContent = `${fCount} folder${fCount !== 1 ? 's' : ''} · ${sCount} secret${sCount !== 1 ? 's' : ''}`;
    }

    if (folderNames.length) {
      folders.innerHTML = folderNames.map((name) => renderFolderRow(name)).join('');
      folders.querySelectorAll('.inf-folder-row').forEach((row) => {
        row.addEventListener('click', () => {
          const child = row.dataset.name;
          const next = _infPath === '/' ? `/${child}` : `${_infPath}/${child}`;
          navigateTo(next);
        });
      });
    }

    if (!secrets.length) {
      list.innerHTML = folderNames.length
        ? ''
        : '<div class="empty-state"><p>No secrets or folders at this path.</p></div>';
      return;
    }
    list.innerHTML = secrets.map(s => renderInfisicalRow(s)).join('');
    wireInfisicalHandlers(list);
  } catch (e) {
    list.innerHTML = `<div class="empty-state"><p style="color:var(--error)">${esc(e.message)}</p></div>`;
  }
}

// Kept for external callers (add/edit/delete flows re-fetch contents).
const loadInfisicalSecrets = loadInfisicalContents;

function renderFolderRow(name) {
  return `
    <div class="inf-folder-row" data-name="${attr(name)}"
         style="display:flex;align-items:center;gap:10px;padding:8px 0;border-bottom:1px solid var(--border-dim);cursor:pointer"
         title="Open ${attr(name)}/">
      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" style="color:var(--text-dim);flex-shrink:0">
        <path d="M22 19a2 2 0 01-2 2H4a2 2 0 01-2-2V5a2 2 0 012-2h5l2 3h9a2 2 0 012 2z"/>
      </svg>
      <code style="flex:1;font-size:13px;color:var(--text-primary)">${esc(name)}/</code>
      <span style="font-size:10px;color:var(--text-dim)">Open &rsaquo;</span>
    </div>
  `;
}

function renderInfisicalRow(s) {
  const updated = s.updated_at ? new Date(s.updated_at).toLocaleDateString() : '';
  return `
    <div class="inf-row" data-name="${attr(s.name)}">
      <div class="secret-line">
        <code class="secret-line-name" title="${attr(s.comment ? `${s.name}: ${s.comment}` : s.name)}">${esc(s.name)}</code>
        <span class="secret-line-meta">${updated ? `v${s.version} · ${esc(updated)}` : ''}</span>
        <div class="secret-line-actions">
        <button class="btn btn-sm btn-ghost inf-edit-btn" data-name="${attr(s.name)}">Edit</button>
        <button class="btn btn-sm btn-ghost inf-rotate-btn" data-name="${attr(s.name)}" title="Generate a new random token and store it">Rotate</button>
        <button class="btn btn-sm btn-ghost" onclick="window._mirrorToVault('${jsStr(s.name)}','infisical')" title="Mirror to Agent Vault">Mirror to Vault</button>
        <button class="btn btn-sm btn-ghost inf-push-btn" data-name="${attr(s.name)}" title="Create or replace an n8n credential from this secret">Push to n8n</button>
        <button class="btn btn-sm btn-ghost btn-danger inf-delete-btn" data-name="${attr(s.name)}">Delete</button>
        </div>
      </div>
      <div class="inf-push-panel" data-name="${attr(s.name)}" hidden
           style="padding:10px 12px;background:var(--bg-void);border:1px solid var(--border-dim);border-radius:var(--radius);margin:0 0 8px"></div>
      <div class="inf-edit-panel" data-name="${attr(s.name)}" hidden
           style="padding:10px 12px;background:var(--bg-void);border:1px solid var(--border-dim);border-radius:var(--radius);margin:0 0 8px">
        <form class="inf-edit-form" data-name="${attr(s.name)}" style="display:flex;gap:8px;align-items:flex-end;flex-wrap:wrap">
          <label style="flex:1;min-width:200px;margin:0">
            <span style="font-size:11px;color:var(--text-dim)">New value for <code>${esc(s.name)}</code></span>
            <input type="password" class="inf-edit-value"
                   style="margin-top:4px;background:var(--bg-input);border:1px solid var(--border-control);border-radius:var(--radius);padding:6px 8px;color:var(--text-primary);font-size:12px;width:100%"
                   placeholder="Paste new value" required>
          </label>
          <button type="submit" class="btn btn-sm btn-primary">Save</button>
          <button type="button" class="btn btn-sm btn-ghost inf-edit-cancel" data-name="${attr(s.name)}">Cancel</button>
        </form>
      </div>
      <div class="inf-rotate-result" data-name="${attr(s.name)}" hidden
           style="padding:10px 12px;background:var(--bg-void);border:1px solid color-mix(in oklab, var(--success) 40%, var(--border-dim));border-radius:var(--radius);margin:0 0 8px">
      </div>
    </div>
  `;
}

// Push one Infisical secret to an n8n instance as a credential. The value is read server-side at push time.
async function openInfisicalPush(panel, name) {
  const sel = 'background:var(--bg-input);border:1px solid var(--border-dim);border-radius:var(--radius);padding:6px 8px;color:var(--text-primary);font-size:12px';
  if (!_infInstances) {
    const r = await get('/api/n8n/instances').catch(() => ({ instances: [] }));
    _infInstances = r.instances || [];
  }
  if (!_infInstances.length) { panel.innerHTML = '<span style="font-size:12px;color:var(--text-dim)">No n8n instance connected.</span>'; return; }
  panel.innerHTML = `
    <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
      <span style="font-size:11px;color:var(--text-dim)">Push <code>${esc(name)}</code> to</span>
      <select class="inf-push-instance" style="${sel}">${_infInstances.map(i => `<option value="${attr(i.id)}">${esc(i.name)}</option>`).join('')}</select>
      <span style="font-size:11px;color:var(--text-dim)">as</span>
      <select class="inf-push-type" style="${sel};min-width:220px"></select>
      <button type="button" class="btn btn-sm btn-primary inf-push-go">Push</button>
      <span class="inf-push-status" style="font-size:11px"></span>
    </div>`;
  const instSel = panel.querySelector('.inf-push-instance');
  const typeSel = panel.querySelector('.inf-push-type');
  const status = panel.querySelector('.inf-push-status');
  const loadTypes = async () => {
    const id = instSel.value;
    typeSel.innerHTML = '<option value="">Loading types…</option>';
    if (!_typesByInstance[id]) {
      const r = await get(`/api/n8n-credentials/${id}/mappings`).catch(() => ({ types: [] }));
      _typesByInstance[id] = r.types || [];
    }
    const types = _typesByInstance[id];
    const detected = detectTypeIn(name, types);
    typeSel.innerHTML = '<option value="">Credential type…</option>' +
      types.map(t => `<option value="${attr(t.type)}" ${t.type === detected ? 'selected' : ''}>${esc(t.display_name)}</option>`).join('');
  };
  instSel.addEventListener('change', loadTypes);
  await loadTypes();
  panel.querySelector('.inf-push-go').addEventListener('click', async (ev) => {
    if (!typeSel.value) { status.innerHTML = '<span style="color:var(--warning)">Pick a credential type first</span>'; return; }
    const btn = ev.currentTarget;
    btn.disabled = true; status.innerHTML = '<span style="color:var(--text-dim)">Working…</span>';
    try {
      const r = await post(`/api/n8n-credentials/${instSel.value}/mirror`, {
        items: [{ secret_name: name, credential_type: typeSel.value, skip: false, source: 'infisical', env: _infEnv, path: _infPath }],
      });
      const res = (r.results || [])[0] || { status: 'error', error: 'No result' };
      status.innerHTML = res.status === 'ok'
        ? `<span style="color:var(--success)">Created${(res.credential_name || res.credential_id) ? `: ${esc(res.credential_name || res.credential_id)}` : ''}</span>`
        : `<span style="color:var(--error)">Failed: ${esc(String(res.error || 'failed').slice(0, 200))}</span>`;
    } catch (e) {
      status.innerHTML = `<span style="color:var(--error)">Failed: ${esc(e.message)}</span>`;
    } finally { btn.disabled = false; }
  });
}

function wireInfisicalHandlers(root) {
  root.querySelectorAll('.inf-push-btn').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const name = btn.dataset.name;
      const panel = root.querySelector(`.inf-push-panel[data-name="${CSS.escape(name)}"]`);
      if (!panel) return;
      panel.hidden = !panel.hidden;
      btn.textContent = panel.hidden ? 'Push to n8n' : 'Close';
      if (!panel.hidden && !panel.dataset.ready) { panel.dataset.ready = '1'; await openInfisicalPush(panel, name); }
    });
  });

  // Edit toggle
  root.querySelectorAll('.inf-edit-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
      const name = btn.dataset.name;
      const panel = root.querySelector(`.inf-edit-panel[data-name="${CSS.escape(name)}"]`);
      if (!panel) return;
      panel.hidden = !panel.hidden;
      btn.textContent = panel.hidden ? 'Edit' : 'Close';
    });
  });

  // Edit cancel
  root.querySelectorAll('.inf-edit-cancel').forEach((btn) => {
    btn.addEventListener('click', () => {
      const name = btn.dataset.name;
      const panel = root.querySelector(`.inf-edit-panel[data-name="${CSS.escape(name)}"]`);
      if (panel) panel.hidden = true;
      const editBtn = root.querySelector(`.inf-edit-btn[data-name="${CSS.escape(name)}"]`);
      if (editBtn) editBtn.textContent = 'Edit';
    });
  });

  // Edit submit
  root.querySelectorAll('.inf-edit-form').forEach((form) => {
    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      const name = form.dataset.name;
      const value = form.querySelector('.inf-edit-value')?.value || '';
      if (!value) { toast.error('Value is required'); return; }
      const btn = form.querySelector('[type="submit"]');
      btn.disabled = true;
      btn.textContent = 'Saving…';
      try {
        await patch(`/api/admin/infisical/secrets/${encodeURIComponent(name)}`, { value, env: _infEnv, path: _infPath });
        toast.success(`Updated ${name}`);
        loadInfisicalSecrets();
      } catch (err) {
        toast.error(err.message);
        btn.disabled = false;
        btn.textContent = 'Save';
      }
    });
  });

  // Rotate
  root.querySelectorAll('.inf-rotate-btn').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const name = btn.dataset.name;
      if (!confirm(`Generate a new random token for ${name}? The old value will be overwritten.`)) return;
      btn.disabled = true;
      btn.textContent = 'Rotating…';
      try {
        const r = await post(`/api/admin/infisical/secrets/${encodeURIComponent(name)}/rotate`, { env: _infEnv, path: _infPath });
        const resultEl = root.querySelector(`.inf-rotate-result[data-name="${CSS.escape(name)}"]`);
        if (resultEl) {
          resultEl.hidden = false;
          resultEl.innerHTML = `
            <div style="font-size:11px;color:var(--success);margin-bottom:6px">Rotated. Copy the new value now — it will not be shown again.</div>
            <div style="display:flex;gap:8px;align-items:center">
              <code id="rot-val-${attr(name)}" style="font-size:11px;flex:1;word-break:break-all;color:var(--text-primary)">${esc(r.new_value)}</code>
              <button class="btn btn-sm btn-ghost" onclick="navigator.clipboard.writeText(this.previousElementSibling.textContent).then(()=>toast.info('Copied'))">Copy</button>
              <button class="btn btn-sm btn-ghost" onclick="this.closest('.inf-rotate-result').hidden=true">Dismiss</button>
            </div>
          `;
        }
        btn.textContent = 'Rotate';
      } catch (err) {
        toast.error(err.message);
        btn.textContent = 'Rotate';
      } finally {
        btn.disabled = false;
      }
    });
  });

  // Delete
  root.querySelectorAll('.inf-delete-btn').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const name = btn.dataset.name;
      if (!confirm(`Delete "${name}" from Infisical? This cannot be undone.`)) return;
      btn.disabled = true;
      try {
        await del(`/api/admin/infisical/secrets/${encodeURIComponent(name)}?env=${encodeURIComponent(_infEnv)}&path=${encodeURIComponent(_infPath)}`);
        toast.success(`Deleted ${name}`);
        loadInfisicalSecrets();
      } catch (err) {
        toast.error(err.message);
        btn.disabled = false;
      }
    });
  });
}

async function handleInfisicalAdd(e) {
  e.preventDefault();
  if (!_infStatus?.configured) { toast.error('Infisical is not configured — add env vars and restart the dashboard.'); return; }
  const name = (document.getElementById('inf-add-name')?.value || '').trim().toUpperCase().replace(/[^A-Z0-9_]/g, '_');
  const value = document.getElementById('inf-add-value')?.value || '';
  const comment = document.getElementById('inf-add-comment')?.value || '';
  if (!name) { toast.error('Name is required'); return; }
  if (!value) { toast.error('Value is required'); return; }
  const btn = e.target.querySelector('[type="submit"]');
  btn.disabled = true;
  btn.textContent = 'Adding…';
  try {
    await post('/api/admin/infisical/secrets', { name, value, comment, env: _infEnv, path: _infPath });
    toast.success(`Added ${name} to Infisical`);
    e.target.reset();
    loadInfisicalSecrets();
  } catch (err) {
    toast.error(err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = 'Add to Infisical';
  }
}


// ═════════════════════════════════════════════════════════════════════════════
// AGENT VAULT TAB
// ═════════════════════════════════════════════════════════════════════════════

const INPUT_STYLE = 'width:100%;padding:6px 8px;font-size:12px;background:var(--bg-input);border:1px solid var(--border);border-radius:var(--radius);color:var(--text-primary);box-sizing:border-box';

async function _vaultRefresh() {
  const body = document.getElementById('vault-body');
  const badge = document.getElementById('vault-status-badge');
  if (!body) return;

  let status;
  try {
    const r = await apiFetch('/api/vault/status');
    status = await r.json();
  } catch {
    _vaultRenderOffline(body, badge, 'Network error checking vault status.');
    return;
  }

  if (!status.reachable) {
    _vaultRenderOffline(body, badge);
    return;
  }

  _vaultSetBadge(badge, 'healthy', status.url);

  if (!status.bootstrapped) {
    _vaultRenderBootstrap(body);
    return;
  }

  await _vaultRenderSections(body, status);
}

function _vaultSetBadge(badge, state, url) {
  if (!badge) return;
  if (state === 'healthy') {
    badge.textContent = 'Vault: healthy';
    badge.style.background = 'var(--success-glow)';
    badge.style.color = 'var(--success)';
    badge.title = url || '';
  } else if (state === 'offline') {
    badge.textContent = 'Vault: unreachable';
    badge.style.background = 'var(--error-glow)';
    badge.style.color = 'var(--error)';
    badge.title = url || '';
  } else {
    badge.textContent = 'Vault: not bootstrapped';
    badge.style.background = 'var(--warning-glow)';
    badge.style.color = 'var(--warning)';
    badge.title = url || '';
  }
}

function _vaultRenderOffline(body, badge, msg) {
  _vaultSetBadge(badge, 'offline');
  body.innerHTML = `
    <div style="padding:20px;background:var(--bg-panel);border:1px solid var(--border-dim);border-radius:var(--radius);text-align:center;max-width:480px">
      <div style="font-size:13px;font-weight:500;margin-bottom:6px">Vault not running</div>
      <div style="font-size:11px;color:var(--text-dim);margin-bottom:14px;line-height:1.5">
        ${msg || 'Start the vault sidecar with the <code style="font-family:var(--font-mono)">agents</code> Docker profile:'}
      </div>
      <code style="font-family:var(--font-mono);font-size:11px;background:var(--bg-input);padding:6px 12px;border-radius:4px;display:inline-block;color:var(--text-secondary)">
        docker compose --profile agents up -d
      </code>
      <div style="margin-top:14px">
        <button class="btn btn-sm btn-ghost" id="v-retry-btn">Retry</button>
      </div>
    </div>
  `;
  body.querySelector('#v-retry-btn').addEventListener('click', _vaultRefresh);
}

function _vaultRenderBootstrap(body) {
  body.innerHTML = `
    <div style="max-width:400px;padding:20px;background:var(--bg-panel);border:1px solid var(--border-dim);border-radius:var(--radius)">
      <div style="font-size:13px;font-weight:500;margin-bottom:4px">Initialize Agent Vault</div>
      <div style="font-size:11px;color:var(--text-dim);margin-bottom:16px">
        Set a password for the AGD vault owner account. Store it in your password manager —
        it is needed to recover access if the vault token file is lost.
      </div>
      <div style="display:flex;flex-direction:column;gap:10px">
        <div>
          <label style="font-size:11px;color:var(--text-dim);display:block;margin-bottom:3px">Master password (min 8 chars)</label>
          <input id="v-bs-pass" type="password" placeholder="••••••••" style="${INPUT_STYLE}">
        </div>
        <div id="v-bs-err" style="font-size:11px;color:var(--error);display:none"></div>
        <button class="btn btn-sm btn-primary" id="v-bs-submit">Initialize Vault</button>
      </div>
    </div>
  `;
  body.querySelector('#v-bs-submit').addEventListener('click', _vaultBootstrap);
}

async function _vaultBootstrap() {
  const pass = document.getElementById('v-bs-pass')?.value;
  const errEl = document.getElementById('v-bs-err');
  if (!pass) { errEl.textContent = 'Master password required.'; errEl.style.display = ''; return; }
  if (pass.length < 8) { errEl.textContent = 'Password must be at least 8 characters.'; errEl.style.display = ''; return; }
  errEl.style.display = 'none';

  try {
    const r = await apiFetch('/api/vault/bootstrap', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ password: pass }),
    });
    const data = await r.json();
    if (!r.ok) throw new Error(data.detail || r.statusText);
    await _vaultRefresh();
  } catch (err) {
    const errEl = document.getElementById('v-bs-err');
    if (errEl) { errEl.textContent = err.message; errEl.style.display = ''; }
  }
}

function _vaultRenderLogin(body) {
  body.innerHTML = `
    <div style="max-width:360px;padding:20px;background:var(--bg-panel);border:1px solid var(--border-dim);border-radius:var(--radius)">
      <div style="font-size:13px;font-weight:500;margin-bottom:16px">Vault login</div>
      <div style="display:flex;flex-direction:column;gap:10px">
        <div>
          <label style="font-size:11px;color:var(--text-dim);display:block;margin-bottom:3px">Username</label>
          <input id="v-login-user" type="text" value="admin" style="${INPUT_STYLE}">
        </div>
        <div>
          <label style="font-size:11px;color:var(--text-dim);display:block;margin-bottom:3px">Password</label>
          <input id="v-login-pass" type="password" placeholder="••••••••" style="${INPUT_STYLE}">
        </div>
        <div id="v-login-err" style="font-size:11px;color:var(--error);display:none"></div>
        <button class="btn btn-sm btn-primary" id="v-login-submit">Unlock Vault</button>
      </div>
    </div>
  `;
  body.querySelector('#v-login-submit').addEventListener('click', _vaultLogin);
  body.querySelector('#v-login-pass').addEventListener('keydown', (e) => { if (e.key === 'Enter') _vaultLogin(); });
}

async function _vaultLogin() {
  const user = document.getElementById('v-login-user')?.value.trim();
  const pass = document.getElementById('v-login-pass')?.value;
  const errEl = document.getElementById('v-login-err');
  if (errEl) errEl.style.display = 'none';
  try {
    const r = await apiFetch('/api/vault/token', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username: user, password: pass }),
    });
    const data = await r.json();
    if (!r.ok) throw new Error(data.detail || 'Invalid credentials.');
    _vaultToken = data.token;
    await _vaultRefresh();
  } catch (err) {
    const errEl = document.getElementById('v-login-err');
    if (errEl) { errEl.textContent = err.message; errEl.style.display = ''; }
  }
}

// ── Four-section dashboard ────────────────────────────────────────────────────

async function _vaultRenderSections(body, status) {
  body.innerHTML = `
    <div style="display:flex;justify-content:flex-end;margin-bottom:12px">
      <button class="btn btn-sm btn-ghost" id="v-lock-btn" style="font-size:11px">Lock vault</button>
    </div>

    <div style="display:flex;flex-direction:column;gap:20px">
      <!-- 1. Health & status -->
      <div class="card">
        <div class="card-header">
          <span class="card-title">Health &amp; Status</span>
        </div>
        <div id="vault-health-section"><div class="spinner"></div></div>
      </div>

      <!-- 2. Services -->
      <div class="card">
        <div class="card-header">
          <span class="card-title">Services</span>
          <button class="btn btn-sm btn-ghost" id="v-add-service-btn" style="margin-left:auto;font-size:11px">+ Add</button>
        </div>
        <div id="vault-services-section"><div class="spinner"></div></div>
      </div>

      <!-- 3. Credentials -->
      <div class="card">
        <div class="card-header">
          <span class="card-title">Credentials</span>
          <span style="font-size:11px;color:var(--text-dim);margin-left:auto">Names only — values never shown</span>
        </div>
        <div id="vault-creds-section"><div class="spinner"></div></div>
      </div>

      <!-- 4. Audit -->
      <div class="card">
        <div class="card-header">
          <span class="card-title">Audit log</span>
          <button class="btn btn-sm btn-ghost" id="v-audit-refresh-btn" style="margin-left:auto;font-size:11px">Refresh</button>
        </div>
        <div id="vault-audit-section"><div class="spinner"></div></div>
      </div>
    </div>
  `;

  body.querySelector('#v-lock-btn').addEventListener('click', () => {
    _vaultToken = null;
    _vaultId = null;
    const b = document.getElementById('vault-body');
    if (b) _vaultRenderLogin(b);
  });

  body.querySelector('#v-audit-refresh-btn').addEventListener('click', () => _vaultLoadAudit(null));
  body.querySelector('#v-add-service-btn').addEventListener('click', () => _vaultOpenServiceModal(null));

  await Promise.all([
    _vaultLoadHealth(status),
    _vaultLoadServices(),
    _vaultLoadCreds(),
    _vaultLoadAudit(0),
  ]);
}

async function _vaultLoadHealth(status) {
  const el = document.getElementById('vault-health-section');
  if (!el) return;
  const stateLabel = status.bootstrapped ? 'bootstrapped' : 'not bootstrapped';
  el.innerHTML = `
    <div style="display:flex;align-items:center;gap:12px;flex-wrap:wrap;font-size:12px">
      <span style="display:inline-flex;align-items:center;gap:6px;padding:4px 10px;border-radius:var(--radius);background:rgba(52,211,153,0.12);color:var(--success);font-weight:500;font-size:12px">
        <span style="width:7px;height:7px;border-radius:50%;background:var(--success)"></span> healthy
      </span>
      <span style="color:var(--text-secondary)">${esc(status.url || '')}</span>
      <span class="pill pill-neutral" style="font-size:10px">${esc(stateLabel)}</span>
    </div>
  `;
}

async function _vaultLoadServices() {
  const el = document.getElementById('vault-services-section');
  if (!el) return;
  try {
    const r = await apiFetch('/api/vault/services');
    if (!r.ok) {
      const d = await r.json().catch(() => ({}));
      const detail = d.detail || '';
      if (detail.includes('vault_admin_url')) {
        el.innerHTML = `<div class="empty-state" style="padding:12px 0"><p style="color:var(--text-dim);font-size:12px">Services panel requires <code>VAULT_ADMIN_URL</code> to be configured (Go agent-vault admin API).</p></div>`;
        return;
      }
      if (r.status === 401 || r.status === 503) {
        el.innerHTML = `
          <div style="padding:12px 14px;background:var(--bg-panel);border:1px solid var(--border-dim);border-radius:var(--radius);font-size:12px;color:var(--text-secondary)">
            Vault not bootstrapped.
            <button class="btn btn-sm btn-ghost" id="v-svc-bootstrap-btn" style="margin-left:8px">Bootstrap</button>
          </div>`;
        el.querySelector('#v-svc-bootstrap-btn')?.addEventListener('click', () => {
          const b = document.getElementById('vault-body');
          if (b) _vaultRenderBootstrap(b);
        });
        return;
      }
      throw new Error(detail || r.statusText);
    }
    const data = await r.json();
    const services = data.services || [];
    if (!services.length) {
      el.innerHTML = '<div class="empty-state" style="padding:12px 0"><p>No services configured. Click + Add to define a service.</p></div>';
      return;
    }
    const AUTH_LABELS = { bearer: 'Bearer', 'api-key': 'API Key', passthrough: 'Passthrough', basic: 'Basic', custom: 'Custom' };
    el.innerHTML = `
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Host</th>
              <th>Auth type</th>
              <th>Credential key</th>
              <th>Status</th>
              <th></th>
            </tr>
          </thead>
          <tbody>
            ${services.map(s => {
              const credKey = s.auth?.token || s.auth?.key || '';
              const isEnabled = s.enabled !== false;
              return `
              <tr>
                <td style="font-family:var(--font-mono);font-size:12px">${esc(s.host)}</td>
                <td>${esc(AUTH_LABELS[s.auth?.type] || s.auth?.type || '')}</td>
                <td style="font-family:var(--font-mono);font-size:11px;color:var(--text-dim)">${credKey ? esc(credKey) : '<em style="color:var(--text-dim)">none</em>'}</td>
                <td>
                  <span class="pill pill-${isEnabled ? 'success' : 'neutral'}" style="font-size:10px">${isEnabled ? 'enabled' : 'disabled'}</span>
                </td>
                <td style="white-space:nowrap">
                  <button class="btn btn-sm btn-ghost v-edit-svc-btn" data-host="${attr(s.host)}" style="font-size:11px">Edit</button>
                  <button class="btn btn-sm btn-ghost btn-danger v-del-svc-btn" data-host="${attr(s.host)}" style="font-size:11px">Delete</button>
                </td>
              </tr>`;
            }).join('')}
          </tbody>
        </table>
      </div>
    `;
    el.querySelectorAll('.v-edit-svc-btn').forEach(btn => {
      btn.addEventListener('click', () => _vaultOpenServiceModal(services.find(s => s.host === btn.dataset.host) || null));
    });
    el.querySelectorAll('.v-del-svc-btn').forEach(btn => {
      btn.addEventListener('click', () => _vaultDeleteService(btn.dataset.host));
    });
  } catch (err) {
    el.innerHTML = `<div class="empty-state"><p style="color:var(--error)">${esc(err.message)}</p></div>`;
  }
}

async function _vaultDeleteService(hostPattern) {
  if (!confirm(`Delete service "${hostPattern}"?`)) return;
  try {
    const r = await apiFetch(`/api/vault/services/${encodeURIComponent(hostPattern)}`, { method: 'DELETE' });
    if (!r.ok) { const d = await r.json().catch(() => ({})); throw new Error(d.detail || r.statusText); }
    toast.success('Service deleted');
    _vaultLoadServices();
  } catch (err) {
    toast.error(err.message);
  }
}

function _vaultOpenServiceModal(existing) {
  document.getElementById('v-svc-modal')?.remove();
  const isNew = !existing;
  const m = document.createElement('div');
  m.id = 'v-svc-modal';
  m.className = 'modal';
  m.addEventListener('click', e => { if (e.target === m) m.remove(); });
  const existingAuthType = existing?.auth?.type || 'bearer';
  const existingCredKey = existing?.auth?.token || existing?.auth?.key || '';
  m.innerHTML = `
    <div class="modal-content" style="max-width:440px">
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:16px">
        <h2 style="margin:0;font-size:15px">${isNew ? 'Add Service' : 'Edit Service'}</h2>
        <button class="btn btn-sm btn-ghost" id="v-svc-modal-close" style="font-size:18px;padding:2px 8px">&times;</button>
      </div>
      <div style="display:flex;flex-direction:column;gap:10px">
        <label>
          <span style="font-size:11px;color:var(--text-dim)">Host pattern</span>
          <input id="v-svc-host" type="text" value="${attr(existing?.host || '')}" placeholder="api.openai.com"
                 ${!isNew ? 'readonly style="opacity:0.7"' : ''}
                 style="margin-top:3px;${INPUT_STYLE}">
        </label>
        <label>
          <span style="font-size:11px;color:var(--text-dim)">Auth type</span>
          <select id="v-svc-auth" style="margin-top:3px;background:var(--bg-input);border:1px solid var(--border-control);border-radius:var(--radius);padding:6px 8px;color:var(--text-primary);width:100%">
            <option value="bearer" ${existingAuthType === 'bearer' ? 'selected' : ''}>Bearer</option>
            <option value="api-key" ${existingAuthType === 'api-key' ? 'selected' : ''}>API Key</option>
            <option value="basic" ${existingAuthType === 'basic' ? 'selected' : ''}>Basic</option>
            <option value="passthrough" ${existingAuthType === 'passthrough' ? 'selected' : ''}>Passthrough</option>
            <option value="custom" ${existingAuthType === 'custom' ? 'selected' : ''}>Custom</option>
          </select>
        </label>
        <label id="v-svc-cred-label">
          <span style="font-size:11px;color:var(--text-dim)">Credential key <span style="color:var(--text-dim)">(SCREAMING_SNAKE_CASE)</span></span>
          <input id="v-svc-cred" type="text" value="${attr(existingCredKey)}" placeholder="OPENAI_API_KEY"
                 style="margin-top:3px;${INPUT_STYLE}">
        </label>
        <label style="display:flex;align-items:center;gap:8px;cursor:pointer">
          <input type="checkbox" id="v-svc-enabled" ${(existing == null || existing.enabled !== false) ? 'checked' : ''} style="width:14px;height:14px;accent-color:var(--accent)">
          <span style="font-size:12px">Enabled</span>
        </label>
        <div id="v-svc-err" style="font-size:11px;color:var(--error);display:none"></div>
        <div style="display:flex;gap:8px;margin-top:6px">
          <button class="btn btn-primary" id="v-svc-save" style="flex:1">Save</button>
          <button class="btn btn-ghost" id="v-svc-cancel" style="flex:1">Cancel</button>
        </div>
      </div>
    </div>
  `;
  document.body.appendChild(m);
  m.querySelector('#v-svc-modal-close').addEventListener('click', () => m.remove());
  m.querySelector('#v-svc-cancel').addEventListener('click', () => m.remove());
  m.querySelector('#v-svc-auth').addEventListener('change', (e) => {
    const credLabel = m.querySelector('#v-svc-cred-label');
    if (credLabel) credLabel.hidden = e.target.value === 'passthrough';
  });
  if (existingAuthType === 'passthrough') {
    const credLabel = m.querySelector('#v-svc-cred-label');
    if (credLabel) credLabel.hidden = true;
  }
  m.querySelector('#v-svc-save').addEventListener('click', async () => {
    const host = document.getElementById('v-svc-host')?.value.trim();
    const authType = document.getElementById('v-svc-auth')?.value;
    const credKey = (document.getElementById('v-svc-cred')?.value || '').trim().toUpperCase().replace(/-/g, '_').replace(/\s/g, '_') || null;
    const enabled = document.getElementById('v-svc-enabled')?.checked ?? true;
    const errEl = document.getElementById('v-svc-err');
    if (!host) { errEl.textContent = 'Host pattern is required.'; errEl.style.display = ''; return; }
    errEl.style.display = 'none';
    const btn = m.querySelector('#v-svc-save');
    btn.disabled = true; btn.textContent = 'Saving…';
    const authBody = { type: authType };
    if (credKey && authType === 'bearer') authBody.token = credKey;
    else if (credKey && authType === 'api-key') authBody.key = credKey;
    else if (credKey && authType === 'basic') authBody.username = credKey;
    try {
      const r = await apiFetch('/api/vault/services', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ host, auth: authBody, enabled }),
      });
      if (!r.ok) { const d = await r.json().catch(() => ({})); throw new Error(d.detail || r.statusText); }
      m.remove();
      toast.success(`Service ${isNew ? 'added' : 'updated'}`);
      _vaultLoadServices();
    } catch (err) {
      errEl.textContent = err.message; errEl.style.display = '';
      btn.disabled = false; btn.textContent = 'Save';
    }
  });
}

async function _vaultLoadCreds() {
  const el = document.getElementById('vault-creds-section');
  if (!el) return;
  try {
    const r = await apiFetch('/api/vault/credentials');
    if (!r.ok) {
      const d = await r.json().catch(() => ({}));
      const detail = d.detail || '';
      if (detail.includes('vault_admin_url')) {
        el.innerHTML = `<div class="empty-state" style="padding:12px 0"><p style="color:var(--text-dim);font-size:12px">Requires <code>VAULT_ADMIN_URL</code> (Go agent-vault admin API).</p></div>`;
        return;
      }
      throw new Error(detail || r.statusText);
    }
    const data = await r.json();
    const creds = data.credentials || [];
    if (!creds.length) {
      el.innerHTML = '<div class="empty-state" style="padding:12px 0"><p>No credentials stored yet.</p></div>';
      return;
    }
    el.innerHTML = `
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Key name</th>
            </tr>
          </thead>
          <tbody>
            ${creds.map(c => `
              <tr>
                <td style="font-family:var(--font-mono);font-size:12px">${esc(c.name)}</td>
              </tr>
            `).join('')}
          </tbody>
        </table>
      </div>
    `;
  } catch (err) {
    el.innerHTML = `<div class="empty-state"><p style="color:var(--error)">${esc(err.message)}</p></div>`;
  }
}

async function _vaultLoadAudit(after) {
  const el = document.getElementById('vault-audit-section');
  if (!el) return;
  const limit = 20;
  try {
    const qs = after != null ? `?limit=${limit}&after=${after}` : `?limit=${limit}`;
    const r = await apiFetch(`/api/vault/audit${qs}`);
    if (!r.ok) {
      const d = await r.json().catch(() => ({}));
      const detail = d.detail || '';
      if (detail.includes('vault_admin_url')) {
        el.innerHTML = `<div class="empty-state" style="padding:12px 0"><p style="color:var(--text-dim);font-size:12px">Requires <code>VAULT_ADMIN_URL</code> (Go agent-vault admin API).</p></div>`;
        return;
      }
      throw new Error(detail || r.statusText);
    }
    const data = await r.json();
    const entries = data.entries || [];
    if (!entries.length && after == null) {
      el.innerHTML = '<div class="empty-state" style="padding:12px 0"><p>No audit events yet.</p></div>';
      return;
    }
    const lastId = entries.length ? entries[entries.length - 1].id : null;
    el.innerHTML = `
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Time</th>
              <th>Actor</th>
              <th>Host</th>
              <th>Method</th>
              <th>Status</th>
            </tr>
          </thead>
          <tbody>
            ${entries.map(e => {
              const ok = e.status > 0 && e.status < 400;
              return `
              <tr>
                <td style="font-family:var(--font-mono);font-size:11px;white-space:nowrap">${new Date(e.created_at).toLocaleTimeString()}</td>
                <td style="font-family:var(--font-mono);font-size:11px;color:var(--text-dim)">${esc(e.actor_id || e.actor_type || '')}</td>
                <td style="font-family:var(--font-mono);font-size:11px">${esc(e.host)}</td>
                <td style="font-size:11px;color:var(--text-dim)">${esc(e.method)}</td>
                <td>
                  <span class="pill pill-${ok ? 'success' : 'error'}" style="font-size:10px">${e.status || '—'}</span>
                </td>
              </tr>`;
            }).join('')}
          </tbody>
        </table>
      </div>
      ${entries.length === limit ? `<div style="margin-top:10px;text-align:center"><button class="btn btn-sm btn-ghost" id="v-audit-more-btn" style="font-size:11px">Show more</button></div>` : ''}
    `;
    el.querySelector('#v-audit-more-btn')?.addEventListener('click', () => _vaultLoadAudit(lastId));
  } catch (err) {
    el.innerHTML = `<div class="empty-state"><p style="color:var(--error)">${esc(err.message)}</p></div>`;
  }
}

// ── Cross-tab mirror action (Local Store rows and Infisical rows) ──────────────

async function _mirrorToVault(secretName, sourceBackend) {
  const ok = confirm(`Vault will hold an encrypted runtime copy of $${secretName}. Rotations on the source automatically re-push. Continue?`);
  if (!ok) return;
  try {
    const r = await apiFetch('/api/vault/refs', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name: secretName, source_backend: sourceBackend }),
    });
    if (r.status === 404 || r.status === 405) {
      toast.info('Mirror to Vault: coming soon — endpoint not yet implemented.');
      return;
    }
    if (!r.ok) { const d = await r.json().catch(() => ({})); throw new Error(d.detail || r.statusText); }
    toast.success(`$${secretName} mirrored to Agent Vault.`);
  } catch (err) {
    toast.error(err.message);
  }
}

// Expose on window so inline onclick handlers can reach these functions.
window._vaultRefresh = _vaultRefresh;
window._mirrorToVault = _mirrorToVault;
