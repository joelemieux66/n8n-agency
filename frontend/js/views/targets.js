// Settings > Targets: registered Kubernetes clusters and their n8n releases.
import { get, post, put, del } from '../api.js';
import * as toast from '../components/toast.js';
import { openModal } from '../components/modal.js';
import { secretField } from '../components/secretfield.js';
import { esc, attr } from '../lib/html.js';

let _clusters = [];
let _status = null;
let _editing = null;
let _secretFields = {};
let _dockerHosts = [];
let _dhEditing = null;
let _dhSecrets = {};

export async function renderTargets(el) {
  el.innerHTML = '<div class="empty-state"><p>Loading targets…</p></div>';
  try {
    [_status, _clusters, _dockerHosts] = await Promise.all([
      get('/api/k8s/status').catch(() => null),
      get('/api/k8s/clusters').then(d => d.clusters || []),
      get('/api/containers/hosts').then(d => (d.hosts || []).filter(h => h.id !== 'local')).catch(() => []),
    ]);
  } catch (e) {
    el.innerHTML = `<div class="empty-state"><p>Could not load targets: ${esc(e.message)}</p></div>`;
    return;
  }
  const tools = (_status && _status.tools) || {};
  const toolLine = ['helm', 'kubectl', 'aws'].map(t => {
    const s = tools[t] || {};
    return `<span class="pill ${s.available ? 'pill-success' : 'pill-neutral'}" style="font-size:9px;margin-right:4px" title="${attr(s.version || '')}">${t} ${s.available ? (s.version || 'ok') : 'missing'}</span>`;
  }).join('');
  el.innerHTML = `
    <div class="card" style="margin-bottom:14px">
      <div class="card-header"><span class="card-title">Docker hosts</span></div>
      <p style="font-size:12px;color:var(--text-secondary);margin:0 0 8px 0">
        Remote Docker daemons this dashboard can deploy bundles to, over an SSH tunnel to the socket or TCP with client TLS. Keys and certificates are secret-store references only; the local daemon is always available.
      </p>
      <div style="display:flex;gap:8px"><button class="btn btn-sm btn-primary" id="dh-add">+ Register Docker host</button></div>
    </div>
    <div id="dh-form"></div>
    <div id="dh-list" style="margin-bottom:18px"></div>
    <div class="card" style="margin-bottom:14px">
      <div class="card-header">
        <span class="card-title">Kubernetes targets</span>
        <span style="margin-left:auto;font-size:11px;color:var(--text-dim)">chart ${esc((_status && _status.chart_version) || '?')}</span>
      </div>
      <p style="font-size:12px;color:var(--text-secondary);margin:0 0 8px 0">
        A target is a cluster this dashboard can deploy n8n to with the official Helm chart. Credentials are secret-store references only.
        ${toolLine}
      </p>
      <div style="display:flex;gap:8px">
        <button class="btn btn-sm btn-primary" id="tg-add">+ Register cluster</button>
      </div>
    </div>
    <div id="tg-form"></div>
    <div id="tg-list"></div>
    <div id="tg-releases"></div>
  `;
  document.getElementById('tg-add').onclick = () => renderForm(null);
  document.getElementById('dh-add').onclick = () => renderHostForm(null);
  renderList();
  renderHostList();
}

// ── Docker hosts ─────────────────────────────────────────────────────────────

function renderHostList() {
  const el = document.getElementById('dh-list');
  if (!el) return;
  if (!_dockerHosts.length) {
    el.innerHTML = '<div class="empty-state"><p>No remote Docker hosts. Bundles deploy to this host until one is registered.</p></div>';
    return;
  }
  el.innerHTML = `<div class="table-wrap"><table>
    <thead><tr><th>Name</th><th>Kind</th><th>Address</th><th>Browser host</th><th></th></tr></thead>
    <tbody>${_dockerHosts.map(h => `
      <tr>
        <td style="font-weight:500">${esc(h.name)}<div style="font-size:10px;color:var(--text-dim);font-family:var(--font-mono)">${esc(h.id)}</div></td>
        <td><span class="pill pill-neutral" style="font-size:9px">${esc(h.kind)}</span></td>
        <td style="font-family:var(--font-mono);font-size:12px">${esc(h.url)}</td>
        <td style="font-size:12px">${esc(h.public_host || '(from url)')}</td>
        <td style="white-space:nowrap">
          <button class="btn btn-sm btn-ghost" data-dh-act="test" data-id="${attr(h.id)}">Test</button>
          <button class="btn btn-sm btn-ghost" data-dh-act="open" data-id="${attr(h.id)}">Containers</button>
          <button class="btn btn-sm btn-ghost" data-dh-act="edit" data-id="${attr(h.id)}">Edit</button>
          <button class="btn btn-sm btn-ghost btn-danger" data-dh-act="archive" data-id="${attr(h.id)}">Archive</button>
        </td>
      </tr>`).join('')}</tbody></table></div>`;
  el.querySelectorAll('button[data-dh-act]').forEach(b => { b.onclick = () => hostAction(b.dataset.id, b.dataset.dhAct); });
}

async function hostAction(id, act) {
  const h = _dockerHosts.find(x => x.id === id);
  if (!h) return;
  if (act === 'edit') return renderHostForm(h);
  if (act === 'open') return window.__nav('containers');
  try {
    if (act === 'test') {
      const r = await post(`/api/containers/hosts/${encodeURIComponent(id)}/test`, {});
      if (r.ok) toast.success(`${h.name}: Docker ${r.info.docker_version} on ${r.info.os || '?'}, ${r.info.containers} containers`);
      else toast.error(`${h.name}: ${r.error}`);
    } else if (act === 'archive') {
      const ok = await openModal({ title: `Archive ${h.name}?`, body: 'The record is kept (archived); nothing on the host changes.', confirmLabel: 'Archive' });
      if (!ok) return;
      await del(`/api/containers/hosts/${encodeURIComponent(id)}`);
      _dockerHosts = _dockerHosts.filter(x => x.id !== id);
      renderHostList();
      toast.success('Host archived');
    }
  } catch (e) {
    toast.error(e.message);
  }
}

function dfield(id, label, value, opts = {}) {
  const hint = opts.hint ? `<div style="font-size:10px;color:var(--text-dim);margin-top:3px">${esc(opts.hint)}</div>` : '';
  const group = opts.group ? `data-dh-group="${opts.group}"` : '';
  if (opts.options) {
    return `<div ${group}><label style="font-size:11px;color:var(--text-dim);display:block;margin-bottom:4px">${esc(label)}</label>
      <select id="dh-f-${id}" class="input" style="width:100%">${opts.options.map(o => `<option value="${attr(o)}" ${o === value ? 'selected' : ''}>${esc(o)}</option>`).join('')}</select>${hint}</div>`;
  }
  return `<div ${group}><label style="font-size:11px;color:var(--text-dim);display:block;margin-bottom:4px">${esc(label)}</label>
    <input id="dh-f-${id}" class="input" style="width:100%;box-sizing:border-box" value="${attr(value || '')}" placeholder="${attr(opts.placeholder || '')}">${hint}</div>`;
}

function renderHostForm(h) {
  _dhEditing = h;
  _dhSecrets = {};
  const v = h || { kind: 'ssh', ssh_socket: '/var/run/docker.sock' };
  const el = document.getElementById('dh-form');
  el.innerHTML = `
    <div class="card" style="margin-bottom:14px">
      <div class="card-header"><span class="card-title">${h ? 'Edit Docker host' : 'Register Docker host'}</span></div>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px">
        ${dfield('name', 'Name', v.name, { placeholder: 'client-a-vm' })}
        ${dfield('kind', 'Connection', v.kind, { options: ['ssh', 'tcp'], hint: 'ssh: tunnel to the remote socket with a key. tcp: the daemon listens on 2376 with client TLS.' })}
        ${dfield('url', 'Address', v.url, { placeholder: v.kind === 'tcp' ? 'tcp://host:2376' : 'ssh://user@host[:22]' })}
        ${dfield('public_host', 'Browser host (optional)', v.public_host, { hint: 'Hostname browsers use for published ports. Blank = the address host.' })}
        <div data-dh-group="ssh" id="dh-sshkey-mount" style="grid-column:1 / -1"></div>
        ${dfield('ssh_socket', 'Remote socket', v.ssh_socket, { group: 'ssh' })}
        <div data-dh-group="tcp" id="dh-ca-mount"></div>
        <div data-dh-group="tcp" id="dh-cert-mount"></div>
        <div data-dh-group="tcp" id="dh-key-mount"></div>
        ${dfield('notes', 'Notes', v.notes)}
      </div>
      <div style="margin-top:12px;display:flex;gap:8px">
        <button class="btn btn-sm btn-primary" id="dh-save">${h ? 'Save' : 'Register'}</button>
        <button class="btn btn-sm btn-ghost" id="dh-cancel">Cancel</button>
        <span id="dh-err" style="font-size:12px;color:var(--danger)"></span>
      </div>
    </div>`;
  const mount = (key, elId, label, prefix, placeholder) => {
    _dhSecrets[key] = secretField({ container: document.getElementById(elId), label, prefix, context: v.name || '',
      initialValue: v[key] || '', placeholder });
  };
  mount('ssh_key_ref', 'dh-sshkey-mount', 'SSH private key', 'DOCKER_SSH_KEY', 'Paste the private key text or pick a stored secret');
  mount('tls_ca_ref', 'dh-ca-mount', 'CA certificate (PEM)', 'DOCKER_TLS_CA', 'optional');
  mount('tls_cert_ref', 'dh-cert-mount', 'Client certificate (PEM)', 'DOCKER_TLS_CERT', 'optional');
  mount('tls_key_ref', 'dh-key-mount', 'Client key (PEM)', 'DOCKER_TLS_KEY', 'optional');
  const applyKind = () => {
    const kind = document.getElementById('dh-f-kind').value;
    el.querySelectorAll('[data-dh-group]').forEach(n => { n.hidden = n.dataset.dhGroup !== kind; });
    document.getElementById('dh-f-url').placeholder = kind === 'tcp' ? 'tcp://host:2376' : 'ssh://user@host[:22]';
  };
  document.getElementById('dh-f-kind').onchange = applyKind;
  applyKind();
  document.getElementById('dh-cancel').onclick = () => { el.innerHTML = ''; _dhEditing = null; };
  document.getElementById('dh-save').onclick = saveHostForm;
}

async function promoteHostSecret(key, name) {
  const f = _dhSecrets[key];
  const raw = (f && f.getValue() || '').trim();
  if (!raw) return '';
  if (raw.startsWith('$')) return raw;
  const r = await post('/api/admin/secrets/promote', { value: raw, prefix: key.replace(/_ref$/, '').toUpperCase(), context: name });
  return r.ref;
}

async function saveHostForm() {
  const err = document.getElementById('dh-err');
  err.textContent = '';
  const val = (id) => ((document.getElementById(`dh-f-${id}`) || {}).value || '').trim();
  const body = { name: val('name'), kind: val('kind'), url: val('url'), public_host: val('public_host'),
                 ssh_socket: val('ssh_socket') || '/var/run/docker.sock', notes: val('notes') };
  try {
    if (body.kind === 'ssh') body.ssh_key_ref = await promoteHostSecret('ssh_key_ref', body.name);
    else for (const k of ['tls_ca_ref', 'tls_cert_ref', 'tls_key_ref']) body[k] = await promoteHostSecret(k, body.name);
    const r = _dhEditing
      ? await put(`/api/containers/hosts/${encodeURIComponent(_dhEditing.id)}`, body)
      : await post('/api/containers/hosts', body);
    if (_dhEditing) _dockerHosts = _dockerHosts.map(x => x.id === r.host.id ? r.host : x);
    else _dockerHosts.push(r.host);
    document.getElementById('dh-form').innerHTML = '';
    _dhEditing = null;
    renderHostList();
    toast.success(`Docker host ${r.host.name} saved`);
  } catch (e) {
    err.textContent = e.message;
  }
}

function renderList() {
  const el = document.getElementById('tg-list');
  if (!el) return;
  if (!_clusters.length) {
    el.innerHTML = '<div class="empty-state"><p>No clusters registered. Register one to deploy n8n on Kubernetes.</p></div>';
    return;
  }
  el.innerHTML = `<div class="table-wrap"><table>
    <thead><tr><th>Name</th><th>Auth</th><th>Ingress</th><th>Namespaces</th><th></th></tr></thead>
    <tbody>${_clusters.map(c => `
      <tr>
        <td style="font-weight:500">${esc(c.name)}<div style="font-size:10px;color:var(--text-dim);font-family:var(--font-mono)">${esc(c.id)}</div></td>
        <td style="font-size:12px">${esc(c.auth)}${c.auth === 'aws-iam' ? `<div style="font-size:10px;color:var(--text-dim)">${esc(c.aws_region)} / ${esc(c.aws_cluster_name)}</div>` : ''}</td>
        <td style="font-size:12px">${esc(c.ingress_class || '—')}${c.cert_issuer ? `<div style="font-size:10px;color:var(--text-dim)">cert-manager ${esc(c.cert_issuer)}</div>` : ''}${c.cert_arn ? '<div style="font-size:10px;color:var(--text-dim)">ACM</div>' : ''}</td>
        <td style="font-size:12px;font-family:var(--font-mono)">${esc(c.namespace_prefix)}*${c.host_suffix ? `<div style="font-size:10px;color:var(--text-dim)">*${esc(c.host_suffix)}</div>` : ''}</td>
        <td style="white-space:nowrap">
          <button class="btn btn-sm btn-ghost" data-act="test" data-id="${attr(c.id)}">Test</button>
          <button class="btn btn-sm btn-ghost" data-act="releases" data-id="${attr(c.id)}">Releases</button>
          <button class="btn btn-sm btn-ghost" data-act="edit" data-id="${attr(c.id)}">Edit</button>
          <button class="btn btn-sm btn-ghost btn-danger" data-act="archive" data-id="${attr(c.id)}">Archive</button>
        </td>
      </tr>`).join('')}</tbody></table></div>`;
  el.querySelectorAll('button[data-act]').forEach(b => {
    b.onclick = () => onAction(b.dataset.act, b.dataset.id, b);
  });
}

async function onAction(act, id, btn) {
  const c = _clusters.find(x => x.id === id);
  if (!c) return;
  if (act === 'edit') return renderForm(c);
  if (act === 'releases') return renderReleases(c);
  if (act === 'test') {
    btn.disabled = true; btn.textContent = 'Testing…';
    try {
      const r = await post(`/api/k8s/clusters/${encodeURIComponent(id)}/test`, {});
      if (r.ok) {
        const perms = Object.entries(r.permissions || {}).map(([k, v]) => `${k}: ${v ? 'yes' : 'no'}`).join(', ');
        toast.success(`${c.name}: ${r.server_version}, ${r.nodes} node(s). ${perms}${r.warning ? '. ' + r.warning : ''}`);
      } else {
        toast.error(`${c.name}: ${r.error}`);
      }
    } catch (e) { toast.error(`Test failed: ${e.message}`); }
    btn.disabled = false; btn.textContent = 'Test';
    return;
  }
  if (act === 'archive') {
    const ok = await openModal({ title: `Archive ${c.name}?`, body: 'The record is kept (archived); releases on the cluster are untouched.', confirmLabel: 'Archive' });
    if (!ok) return;
    try {
      await del(`/api/k8s/clusters/${encodeURIComponent(id)}`);
      _clusters = _clusters.filter(x => x.id !== id);
      renderList();
      toast.success('Cluster archived');
    } catch (e) { toast.error(e.message); }
  }
}

function field(id, label, value, opts = {}) {
  const hint = opts.hint ? `<div style="font-size:10px;color:var(--text-dim);margin-top:3px">${esc(opts.hint)}</div>` : '';
  if (opts.options) {
    return `<div data-tg-field="${id}" ${opts.group ? `data-tg-group="${opts.group}"` : ''}>
      <label style="font-size:11px;color:var(--text-dim);display:block;margin-bottom:4px">${esc(label)}</label>
      <select id="tg-f-${id}" class="input" style="width:100%">${opts.options.map(o => `<option value="${attr(o)}" ${o === value ? 'selected' : ''}>${esc(o)}</option>`).join('')}</select>${hint}</div>`;
  }
  return `<div data-tg-field="${id}" ${opts.group ? `data-tg-group="${opts.group}"` : ''}>
    <label style="font-size:11px;color:var(--text-dim);display:block;margin-bottom:4px">${esc(label)}</label>
    <input id="tg-f-${id}" class="input" style="width:100%;box-sizing:border-box" value="${attr(value || '')}" placeholder="${attr(opts.placeholder || '')}">${hint}</div>`;
}

function renderForm(c) {
  _editing = c;
  _secretFields = {};
  const v = c || { auth: 'kubeconfig', namespace_prefix: 'n8n-', secrets: 'managed' };
  const el = document.getElementById('tg-form');
  el.innerHTML = `
    <div class="card" style="margin-bottom:14px">
      <div class="card-header"><span class="card-title">${c ? 'Edit cluster' : 'Register cluster'}</span></div>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px">
        ${field('name', 'Name', v.name, { placeholder: 'prod-eks' })}
        ${field('auth', 'Authentication', v.auth, { options: ['kubeconfig', 'aws-iam'], hint: 'aws-iam generates a kubeconfig that runs aws eks get-token.' })}
        <div data-tg-group="kubeconfig" id="tg-kubeconfig-mount" style="grid-column:1 / -1"></div>
        ${field('context', 'Context (optional)', v.context, { group: 'kubeconfig', hint: 'Blank uses the kubeconfig current-context.' })}
        ${field('aws_region', 'AWS region', v.aws_region, { group: 'aws-iam', placeholder: 'us-east-1' })}
        ${field('aws_cluster_name', 'EKS cluster name', v.aws_cluster_name, { group: 'aws-iam' })}
        <div data-tg-group="aws-iam" id="tg-awsid-mount"></div>
        <div data-tg-group="aws-iam" id="tg-awskey-mount"></div>
        ${field('namespace_prefix', 'Namespace prefix', v.namespace_prefix, { hint: 'Release "client-a" lands in <prefix>client-a.' })}
        ${field('host_suffix', 'Host suffix (optional)', v.host_suffix, { placeholder: '.n8n.example.com', hint: 'Default hostname = release + suffix.' })}
        ${field('ingress_class', 'Ingress class', v.ingress_class, { placeholder: 'nginx, traefik, alb' })}
        ${field('cert_issuer', 'cert-manager ClusterIssuer', v.cert_issuer, { placeholder: 'letsencrypt-prod' })}
        ${field('cert_arn', 'ACM certificate ARN (alb)', v.cert_arn, { placeholder: 'arn:aws:acm:…' })}
        ${field('storage_class', 'Storage class (sqlite PVC)', v.storage_class)}
        ${field('secrets', 'Secrets on the cluster', v.secrets, { options: ['managed', 'external'], hint: 'managed: the dashboard writes the release Secrets. external: an operator (ESO) owns them.' })}
        ${field('notes', 'Notes', v.notes)}
      </div>
      <div style="margin-top:12px;display:flex;gap:8px">
        <button class="btn btn-sm btn-primary" id="tg-save">${c ? 'Save' : 'Register'}</button>
        <button class="btn btn-sm btn-ghost" id="tg-cancel">Cancel</button>
        <span id="tg-err" style="font-size:12px;color:var(--danger)"></span>
      </div>
    </div>`;
  _secretFields.kubeconfig_ref = secretField({ container: document.getElementById('tg-kubeconfig-mount'), label: 'Kubeconfig',
    prefix: 'KUBECONFIG', context: v.name || '', initialValue: v.kubeconfig_ref || '', placeholder: 'Paste the kubeconfig text or pick a stored secret' });
  _secretFields.aws_access_key_ref = secretField({ container: document.getElementById('tg-awsid-mount'), label: 'AWS access key id',
    prefix: 'AWS_ACCESS_KEY_ID', context: v.name || '', initialValue: v.aws_access_key_ref || '', placeholder: 'AKIA… (blank = instance role)' });
  _secretFields.aws_secret_key_ref = secretField({ container: document.getElementById('tg-awskey-mount'), label: 'AWS secret access key',
    prefix: 'AWS_SECRET_ACCESS_KEY', context: v.name || '', initialValue: v.aws_secret_key_ref || '', placeholder: 'blank = instance role' });
  const applyAuth = () => {
    const auth = document.getElementById('tg-f-auth').value;
    el.querySelectorAll('[data-tg-group]').forEach(n => { n.hidden = n.dataset.tgGroup !== auth; });
  };
  document.getElementById('tg-f-auth').onchange = applyAuth;
  applyAuth();
  document.getElementById('tg-cancel').onclick = () => { el.innerHTML = ''; _editing = null; };
  document.getElementById('tg-save').onclick = saveForm;
}

async function promote(fieldId, name) {
  const f = _secretFields[fieldId];
  const raw = (f && f.getValue() || '').trim();
  if (!raw) return '';
  if (raw.startsWith('$')) return raw;
  const r = await post('/api/admin/secrets/promote', { value: raw, prefix: fieldId.replace(/_ref$/, '').toUpperCase(), context: name });
  return r.ref;
}

async function saveForm() {
  const err = document.getElementById('tg-err');
  err.textContent = '';
  const val = (id) => (document.getElementById(`tg-f-${id}`) || {}).value || '';
  const body = {};
  for (const id of ['name', 'auth', 'context', 'aws_region', 'aws_cluster_name', 'namespace_prefix', 'host_suffix',
                    'ingress_class', 'cert_issuer', 'cert_arn', 'storage_class', 'secrets', 'notes']) body[id] = val(id).trim();
  try {
    if (body.auth === 'kubeconfig') body.kubeconfig_ref = await promote('kubeconfig_ref', body.name);
    else {
      body.aws_access_key_ref = await promote('aws_access_key_ref', body.name);
      body.aws_secret_key_ref = await promote('aws_secret_key_ref', body.name);
    }
    const r = _editing
      ? await put(`/api/k8s/clusters/${encodeURIComponent(_editing.id)}`, body)
      : await post('/api/k8s/clusters', body);
    if (_editing) _clusters = _clusters.map(x => x.id === r.cluster.id ? r.cluster : x);
    else _clusters.push(r.cluster);
    document.getElementById('tg-form').innerHTML = '';
    _editing = null;
    renderList();
    toast.success(`Cluster ${r.cluster.name} saved`);
  } catch (e) {
    err.textContent = e.message;
  }
}

async function renderReleases(c) {
  const el = document.getElementById('tg-releases');
  el.innerHTML = `<div class="card"><div class="card-header"><span class="card-title">Releases on ${esc(c.name)}</span></div><p style="font-size:12px;color:var(--text-dim)">Loading…</p></div>`;
  let rows = [];
  try {
    rows = (await get(`/api/k8s/clusters/${encodeURIComponent(c.id)}/releases`)).releases || [];
  } catch (e) {
    el.querySelector('p').textContent = `Could not list releases: ${e.message}`;
    return;
  }
  el.innerHTML = `<div class="card">
    <div class="card-header"><span class="card-title">Releases on ${esc(c.name)}</span>
      <span style="margin-left:auto;font-size:11px;color:var(--text-dim)">Deploy a new one from Containers &rsaquo; + Deploy &rsaquo; n8n with this target.</span></div>
    ${rows.length ? `<div class="table-wrap"><table>
      <thead><tr><th>Release</th><th>Namespace</th><th>Status</th><th>Rev</th><th>Topology</th><th></th></tr></thead>
      <tbody>${rows.map(r => `<tr>
        <td style="font-weight:500">${esc(r.name)}${r.managed ? '' : ' <span class="pill pill-neutral" style="font-size:9px" title="Not deployed by this dashboard">unmanaged</span>'}</td>
        <td style="font-family:var(--font-mono);font-size:12px">${esc(r.namespace)}</td>
        <td style="font-size:12px">${esc(r.status || '')}</td>
        <td style="font-size:12px">${esc(String(r.revision || ''))}</td>
        <td style="font-size:11px;color:var(--text-dim)">${esc(r.summary || '')}</td>
        <td style="white-space:nowrap">
          <button class="btn btn-sm btn-ghost" data-rel="${attr(r.name)}" data-ns="${attr(r.namespace)}" data-act="status">Status</button>
          ${r.managed ? `<button class="btn btn-sm btn-ghost" data-rel="${attr(r.name)}" data-act="register">Register</button>`
                      : `<button class="btn btn-sm btn-ghost" data-rel="${attr(r.name)}" data-ns="${attr(r.namespace)}" data-act="adopt" title="Read the release's values and record its topology">Adopt</button>`}
          <button class="btn btn-sm btn-ghost" data-rel="${attr(r.name)}" data-act="rollback">Rollback</button>
          <button class="btn btn-sm btn-ghost btn-danger" data-rel="${attr(r.name)}" data-act="uninstall">Uninstall</button>
        </td></tr>`).join('')}</tbody></table></div>` : '<p style="font-size:12px;color:var(--text-dim)">No n8n releases on this cluster.</p>'}
  </div>`;
  el.querySelectorAll('button[data-act]').forEach(b => { b.onclick = () => releaseAction(c, b.dataset.rel, b.dataset.act, b.dataset.ns); });
}

async function releaseAction(c, release, act, ns) {
  const base = `/api/k8s/clusters/${encodeURIComponent(c.id)}/releases/${encodeURIComponent(release)}`;
  try {
    if (act === 'status') {
      const s = await get(ns ? `${base}?namespace=${encodeURIComponent(ns)}` : base);
      const body = document.createElement('div');
      body.style.cssText = 'font-size:12px;line-height:1.6';
      body.innerHTML = `
        <div>Namespace <code>${esc(s.namespace)}</code> · revisions: ${(s.history || []).map(h => `${h.revision} (${esc(h.status)})`).join(', ') || 'none'}</div>
        <div style="margin:6px 0">${(s.deployments || []).map(d => `<span class="pill ${d.ready >= d.desired && d.desired ? 'pill-success' : 'pill-neutral'}" style="font-size:10px;margin-right:4px">${esc(d.role)} ${d.ready}/${d.desired}</span>`).join('') || 'no deployments'}</div>
        ${s.hosts && s.hosts.length ? `<div>Hosts: ${s.hosts.map(esc).join(', ')}</div>` : ''}
        <details style="margin-top:8px"><summary style="cursor:pointer">values.yaml (secret-free)</summary>
          <pre style="max-height:320px;overflow:auto;font-size:11px;background:var(--bg-input);padding:8px;border-radius:var(--radius)">${esc(s.values_yaml || '(no record)')}</pre></details>`;
      await openModal({ title: `Release ${release}`, body, confirmLabel: 'Close', cancelLabel: '' });
      return;
    }
    if (act === 'adopt') {
      const ok = await openModal({ title: `Adopt ${release}?`, body: `Reads the release's computed values from namespace ${esc(ns || '')} and records its topology. Nothing on the cluster changes; inline secrets in the values are not stored.`, confirmLabel: 'Adopt' });
      if (!ok) return;
      const r = await post(`${base}/adopt`, { namespace: ns || '' });
      toast.success(`Adopted ${release}: ${r.summary}${r.url ? ` at ${r.url}` : ''}. Register it to manage it as an instance.`);
      renderReleases(c);
      return;
    }
    if (act === 'register') {
      const body = document.createElement('div');
      body.innerHTML = `<p style="font-size:12px;color:var(--text-secondary);margin:0 0 8px">Complete n8n's owner setup on the instance, create an API key under Settings &rsaquo; n8n API, and paste it here.</p>
        <input id="tg-reg-key" class="input" style="width:100%;box-sizing:border-box" placeholder="n8n API key">
        <input id="tg-reg-url" class="input" style="width:100%;box-sizing:border-box;margin-top:6px" placeholder="URL (blank = ingress host)">`;
      const ok = await openModal({ title: `Register ${release} as an instance`, body, confirmLabel: 'Register' });
      if (!ok) return;
      const key = (document.getElementById('tg-reg-key') || {}).value || '';
      const url = (document.getElementById('tg-reg-url') || {}).value || '';
      const r = await post(`${base}/register`, { api_key: key.trim(), url: url.trim(), name: release });
      toast.success(r.updated ? 'Instance record updated' : 'Instance registered');
      return;
    }
    if (act === 'rollback') {
      const body = document.createElement('div');
      body.innerHTML = `<input id="tg-rb-rev" class="input" style="width:100%;box-sizing:border-box" placeholder="Revision number (0 = previous)">`;
      const ok = await openModal({ title: `Rollback ${release}`, body, confirmLabel: 'Rollback' });
      if (!ok) return;
      const rev = parseInt((document.getElementById('tg-rb-rev') || {}).value || '0', 10) || 0;
      const r = await post(`${base}/rollback`, { revision: rev });
      toast.success(`Rollback started (deploy ${r.deploy_id}); watch Containers for progress.`);
      return;
    }
    if (act === 'uninstall') {
      const ok = await openModal({ title: `Uninstall ${release}?`, body: 'helm uninstall --keep-history. Secrets are left in place. The chart-managed PVCs are deleted with the release, so a SQLite database and the sandbox API state are lost unless backed up first.', confirmLabel: 'Uninstall' });
      if (!ok) return;
      const r = await del(base);
      toast.success(`Uninstall started (deploy ${r.deploy_id}).`);
      setTimeout(() => renderReleases(c), 3000);
    }
  } catch (e) {
    toast.error(e.message);
  }
}
