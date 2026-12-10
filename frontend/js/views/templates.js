/**
 * Templates view: versioned workflow templates rolled out to many instances.
 *
 * Tabs:
 *   Templates  list, then one template: versions, every deployed copy with its
 *              sync status, the diff of a copy against the template, and the
 *              rollout wizard (targets and groups, preflight, run, progress).
 *   Rollouts   history; each rollout rolls back as a whole.
 *   Groups     named sets of instances, or of projects on them, to target together.
 *
 * A target is an instance, or one n8n project on it: a template has one copy per
 * (instance, project). Its key is the instance id, or "<instance id>:<project id>".
 *
 * Local edits on a copy are allowed. The point of this view is that they are
 * never hidden: each copy shows how many changes it carries, and its diff lists
 * every node and field that differs from the template version it got.
 */

import { get, post, put, del } from '../api.js';
import { esc, attr, safeUrl } from '../lib/html.js';
import { filterBar, wireFilter, filterState, searchText, parseCsv, toCsv, fromCsvCell, download, THRESHOLD, EXPORT_MARK } from '../lib/listfilter.js';
import { toast } from '../components/toast.js';

// A link to a workflow in its n8n editor, or nothing when the address is unknown.
function n8nLink(url, label = 'Open in n8n ↗') {
  if (!url || !safeUrl(url)) return '';
  return ` <a class="tpl-n8n" href="${attr(safeUrl(url))}" target="_blank" rel="noopener" style="font-size:11px;color:var(--accent-text);white-space:nowrap">${esc(label)}</a>`;
}

let _root = null;
let _tab = 'templates';
let _instances = [];        // [{id, name, groups}]
let _groups = [];
let _current = null;        // template detail payload
let _mapSeq = 0;             // unique ids for diff maps
let _openLink = null;       // link id whose diff is open
let _pollTimer = null;

const STATUS = {
  in_sync: { label: 'In sync', color: 'var(--success)', icon: '&#128274;' },
  modified: { label: 'Local changes', color: 'var(--warning)', icon: '&#9998;' },
  update_available: { label: 'Update available', color: 'var(--info)', icon: '&#8593;' },
  diverged: { label: 'Local changes + update', color: 'var(--warning)', icon: '&#9888;' },
  missing: { label: 'Missing', color: 'var(--error)', icon: '&#10005;' },
  error: { label: 'Unreadable', color: 'var(--error)', icon: '!' },
  unknown: { label: 'Not checked', color: 'var(--text-secondary)', icon: '&#8230;' },
};

const CHANGE_COLOR = {
  added: 'var(--success)', removed: 'var(--error)', modified: 'var(--warning)', unchanged: 'var(--border-mid)',
};

const enc = encodeURIComponent;
const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;

// ── Targets: n8n projects on an instance ────────────────────────────────────
// A copy goes only where it is picked. Ticking an instance picks all of its team projects;
// PERSONAL picks the API key owner's personal project (a copy with project '').

const PERSONAL = 'personal';
const PERSONAL_NAME = 'Personal project';
const ALL_TEAM = 'all team projects';
const tKey = (iid, pid) => (pid && pid !== PERSONAL ? `${iid}:${pid}` : iid);
const instName = (iid) => (_instances.find(i => i.id === iid) || {}).name || iid;
const tLabel = (name, pname, pid) => (pid && pid !== PERSONAL ? `${name} › ${pname || pid}` : `${name} › personal`);
const linkKey = (lk) => tKey(lk.instance_id, lk.project_id);
const _projects = {};       // instance id -> {projects: [{id, name, type}] | null, note}

async function projectsOf(iid) {
  if (!_projects[iid]) {
    try { _projects[iid] = await get(`/api/templates/instances/${enc(iid)}/projects`); }
    catch (e) { return { projects: null, note: e.message }; }
  }
  return _projects[iid];
}

/**
 * Fill `el` with a checkbox per n8n project on instance `iid` (class `cls`).
 * `checked`: project ids to tick (PERSONAL for the personal project); `info(pid)`: extra HTML
 * after a project (status); `disabled(pid)`: a reason to grey a project out, or ''.
 * The list is the instance's team projects plus one "Personal project" entry: the API key
 * owner's, where n8n puts a workflow created without a project. Other users' personal
 * projects are not offered. The personal entry is there even when the team projects cannot
 * be listed (Community edition, or a key without the project:list scope).
 * Returns true when the team projects loaded (only then do their checkboxes stand for them).
 */
async function fillProjects(el, iid, cls, checked = new Set(), info = () => '', disabled = () => '') {
  el.innerHTML = '<div style="font-size:12px;color:var(--text-secondary);padding:4px 0">Loading projects…</div>';
  const r = await projectsOf(iid);
  const row = (id, name, extra = '') => {
    const why = disabled(id);
    return `<label style="display:flex;gap:8px;align-items:center;margin:0;padding:3px 0;font-size:12px${why ? ';opacity:.6' : ''}" ${why ? `title="${attr(why)}"` : ''}>
      <input type="checkbox" class="${attr(cls)}" data-inst="${attr(iid)}" data-name="${attr(name)}" value="${attr(id)}" style="width:auto;margin:0" ${checked.has(id) && !why ? 'checked' : ''} ${why ? 'disabled' : ''}>
      <span style="flex:1">${esc(name)}${extra}</span>${info(id)}</label>`;
  };
  const team = (r.projects || []).filter(p => p.type !== 'personal');
  const head = r.projects
    ? (team.length ? '' : '<div style="font-size:12px;color:var(--text-secondary);padding:4px 0">No team projects.</div>')
    : `<div style="font-size:12px;color:var(--warning);padding:4px 0">${esc(r.note || 'This instance cannot list projects.')}</div>`;
  el.innerHTML = head + team.map(p => row(p.id, p.name)).join('')
    + row(PERSONAL, PERSONAL_NAME, ' <span style="color:var(--text-secondary)">(the API key owner\'s)</span>');
  return !!r.projects;
}

/** A Projects toggle under an instance row: opens the project list once, then shows and hides it. */
function wireProjectToggles(root, btnCls, fill) {
  root.querySelectorAll(`.${btnCls}`).forEach(b => b.addEventListener('click', async (e) => {
    e.preventDefault();
    e.stopPropagation();
    const el = root.querySelector(`#${b.dataset.box}`);
    if (el.dataset.loaded) { el.hidden = !el.hidden; b.textContent = el.hidden ? 'Projects ▸' : 'Projects ▾'; return; }
    el.dataset.loaded = '1';
    el.hidden = false;
    b.textContent = 'Projects ▾';
    if (await fill(el, b.dataset.inst)) el.dataset.listed = '1';
    el.dataset.shown = '1';      // rendered: its checkboxes (the personal entry at least) are on the page
  }));
}

export async function render(container) {
  _root = container;
  stopPoll();
  // Opened from a workflow badge or the Overview card: go straight to that template and copy.
  const opts = window.__viewOpts || null;
  window.__viewOpts = null;
  container.innerHTML = `
    <div class="section-header">
      <div>
        <h2 class="section-title">Templates</h2>
        <span style="font-size:12px;color:var(--text-secondary)">Publish a workflow once, roll it out to many instances and groups, and see every local change against the template.</span>
      </div>
    </div>
    <div style="display:flex;gap:4px;border-bottom:1px solid var(--border-dim);margin-bottom:16px">
      <button class="tab-btn" data-tab="templates" type="button">Templates</button>
      <button class="tab-btn" data-tab="rollouts" type="button">Rollouts</button>
      <button class="tab-btn" data-tab="groups" type="button">Groups</button>
    </div>
    <div id="tpl-body"></div>`;
  container.querySelectorAll('.tab-btn').forEach(b => b.addEventListener('click', () => switchTab(b.dataset.tab)));
  await loadInstances();
  if (opts?.templateId) {
    _tab = 'templates';
    _root.querySelectorAll('.tab-btn').forEach(b => b.classList.toggle('active', b.dataset.tab === 'templates'));
    await openTemplate(opts.templateId);
    if (opts.linkId) await showLinkDiff(opts.linkId);
    return;
  }
  switchTab(_tab);
}

async function loadInstances() {
  try {
    const [i, g] = await Promise.all([get('/api/templates/instances'), get('/api/templates/groups')]);
    _instances = i.instances || [];
    _groups = g.groups || [];
  } catch (e) {
    _instances = [];
    _groups = [];
  }
}

function body() { return _root.querySelector('#tpl-body'); }

function switchTab(tab) {
  _tab = tab;
  stopPoll();
  _root.querySelectorAll('.tab-btn').forEach(b => b.classList.toggle('active', b.dataset.tab === tab));
  if (tab === 'templates') renderTemplateList();
  else if (tab === 'rollouts') renderRolloutList();
  else renderGroups();
}

function stopPoll() { if (_pollTimer) { clearTimeout(_pollTimer); _pollTimer = null; } }

function badge(status, extra = '') {
  const s = STATUS[status] || STATUS.unknown;
  return `<span style="display:inline-flex;align-items:center;gap:6px;font-size:12px;padding:2px 8px;border-radius:var(--radius-full);border:1px solid ${s.color};color:${s.color};white-space:nowrap">${s.icon} ${esc(s.label)}${extra ? ` <span style="color:var(--text-secondary)">${esc(extra)}</span>` : ''}</span>`;
}

function chip(text) {
  return `<span style="font-size:11px;padding:1px 6px;border-radius:var(--radius);background:var(--bg-input);color:var(--text-secondary)">${esc(text)}</span>`;
}

function errBox(msg) {
  return `<div class="card" style="padding:12px;color:var(--error)">${esc(msg)}</div>`;
}

// ── Template list ────────────────────────────────────────────────────────────

async function renderTemplateList() {
  _current = null;
  const el = body();
  el.innerHTML = '<div class="spinner"></div>';
  let rows = [];
  try {
    rows = (await get('/api/templates')).templates || [];
  } catch (e) {
    el.innerHTML = errBox(`Failed to load templates: ${e.message}`);
    return;
  }
  el.innerHTML = `
    <div style="display:flex;justify-content:flex-end;margin-bottom:12px">
      <button class="btn btn-sm btn-accent" id="tpl-new" type="button">New template</button>
    </div>
    <div id="tpl-new-form"></div>
    ${rows.length ? `
    <div class="card" style="padding:0;overflow:auto">
      <table class="data-table" style="width:100%;font-size:13px">
        <thead><tr><th>Template</th><th>Source</th><th>Latest</th><th>Copies</th><th>Sync</th></tr></thead>
        <tbody>
          ${rows.map(t => `
            <tr class="tpl-row" data-id="${attr(t.id)}" style="cursor:pointer">
              <td><strong>${esc(t.name)}</strong>${t.description ? `<div style="font-size:11px;color:var(--text-secondary)">${esc(t.description)}</div>` : ''}</td>
              <td>${esc(t.source_instance_name)}</td>
              <td>v${esc(t.latest_version)}</td>
              <td>${esc(t.link_count)}</td>
              <td style="display:flex;gap:6px;flex-wrap:wrap">
                ${t.in_sync ? badge('in_sync', String(t.in_sync)) : ''}
                ${t.modified ? badge('modified', String(t.modified)) : ''}
                ${t.behind ? badge('update_available', String(t.behind)) : ''}
                ${t.missing ? badge('missing', String(t.missing)) : ''}
                ${!t.link_count ? '<span style="font-size:12px;color:var(--text-secondary)">Not deployed yet</span>' : ''}
              </td>
            </tr>`).join('')}
        </tbody>
      </table>
    </div>` : `<div class="empty-state" style="padding:32px"><p>No templates yet. Create one from a workflow on any instance, then roll it out.</p></div>`}`;
  el.querySelector('#tpl-new').addEventListener('click', renderNewForm);
  el.querySelectorAll('.tpl-row').forEach(r => r.addEventListener('click', () => openTemplate(r.dataset.id)));
}

function instanceOptions(selected = '') {
  return _instances.map(i => `<option value="${attr(i.id)}" ${i.id === selected ? 'selected' : ''}>${esc(i.name)}</option>`).join('');
}

function renderNewForm() {
  const box = body().querySelector('#tpl-new-form');
  box.innerHTML = `
    <div class="card" style="padding:16px;margin-bottom:16px">
      <strong style="font-size:14px">New template</strong>
      <p style="font-size:12px;color:var(--text-secondary);margin:4px 0 12px">The workflow is captured as v1. Later edits on the source become new versions only when you publish them.</p>
      <div style="display:flex;gap:12px;flex-wrap:wrap;align-items:flex-end">
        <label style="flex:1;min-width:200px;margin:0"><span style="font-size:12px;color:var(--text-secondary)">Source instance</span>
          <select id="tpl-src">${instanceOptions()}</select></label>
        <label style="flex:2;min-width:240px;margin:0"><span style="font-size:12px;color:var(--text-secondary)">Workflow</span>
          <select id="tpl-wf"><option value="">Loading…</option></select></label>
      </div>
      <div style="display:flex;gap:12px;flex-wrap:wrap;margin-top:12px">
        <label style="flex:1;min-width:200px;margin:0"><span style="font-size:12px;color:var(--text-secondary)">Template name</span>
          <input id="tpl-name" maxlength="120"></label>
        <label style="flex:2;min-width:240px;margin:0"><span style="font-size:12px;color:var(--text-secondary)">Description (optional)</span>
          <input id="tpl-desc" maxlength="1000"></label>
      </div>
      <div style="display:flex;gap:8px;justify-content:flex-end;margin-top:12px">
        <button class="btn btn-sm btn-ghost" id="tpl-cancel" type="button">Cancel</button>
        <button class="btn btn-sm btn-primary" id="tpl-create" type="button">Create template</button>
      </div>
    </div>`;
  const src = box.querySelector('#tpl-src');
  const wf = box.querySelector('#tpl-wf');
  const name = box.querySelector('#tpl-name');
  const load = async () => {
    wf.innerHTML = '<option value="">Loading…</option>';
    try {
      const d = await get(`/api/promote/workflows/${enc(src.value)}`);
      const wfs = d.workflows || [];
      wf.innerHTML = wfs.length
        ? wfs.map(w => `<option value="${attr(w.id)}" data-name="${attr(w.name)}">${esc(w.name)}</option>`).join('')
        : '<option value="">No workflows on this instance</option>';
      if (!name.value && wfs.length) name.value = wfs[0].name;
    } catch (e) {
      wf.innerHTML = `<option value="">${esc(e.message)}</option>`;
    }
  };
  src.addEventListener('change', load);
  wf.addEventListener('change', () => { name.value = wf.selectedOptions[0]?.dataset.name || name.value; });
  box.querySelector('#tpl-cancel').addEventListener('click', () => { box.innerHTML = ''; });
  box.querySelector('#tpl-create').addEventListener('click', async (ev) => {
    if (!wf.value || !name.value.trim()) { toast('Pick a workflow and give the template a name.', 'warning'); return; }
    ev.target.disabled = true;
    try {
      const t = await post('/api/templates', {
        name: name.value.trim(), description: box.querySelector('#tpl-desc').value,
        source_instance_id: src.value, source_workflow_id: wf.value,
      });
      toast(`Template '${t.name}' created as v1`, 'success');
      openTemplate(t.id);
    } catch (e) {
      toast(e.message, 'error');
      ev.target.disabled = false;
    }
  });
  if (_instances.length) load();
}

// ── One template ─────────────────────────────────────────────────────────────

async function openTemplate(id) {
  stopPoll();
  _openLink = null;
  const el = body();
  el.innerHTML = '<div class="spinner"></div>';
  try {
    _current = await get(`/api/templates/${enc(id)}`);
  } catch (e) {
    el.innerHTML = errBox(`Failed to load template: ${e.message}`);
    return;
  }
  renderTemplate();
}

function renderTemplate() {
  const { template: t, versions, links } = _current;
  const el = body();
  el.innerHTML = `
    <button class="btn btn-sm btn-ghost" id="tpl-back" type="button">&larr; All templates</button>
    <div class="card" style="padding:16px;margin-top:12px">
      <div style="display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap;align-items:flex-start">
        <div>
          <h3 style="margin:0;font-size:18px;font-weight:500">${esc(t.name)} <span style="font-size:13px;color:var(--text-secondary)">v${esc(t.latest_version)}</span></h3>
          ${t.description ? `<div style="font-size:12px;color:var(--text-secondary);margin-top:2px">${esc(t.description)}</div>` : ''}
          <div style="font-size:12px;color:var(--text-secondary);margin-top:6px">Source: ${esc(t.source_instance_name)}, workflow ${esc(t.source_workflow_id)}${n8nLink(t.source_workflow_url)}</div>
          <div id="tpl-source-status" style="font-size:12px;margin-top:6px;color:var(--text-secondary)">Checking the source…</div>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap">
          <button class="btn btn-sm btn-ghost" id="tpl-refresh" type="button">Refresh status</button>
          <button class="btn btn-sm btn-primary" id="tpl-publish" type="button">Publish new version</button>
          <button class="btn btn-sm btn-accent" id="tpl-deploy" type="button">Roll out</button>
        </div>
      </div>
      <div id="tpl-publish-form"></div>
    </div>
    <div class="card" style="padding:16px;margin-top:16px" id="tpl-contents">${contentsCard(t, _current.contents || {})}</div>
    <div class="card" style="padding:16px;margin-top:16px" id="tpl-params">${paramsCard(t)}</div>
    <div id="tpl-rollout" style="margin-top:16px"></div>
    <div class="card" style="padding:0;margin-top:16px;overflow:auto">
      <div style="padding:12px 16px;display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap">
        <strong style="font-size:14px">Deployed copies</strong>
        <span style="font-size:12px;color:var(--text-secondary)">${statusSummary(links)}</span>
      </div>
      ${links.length ? `<div style="padding:0 16px">${filterBar('copies', links.length, {
        placeholder: 'Search instances, projects or groups', statuses: COPY_FILTERS })}</div>
      <table class="data-table" style="width:100%;font-size:13px">
        <thead><tr><th>Instance › project</th><th>Version</th><th>Sync</th><th>What differs</th><th></th></tr></thead>
        <tbody>${links.map(linkRow).join('')}</tbody>
      </table>` : '<div class="empty-state" style="padding:20px"><p>Not deployed anywhere yet. Use Roll out.</p></div>'}
    </div>
    <div id="tpl-diff" style="margin-top:16px"></div>
    <div class="card" style="padding:16px;margin-top:16px">
      <strong style="font-size:14px">Versions</strong>
      <div style="margin-top:8px">${versions.map(v => `
        <div style="display:flex;gap:12px;align-items:center;padding:6px 0;border-bottom:1px solid var(--border-dim);font-size:13px">
          <span style="min-width:40px">v${esc(v.version)}</span>
          <span style="flex:1">${esc(v.note || '')}</span>
          <span style="font-size:11px;color:var(--text-secondary)">${esc(v.created_at)}</span>
          ${v.version > 1 ? `<button class="btn btn-sm btn-ghost tpl-vdiff" data-v="${attr(v.version)}" type="button">Changes from v${esc(v.version - 1)}</button>` : ''}
        </div>`).join('')}
      </div>
    </div>
    <div style="margin-top:16px;display:flex;justify-content:flex-end">
      <button class="btn btn-sm btn-ghost" id="tpl-delete" type="button" style="color:var(--error)">Delete template</button>
    </div>`;

  el.querySelector('#tpl-back').addEventListener('click', renderTemplateList);
  el.querySelector('#tpl-refresh').addEventListener('click', async (ev) => {
    ev.target.disabled = true;
    try { await post(`/api/templates/${enc(t.id)}/refresh`, {}); await openTemplate(t.id); } catch (e) { toast(e.message, 'error'); ev.target.disabled = false; }
  });
  el.querySelector('#tpl-publish').addEventListener('click', renderPublishForm);
  el.querySelector('#tpl-params-edit').addEventListener('click', renderParamsEditor);
  el.querySelector('#tpl-bundle-save')?.addEventListener('click', ev => saveBundleOptions(ev.target, t));
  el.querySelector('#tpl-deploy').addEventListener('click', () => renderRolloutWizard());
  el.querySelector('#tpl-delete').addEventListener('click', async () => {
    if (!confirm(`Delete template '${t.name}'? Deployed workflows stay on their instances; they stop being tracked.`)) return;
    try { await del(`/api/templates/${enc(t.id)}`); toast('Template deleted', 'success'); renderTemplateList(); } catch (e) { toast(e.message, 'error'); }
  });
  el.querySelectorAll('.tpl-vdiff').forEach(b => b.addEventListener('click', () => showVersionDiff(Number(b.dataset.v))));
  el.querySelectorAll('[data-act]').forEach(b => b.addEventListener('click', () => linkAction(b.dataset.act, b.dataset.link)));
  wireFilter(el, 'copies', 'tbody tr.lk-row');
  loadSourceStatus(t);
}

// ── What a template carries: called workflows, error workflow, Data Tables ──

const ROLE_LABEL = { sub: 'called workflow', error: 'error workflow' };
const ERR_POLICY = [['instance', "The instance's own error handler"], ['bundle', "The template's error workflow, deployed with it"],
  ['none', 'No error workflow']];

function contentsCard(t, contents) {
  const o = t.bundle || {};
  const members = contents.members || [];
  const tables = contents.tables || [];
  return `
    <div><strong style="font-size:14px">Workflows in this template</strong>
      <div style="font-size:12px;color:var(--text-secondary);margin-top:2px">The workflows the root calls (Execute Workflow, Call n8n Workflow tool) and the Data Tables its nodes use travel with it. Each copy gets its own, with ids rewritten, and a rollout writes all of them or none.</div></div>
    <table class="data-table" style="width:100%;font-size:12px;margin-top:10px">
      <thead><tr><th>Workflow</th><th>Role</th></tr></thead>
      <tbody>
        <tr><td><strong style="font-weight:500">${esc(contents.root_name || t.name)}</strong>${n8nLink(t.source_workflow_url, 'n8n ↗')}</td><td>${chip('root')}</td></tr>
        ${members.map(m => `<tr><td>${esc(m.name || m.key)}${n8nLink(m.workflow_url, 'n8n ↗')}</td><td>${chip(ROLE_LABEL[m.role] || m.role)}</td></tr>`).join('')}
        ${tables.map(x => `<tr><td>${esc(x.name || x.key)} <span style="color:var(--text-secondary)">(${plural(x.columns, 'column')})</span></td><td>${chip('data table')}</td></tr>`).join('')}
      </tbody>
    </table>
    <div style="display:flex;gap:16px;flex-wrap:wrap;align-items:flex-end;margin-top:12px;font-size:12px">
      <label style="display:flex;gap:6px;align-items:center;margin:0"><input type="checkbox" id="tpl-b-subs" style="width:auto;margin:0" ${o.include_subworkflows ? 'checked' : ''}> Include called workflows</label>
      <label style="display:flex;gap:6px;align-items:center;margin:0"><input type="checkbox" id="tpl-b-tables" style="width:auto;margin:0" ${o.data_tables ? 'checked' : ''}> Include Data Tables</label>
      <label style="margin:0"><span style="font-size:11px;color:var(--text-secondary)">Copies' error workflow</span>
        <select id="tpl-b-err">${ERR_POLICY.map(([v, l]) => `<option value="${attr(v)}" ${o.error_workflow === v ? 'selected' : ''}>${esc(l)}</option>`).join('')}</select></label>
      <button class="btn btn-sm btn-ghost" id="tpl-bundle-save" type="button">Save</button>
      <span style="color:var(--text-secondary)">Applies from the next published version.</span>
    </div>`;
}

async function saveBundleOptions(btn, t) {
  const root = body();
  const req = { include_subworkflows: root.querySelector('#tpl-b-subs').checked,
    data_tables: root.querySelector('#tpl-b-tables').checked, error_workflow: root.querySelector('#tpl-b-err').value };
  btn.disabled = true;
  try {
    await put(`/api/templates/${enc(t.id)}/bundle`, req);
    toast('Saved. Publish a new version to apply it.', 'success');
    t.bundle = req;
  } catch (e) {
    toast(e.message, 'error');
  }
  btn.disabled = false;
}

function memberChanges(d) {
  const ms = (d.members || []).filter(m => m.missing || m.total);
  if (!ms.length) return '';
  return ms.map(m => m.missing
    ? `<p style="font-size:12px;color:var(--error);margin:12px 0 0">'${esc(m.name)}', a workflow of this template, was deleted on this instance. Roll out again to recreate it.</p>`
    : `<div style="margin-top:12px">${n8nLink(m.workflow_url, `Open '${m.name}' in n8n ↗`)}${diffBlock(m.diff, `'${m.name}': local changes`, true)}</div>`).join('');
}

function memberUpdates(d) {
  const ups = d.member_updates || [];
  if (!ups.length) return '';
  return `<div style="margin-top:12px">${ups.map(u => u.change === 'modified'
    ? diffBlock(u.diff, `What v${d.latest_version} would change in '${u.name}'`)
    : `<p style="font-size:12px;margin:6px 0 0">v${esc(d.latest_version)} ${u.change === 'added' ? 'adds' : 'no longer includes'} '${esc(u.name)}'${u.change === 'removed' ? ' (the copy here is left in place)' : ''}.</p>`).join('')}</div>`;
}

const ERR_SRC_HELP = 'Its error workflow is an id from the source instance, so its errors go nowhere here. '
  + 'Its next update sets this instance\'s own error handler (or none, if it has none).';

const COPY_FILTERS = [['', 'Every copy'], ['changed', 'With local changes'], ['behind', 'Update available'],
  ['in_sync', 'In sync'], ['missing', 'Missing'], ['error', 'Unreadable'], ['pinned', 'Pinned'],
  ['errsrc', 'Error workflow from source']];

// The copy holds the source instance's error workflow id, which means nothing on its own instance.
const errFromSource = lk => !!(lk.status_detail || {}).error_workflow_from_source;

function linkTags(lk) {
  const tags = [lk.status || 'unknown'];
  if (lk.version < lk.latest_version) tags.push('behind');
  if (lk.change_count || ['modified', 'diverged'].includes(lk.status)) tags.push('changed');
  if (lk.pinned) tags.push('pinned');
  if (errFromSource(lk)) tags.push('errsrc');
  return tags.join(' ');
}

/** "1005 copies" for a few; with a fleet, how many are in each state. */
function statusSummary(links) {
  const n = `${links.length} ${links.length === 1 ? 'copy' : 'copies'}`;
  if (links.length < THRESHOLD) return n;
  const by = {};
  links.forEach(l => { by[l.status || 'unknown'] = (by[l.status || 'unknown'] || 0) + 1; });
  const order = ['in_sync', 'modified', 'diverged', 'update_available', 'missing', 'error', 'unknown'];
  return `${n}: ` + order.filter(k => by[k]).map(k =>
    `<span style="color:${(STATUS[k] || STATUS.unknown).color}">${by[k]} ${esc((STATUS[k] || STATUS.unknown).label.toLowerCase())}</span>`).join(' &middot; ');
}

function linkRow(lk) {
  const behind = lk.version < lk.latest_version;
  const detail = lk.status_detail || {};
  const changes = lk.change_count ? `${plural(lk.change_count, 'local change')}` : '';
  return `
    <tr class="lk-row" data-search="${attr(searchText(lk.instance_name, lk.project_name || '', ...(lk.groups || [])))}" data-status="${attr(linkTags(lk))}">
      <td><strong>${esc(tLabel(lk.instance_name, lk.project_name, lk.project_id))}</strong>${n8nLink(lk.workflow_url, 'n8n ↗')}
        <div style="display:flex;gap:4px;flex-wrap:wrap;margin-top:2px">${(lk.groups || []).map(chip).join('')}${lk.pinned ? chip('pinned') : ''}${(lk.members || []).length ? `<span title="${attr(lk.members.map(m => m.name).join(', '))}">${chip(`+${plural(lk.members.length, 'workflow')}`)}</span>` : ''}${valuesChip(lk)}${errFromSource(lk) ? `<span title="${attr(ERR_SRC_HELP)}">${chip('error workflow from source')}</span>` : ''}</div></td>
      <td>v${esc(lk.version)}${behind ? ` <span style="font-size:11px;color:var(--info)">(v${esc(lk.latest_version)} available)</span>` : ''}</td>
      <td>${badge(lk.status, changes)}</td>
      <td style="font-size:12px;color:var(--text-secondary);max-width:280px">${esc(detail.summary && detail.summary !== 'no changes' ? detail.summary : detail.message || (lk.status === 'in_sync' ? 'Matches the template' : ''))}
        ${lk.checked_at ? `<div style="font-size:11px">checked ${esc(lk.checked_at)}</div>` : ''}</td>
      <td style="white-space:nowrap;text-align:right">
        <button class="btn btn-sm btn-ghost" data-act="diff" data-link="${attr(lk.id)}" type="button">Show diff</button>
        ${behind ? `<button class="btn btn-sm btn-primary" data-act="merge" data-link="${attr(lk.id)}" type="button" title="Apply the template's changes and keep the local ones">Update</button>` : ''}
        <button class="btn btn-sm btn-ghost" data-act="${lk.pinned ? 'unpin' : 'pin'}" data-link="${attr(lk.id)}" type="button">${lk.pinned ? 'Unpin' : 'Pin'}</button>
      </td>
    </tr>`;
}

async function loadSourceStatus(t) {
  const el = body().querySelector('#tpl-source-status');
  if (!el) return;
  try {
    const s = await get(`/api/templates/${enc(t.id)}/source`);
    if (!s.ok) { el.innerHTML = `<span style="color:var(--error)">${esc(s.error)}</span>`; return; }
    if (!s.unpublished_changes) { el.innerHTML = `<span style="color:var(--success)">Source matches v${esc(t.latest_version)}.</span>`; return; }
    el.innerHTML = `<span style="color:var(--warning)">The source has unpublished changes: ${esc(s.summary)}.</span> <a href="#" id="tpl-src-diff">View</a>`;
    el.querySelector('#tpl-src-diff').addEventListener('click', (ev) => {
      ev.preventDefault();
      body().querySelector('#tpl-diff').innerHTML = `
        <div class="card" style="padding:16px">
          <div style="display:flex;justify-content:space-between"><strong style="font-size:14px">Source compared with v${esc(t.latest_version)}</strong>
          <button class="btn btn-sm btn-ghost tpl-close" type="button">Close</button></div>
          ${diffBlock(s.diff, 'In the source, not yet published')}
        </div>`;
      bindClose();
    });
  } catch (e) {
    el.textContent = `Could not check the source: ${e.message}`;
  }
}

function renderPublishForm() {
  const t = _current.template;
  const box = body().querySelector('#tpl-publish-form');
  box.innerHTML = `
    <div style="display:flex;gap:8px;align-items:flex-end;margin-top:12px;flex-wrap:wrap">
      <label style="flex:1;min-width:240px;margin:0"><span style="font-size:12px;color:var(--text-secondary)">What changed in v${esc(t.latest_version + 1)} (optional)</span>
        <input id="tpl-note" maxlength="500"></label>
      <button class="btn btn-sm btn-primary" id="tpl-publish-go" type="button">Publish v${esc(t.latest_version + 1)}</button>
    </div>`;
  box.querySelector('#tpl-publish-go').addEventListener('click', async (ev) => {
    ev.target.disabled = true;
    try {
      const r = await post(`/api/templates/${enc(t.id)}/versions`, { note: box.querySelector('#tpl-note').value });
      toast(`Published v${r.version}. Copies on older versions now show an update.`, 'success');
      if ((r.stale_parameters || []).length) toast(`Not in v${r.version} any more, so not applied: ${r.stale_parameters.join(', ')}. Edit the parameters.`, 'warning');
      openTemplate(t.id);
    } catch (e) {
      toast(e.message, 'error');
      ev.target.disabled = false;
    }
  });
}

async function showVersionDiff(v) {
  const t = _current.template;
  const box = body().querySelector('#tpl-diff');
  box.innerHTML = '<div class="spinner"></div>';
  try {
    const d = await get(`/api/templates/${enc(t.id)}/versions/${v}?against=${v - 1}`);
    box.innerHTML = `
      <div class="card" style="padding:16px">
        <div style="display:flex;justify-content:space-between"><strong style="font-size:14px">v${esc(v)} compared with v${esc(v - 1)}</strong>
        <button class="btn btn-sm btn-ghost tpl-close" type="button">Close</button></div>
        ${diffBlock(d.diff, `Changed in v${v}`)}
      </div>`;
    bindClose();
    box.scrollIntoView({ behavior: 'smooth', block: 'start' });
  } catch (e) {
    box.innerHTML = errBox(e.message);
  }
}

function bindClose() {
  body().querySelectorAll('.tpl-close').forEach(b => b.addEventListener('click', () => {
    body().querySelector('#tpl-diff').innerHTML = '';
    _openLink = null;
  }));
}

async function linkAction(act, linkId) {
  const t = _current.template;
  try {
    if (act === 'diff') return showLinkDiff(linkId);
    if (act === 'pin' || act === 'unpin') {
      await post(`/api/templates/links/${enc(linkId)}/pin`, { pinned: act === 'pin' });
      toast(act === 'pin' ? 'Pinned: rollouts will skip this copy' : 'Unpinned', 'success');
      return openTemplate(t.id);
    }
    if (act === 'fixerr') {
      // An update in merge mode: local changes stay, and the error workflow is set from this instance.
      const r = await post(`/api/templates/links/${enc(linkId)}/update`, { mode: 'merge' });
      const row = (r.targets || [])[0] || {};
      toast(`${row.status === 'succeeded' ? 'Fixed' : 'Not fixed'}: ${row.message || ''}`, row.status === 'succeeded' ? 'success' : 'warning');
      return openTemplate(t.id);
    }
    if (act === 'merge' || act === 'overwrite') {
      const msg = act === 'merge'
        ? 'Apply the template\'s latest changes to this copy and keep its local changes?'
        : 'Overwrite this copy with the latest template version? Its local changes are replaced (a snapshot is kept, and the rollout can be rolled back).';
      if (!confirm(msg)) return;
      const r = await post(`/api/templates/links/${enc(linkId)}/update`, { mode: act });
      const row = (r.targets || [])[0] || {};
      toast(`${row.status === 'succeeded' ? 'Done' : 'Not updated'}: ${row.message || ''}`, row.status === 'succeeded' ? 'success' : 'warning');
      return openTemplate(t.id);
    }
    if (act === 'adopt') {
      if (!confirm('Publish this copy, local changes included, as the next template version? Other copies will show an update. The source workflow is not changed.')) return;
      const r = await post(`/api/templates/links/${enc(linkId)}/adopt`, {});
      toast(`Published as v${r.version}${r.unmapped_credentials?.length ? `; ${r.unmapped_credentials.length} credential(s) could not be mapped back to the source` : ''}`, 'success');
      return openTemplate(t.id);
    }
    if (act === 'unlink') {
      if (!confirm('Stop tracking this copy? The workflow stays on the instance as it is.')) return;
      await del(`/api/templates/links/${enc(linkId)}`);
      return openTemplate(t.id);
    }
  } catch (e) {
    toast(e.message, 'error');
  }
  return null;
}

async function showLinkDiff(linkId) {
  _openLink = linkId;
  const box = body().querySelector('#tpl-diff');
  if (!box) return;
  box.innerHTML = '<div class="spinner"></div>';
  box.scrollIntoView({ behavior: 'smooth', block: 'start' });
  let d;
  try {
    d = await get(`/api/templates/links/${enc(linkId)}`);
  } catch (e) {
    box.innerHTML = errBox(e.message);
    return;
  }
  const lk = d.link;
  const inst = tLabel(d.instance?.name || lk.instance_id, lk.project_name, lk.project_id);
  if (d.error) {
    box.innerHTML = `<div class="card" style="padding:16px"><div style="display:flex;justify-content:space-between"><strong>${esc(inst)}</strong><button class="btn btn-sm btn-ghost tpl-close" type="button">Close</button></div>
      <p style="color:var(--error)">${esc(d.error)}</p>
      <button class="btn btn-sm btn-ghost" data-act2="unlink" type="button">Stop tracking</button></div>`;
    bindClose();
    box.querySelector('[data-act2]').addEventListener('click', () => linkAction('unlink', linkId));
    return;
  }
  const behind = !!d.update;
  const conflicts = d.merge_conflicts || [];
  const errNote = d.error_workflow?.from_source
    ? `<div style="font-size:12px;color:var(--warning);margin-top:8px">${esc(ERR_SRC_HELP)}</div>` : '';
  box.innerHTML = `
    <div class="card" style="padding:16px">
      <div style="display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap">
        <div><strong style="font-size:15px">${esc(inst)}</strong>
          <span style="font-size:12px;color:var(--text-secondary)">on v${esc(lk.version)}${behind ? `, v${esc(d.latest_version)} available` : ''}</span>${n8nLink(lk.workflow_url)}</div>
        <div style="display:flex;gap:6px;flex-wrap:wrap">
          ${d.local.summary.total || (d.members || []).some(m => m.total) ? '<button class="btn btn-sm btn-ghost" data-act2="adopt" type="button" title="Publish this copy as the next template version">Adopt into template</button>' : ''}
          ${behind ? `<button class="btn btn-sm btn-primary" data-act2="merge" type="button" ${conflicts.length ? 'disabled title="Conflicts below"' : ''}>Update, keep local changes</button>` : ''}
          ${behind || d.local.summary.total || (d.members || []).some(m => m.total || m.missing) ? '<button class="btn btn-sm btn-ghost" data-act2="overwrite" type="button">Overwrite with template</button>' : ''}
          ${d.error_workflow?.from_source && !behind ? '<button class="btn btn-sm btn-ghost" data-act2="fixerr" type="button">Fix error workflow</button>' : ''}
          <button class="btn btn-sm btn-ghost" data-act2="unlink" type="button">Stop tracking</button>
          <button class="btn btn-sm btn-ghost tpl-close" type="button">Close</button>
        </div>
      </div>
      ${errNote}
      ${valuesSection(d.parameters)}
      <div id="tpl-creds"></div>
      ${diffBlock(d.local, `Local changes against v${lk.version}`, true)}
      ${memberChanges(d)}
      ${behind ? `
        <div style="margin-top:20px;padding-top:12px;border-top:1px solid var(--border-dim)">
          ${diffBlock(d.update, `What v${d.latest_version} would change`)}
          ${memberUpdates(d)}
          ${(d.overlap || []).length ? `<p style="font-size:12px;color:var(--warning);margin:8px 0 0">Nodes changed both locally and in the template: ${d.overlap.map(esc).join(', ')}.</p>` : ''}
          ${conflicts.length ? `
            <div style="margin-top:8px;font-size:12px;color:var(--error)">
              ${plural(conflicts.length, 'conflict')} block "keep local changes":
              <ul style="margin:4px 0 0 18px">${conflicts.map(c => `<li>${esc(c.where)}${c.field ? ` &rsaquo; ${esc(c.field)}` : ''}${c.note ? `: ${esc(c.note)}` : ''}</li>`).join('')}</ul>
              Overwrite, or resolve the field on the instance first.
            </div>` : (d.overlap || []).length ? '<p style="font-size:12px;color:var(--success);margin:4px 0 0">They touch different fields, so the update merges cleanly.</p>' : ''}
        </div>` : ''}
    </div>`;
  bindClose();
  box.querySelectorAll('[data-act2]').forEach(b => b.addEventListener('click', () => linkAction(b.dataset.act2, linkId)));
  box.querySelector('#tpl-values-save')?.addEventListener('click', ev => saveCopyValues(ev.target, box, linkId));
  loadCopyCreds(box.querySelector('#tpl-creds'), linkId, lk);
}

async function loadCopyCreds(el, linkId, lk) {
  if (!el) return;
  el.innerHTML = '<div style="font-size:12px;color:var(--text-secondary);margin-top:12px">Reading this instance\'s credentials…</div>';
  let c;
  try {
    c = await get(`/api/templates/links/${enc(linkId)}/credentials`);
  } catch (e) {
    el.innerHTML = `<div style="font-size:12px;color:var(--error);margin-top:12px">Credentials: ${esc(e.message)}</div>`;
    return;
  }
  if (!c.slots.length) { el.innerHTML = ''; return; }
  const inst = c.instance?.name || '';
  const row = (sl) => {
    const state = sl.missing ? `<span style="color:var(--error)">points at a credential that no longer exists</span>`
      : sl.target_id ? `<span style="color:var(--success)">${esc(sl.target_name || sl.target_id)}</span>`
        : '<span style="color:var(--warning)">not set: the node fails until one is picked</span>';
    let picker;
    if (sl.options === null) {
      picker = `<input class="tpl-cred" data-src="${attr(sl.source_id)}" value="${attr(sl.target_id)}" placeholder="credential id on ${attr(inst)}" style="font-family:var(--font-mono)">`;
    } else if (!sl.options.length) {
      picker = `<span style="font-size:12px;color:var(--text-secondary)">No ${esc(sl.cred_type)} credential on ${esc(inst)}. Create one in n8n, then reopen this panel.</span>`;
    } else {
      picker = `<select class="tpl-cred" data-src="${attr(sl.source_id)}">
        ${sl.target_id && !sl.missing ? '' : '<option value="">Pick a credential…</option>'}
        ${sl.options.map(o => `<option value="${attr(o.id)}" ${o.id === sl.target_id ? 'selected' : ''}>${esc(o.name)}</option>`).join('')}</select>`;
    }
    return `<div style="display:grid;grid-template-columns:minmax(200px,1fr) minmax(220px,1fr);gap:10px;align-items:center;padding:6px 0;border-top:1px solid var(--border-dim)">
      <div style="font-size:12px"><strong style="font-weight:500">${esc(sl.source_name || sl.source_id)}</strong> <span style="color:var(--text-secondary)">${esc(sl.cred_type)}</span>
        <div style="font-size:11px;color:var(--text-secondary)">Used by ${esc(sl.nodes.join(', ') || 'no node')}. Now: ${state}</div></div>
      <div>${picker}</div></div>`;
  };
  el.innerHTML = `
    <div style="margin-top:12px;padding:10px 12px;border:1px solid var(--border-dim);border-radius:var(--radius)">
      <div style="display:flex;justify-content:space-between;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:4px">
        <div><span style="font-size:13px;font-weight:500">Credentials</span>
          <span style="font-size:12px;color:var(--text-secondary)">Which credential on ${esc(inst)} each one uses. Never counted as drift.</span></div>
        <button class="btn btn-sm btn-primary" id="tpl-creds-save" type="button">Save and apply to this copy</button>
      </div>
      ${c.listing ? '' : `<div style="font-size:11px;color:var(--warning)">${esc(inst)} does not list its credentials through its API; enter credential ids.</div>`}
      ${c.slots.map(row).join('')}
      ${lk && lk.status_detail && lk.status_detail.active === false ? `
        <label style="display:flex;gap:6px;align-items:center;font-size:12px;margin:8px 0 0"><input type="checkbox" id="tpl-creds-activate" style="width:auto;margin:0"> Activate the copy once every credential is set (it is inactive now)</label>` : ''}
    </div>`;
  el.querySelector('#tpl-creds-save').addEventListener('click', async (ev) => {
    const credentials = {};
    el.querySelectorAll('.tpl-cred').forEach(i => {
      const now = c.slots.find(sl => sl.source_id === i.dataset.src)?.target_id || '';
      if (i.value.trim() && i.value.trim() !== now) credentials[i.dataset.src] = i.value.trim();
    });
    const activate = !!el.querySelector('#tpl-creds-activate')?.checked;
    if (!Object.keys(credentials).length && !activate) { toast('Nothing changed.', 'info'); return; }
    ev.target.disabled = true;
    try {
      const r = await put(`/api/templates/links/${enc(linkId)}/credentials`, { credentials, activate });
      const t = (r.targets || [])[0] || {};
      const ok = t.status === 'succeeded';
      toast(`${ok ? 'Applied' : 'Not applied'}: ${t.message || ''}${t.activated ? ' The copy is active.' : ''}`, ok ? 'success' : 'warning');
      await openTemplate(_current.template.id);
      await showLinkDiff(linkId);
    } catch (e) {
      toast(e.message, 'error');
      ev.target.disabled = false;
    }
  });
}

// ── Diff rendering ───────────────────────────────────────────────────────────

function diffBlock(d, title, isLocal = false) {
  if (!d) return '';
  const s = d.summary;
  if (!s.total) {
    return `<div style="margin-top:12px"><div style="font-size:13px;font-weight:500">${esc(title)}</div>
      <p style="font-size:12px;color:var(--success);margin:4px 0 0">${isLocal ? 'None. The copy matches the template version it got.' : 'No changes.'}</p></div>`;
  }
  const counts = [
    s.nodes_modified && `<span style="color:var(--warning)">${plural(s.nodes_modified, 'node')} modified</span>`,
    s.nodes_added && `<span style="color:var(--success)">${plural(s.nodes_added, 'node')} added</span>`,
    s.nodes_removed && `<span style="color:var(--error)">${plural(s.nodes_removed, 'node')} removed</span>`,
    s.connections_changed && `${plural(s.connections_changed, 'connection')} changed`,
    s.settings_changed && `${plural(s.settings_changed, 'setting')} changed`,
    s.credentials_changed && `<span style="color:var(--warning)">${plural(s.credentials_changed, 'credential')} switched</span>`,
    s.renamed && 'renamed',
  ].filter(Boolean).join(' &middot; ');
  return `
    <div style="margin-top:12px">
      <div style="font-size:13px;font-weight:500">${esc(title)}</div>
      <div style="font-size:12px;margin:4px 0 8px">${counts}</div>
      ${mapSvg(d.map)}
      ${d.name ? `<div style="font-size:12px;margin:8px 0">Name: ${valueSpan(d.name.before, 'before')} &rarr; ${valueSpan(d.name.after, 'after')}</div>` : ''}
      ${d.nodes.map(nodeBlock).join('')}
      ${d.connections.length ? `
        <div style="margin-top:10px;font-size:12px"><div style="color:var(--text-secondary);margin-bottom:4px">Connections</div>
          ${d.connections.map(c => `<div style="color:${CHANGE_COLOR[c.change] || CHANGE_COLOR.modified}">${c.change === 'added' ? '+' : c.change === 'reordered' ? '&harr;' : '&minus;'} ${esc(c.from)}${c.output ? ` (output ${esc(c.output)})` : ''} &rarr; ${esc(c.to)}${c.to_kind != null ? ` (${c.to_kind === 'main' ? '' : `${esc(c.to_kind)} `}input ${esc(c.to_input)})` : ''}${c.change === 'reordered' ? ' (order changed)' : ''}</div>`).join('')}
        </div>` : ''}
      ${d.settings.length ? `
        <div style="margin-top:10px;font-size:12px"><div style="color:var(--text-secondary);margin-bottom:4px">Workflow settings</div>
          ${d.settings.map(fieldRow).join('')}</div>` : ''}
    </div>`;
}

function nodeBlock(n) {
  const color = CHANGE_COLOR[n.change];
  const label = { added: 'added', removed: 'removed', modified: 'modified' }[n.change];
  const shown = n.change === 'modified' ? n.fields : n.fields.filter(f => f.path.startsWith('parameters') || f.path.startsWith('credentials') || f.path === 'type');
  return `
    <details style="border:1px solid var(--border-dim);border-left:3px solid ${color};border-radius:var(--radius);margin-top:6px" ${n.change === 'modified' ? 'open' : ''}>
      <summary style="padding:6px 10px;cursor:pointer;font-size:13px">
        <span style="color:${color}">${esc(label)}</span> <strong style="font-weight:500">${esc(n.name)}</strong>
        <span style="font-size:11px;color:var(--text-secondary)">${esc(shortType(n.type))}${n.change === 'modified' ? `, ${plural(n.fields.length, 'field')}` : ''}</span>
      </summary>
      <div style="padding:4px 10px 8px">${shown.map(fieldRow).join('') || '<span style="font-size:12px;color:var(--text-secondary)">No parameters.</span>'}</div>
    </details>`;
}

function shortType(t) { return String(t || '').replace(/^n8n-nodes-base\./, '').replace(/^@n8n\/n8n-nodes-langchain\./, 'ai: '); }

function fmtVal(v) {
  if (v === null || v === undefined) return '';
  if (typeof v === 'string') return v;
  return JSON.stringify(v);
}

function valueSpan(v, side) {
  const empty = v === null || v === undefined;
  const color = side === 'before' ? 'var(--error)' : 'var(--success)';
  if (empty) return '<span style="color:var(--text-secondary)">(none)</span>';
  let s = fmtVal(v);
  if (s.length > 300) s = `${s.slice(0, 300)}…`;
  return `<code style="font-family:var(--font-mono);font-size:11px;color:${color};background:var(--bg-input);padding:1px 4px;border-radius:var(--radius-sm);word-break:break-all">${esc(s)}</code>`;
}

function fieldRow(f) {
  const path = String(f.path || '').replace(/^parameters\./, '').replace(/^credentials\.(.*)$/, 'credential ($1)');
  if (f.multiline) {
    return `<div style="margin:6px 0;font-size:12px"><div style="color:var(--text-secondary)">${esc(path)}</div>${lineDiff(fmtVal(f.before), fmtVal(f.after))}</div>`;
  }
  return `<div style="display:flex;gap:8px;align-items:baseline;margin:4px 0;font-size:12px;flex-wrap:wrap">
    <span style="color:var(--text-secondary);min-width:120px">${esc(path)}</span>
    ${valueSpan(f.before, 'before')} <span style="color:var(--text-secondary)">&rarr;</span> ${valueSpan(f.after, 'after')}</div>`;
}

/** Line diff for code and prompts: longest common subsequence over lines. */
function lineDiff(a, b) {
  const x = a.split('\n');
  const y = b.split('\n');
  if (x.length * y.length > 250000) {
    return `${valueSpan(a, 'before')}<br>${valueSpan(b, 'after')}`;
  }
  const m = x.length;
  const n = y.length;
  const L = Array.from({ length: m + 1 }, () => new Array(n + 1).fill(0));
  for (let i = m - 1; i >= 0; i--) {
    for (let j = n - 1; j >= 0; j--) L[i][j] = x[i] === y[j] ? L[i + 1][j + 1] + 1 : Math.max(L[i + 1][j], L[i][j + 1]);
  }
  const out = [];
  let i = 0;
  let j = 0;
  while (i < m && j < n) {
    if (x[i] === y[j]) { out.push([' ', x[i]]); i++; j++; } else if (L[i + 1][j] >= L[i][j + 1]) { out.push(['-', x[i]]); i++; } else { out.push(['+', y[j]]); j++; }
  }
  while (i < m) out.push(['-', x[i++]]);
  while (j < n) out.push(['+', y[j++]]);
  // Keep two lines of context around changes.
  const keep = out.map((_, k) => out.slice(Math.max(0, k - 2), k + 3).some(o => o[0] !== ' '));
  let html = '';
  let skipped = false;
  out.forEach(([op, line], k) => {
    if (!keep[k]) { if (!skipped) { html += '<div style="color:var(--text-secondary)">…</div>'; skipped = true; } return; }
    skipped = false;
    const color = op === '+' ? 'var(--success)' : op === '-' ? 'var(--error)' : 'var(--text-secondary)';
    html += `<div style="color:${color};white-space:pre-wrap">${op === ' ' ? '&nbsp;' : esc(op)} ${esc(line)}</div>`;
  });
  return `<div style="font-family:var(--font-mono);font-size:11px;background:var(--bg-input);border-radius:var(--radius-sm);padding:6px 8px;margin-top:2px;max-height:320px;overflow:auto">${html}</div>`;
}

/** The workflow drawn small, each node coloured by how it changed.
 *
 * Drawn at a fixed scale of n8n's own canvas (scrolls when large) rather than
 * squeezed to the panel width, so nodes keep their spacing. Unchanged sticky
 * notes are left out: in n8n they are large background boxes. Boxes that still
 * overlap are nudged down.
 */
function mapSvg(map) {
  if (!map || !map.nodes.length) return '';
  const W = 136;
  const H = 30;
  const SCALE = 0.7;
  const GAP = 6;
  const isSticky = n => (n.type || '').endsWith('.stickyNote');
  const shown = map.nodes.filter(n => !isSticky(n) || n.change !== 'unchanged');
  if (!shown.length) return '';
  const minX = Math.min(...shown.map(n => n.position[0]));
  const minY = Math.min(...shown.map(n => n.position[1]));
  const pos = {};
  const placed = [];
  const order = [...shown].sort((a, b) => a.position[1] - b.position[1] || a.position[0] - b.position[0]);
  for (const n of order) {
    const x = 12 + (n.position[0] - minX) * SCALE;
    let y = 12 + (n.position[1] - minY) * SCALE;
    let moved = true;
    while (moved) {
      moved = false;
      for (const [px, py] of placed) {
        if (Math.abs(px - x) < W + GAP && Math.abs(py - y) < H + GAP) {
          y = py + H + GAP;
          moved = true;
        }
      }
    }
    pos[n.name] = [x, y];
    placed.push([x, y]);
  }
  const width = Math.max(...Object.values(pos).map(p => p[0])) + W + 12;
  const height = Math.max(...Object.values(pos).map(p => p[1])) + H + 12;
  const edges = map.edges.filter(e => pos[e.from] && pos[e.to]).map(e => {
    const [x1, y1] = pos[e.from];
    const [x2, y2] = pos[e.to];
    const sx = x1 + W;
    const sy = y1 + H / 2;
    const ex = x2;
    const ey = y2 + H / 2;
    const mx = Math.max(Math.abs(ex - sx) / 2, 20);
    return `<path d="M${sx},${sy} C${sx + mx},${sy} ${ex - mx},${ey} ${ex},${ey}" fill="none" stroke="var(--border-mid)" stroke-width="1.5"/>`;
  }).join('');
  const nodes = shown.map(n => {
    const [x, y] = pos[n.name];
    const changed = n.change !== 'unchanged';
    const color = CHANGE_COLOR[n.change] || CHANGE_COLOR.unchanged;
    const label = n.name.length > 19 ? `${n.name.slice(0, 18)}…` : n.name;
    return `<g opacity="${changed ? 1 : 0.75}"><title>${esc(n.name)}: ${esc(n.change)}</title>
      <rect x="${x}" y="${y}" width="${W}" height="${H}" rx="6" fill="var(--bg-elevated)" stroke="${color}" stroke-width="${changed ? 2.5 : 1}"${n.change === 'removed' ? ' stroke-dasharray="4 3"' : ''}/>
      <text x="${x + W / 2}" y="${y + H / 2 + 4}" text-anchor="middle" font-size="11" fill="var(--text-primary)">${esc(label)}</text></g>`;
  }).join('');
  // Bring the first change into view once the markup is in the page (same task, so next frame).
  const first = order.find(n => n.change !== 'unchanged');
  const mapId = `tpl-map-${++_mapSeq}`;
  if (first) {
    const [fx, fy] = pos[first.name];
    requestAnimationFrame(() => {
      const sc = document.getElementById(mapId);
      if (!sc) return;
      sc.scrollLeft = Math.max(0, fx + W / 2 - sc.clientWidth / 2);
      sc.scrollTop = Math.max(0, fy + H / 2 - sc.clientHeight / 2);
    });
  }
  const hidden = map.nodes.length - shown.length;
  const legend = ['modified', 'added', 'removed'].map(c => `<span style="color:${CHANGE_COLOR[c]}">&#9632; ${c}</span>`).join(' ');
  const note = hidden ? `<span style="color:var(--text-muted)">${hidden} unchanged sticky note${hidden > 1 ? 's' : ''} hidden</span>` : '';
  return `<div style="border:1px solid var(--border-dim);border-radius:var(--radius);padding:6px">
    <div id="${mapId}" style="overflow:auto;max-height:380px">
      <svg width="${Math.ceil(width)}" height="${Math.ceil(height)}" viewBox="0 0 ${Math.ceil(width)} ${Math.ceil(height)}" role="img" aria-label="Workflow map coloured by change">${edges}${nodes}</svg>
    </div>
    <div style="font-size:11px;display:flex;gap:12px;justify-content:flex-end;margin-top:4px">${note}${legend}</div></div>`;
}

// ── Customer parameters ──────────────────────────────────────────────────────

function paramsOf() { return (_current && _current.template.parameters) || []; }

function workflowName(key) {
  if (!key) return '';
  const m = ((_current && _current.contents && _current.contents.members) || []).find(x => x.key === key);
  return m ? m.name : key;
}

function paramWhere(p) { return (p.fields || []).map(f => `${f.workflow ? `${workflowName(f.workflow)} › ` : ''}${f.node} › ${f.path}`).join(', '); }

function paramsCard(t) {
  const ps = t.parameters || [];
  return `
    <div style="display:flex;justify-content:space-between;gap:12px;align-items:flex-start;flex-wrap:wrap">
      <div><strong style="font-size:14px">Customer parameters</strong>
        <div style="font-size:12px;color:var(--text-secondary);margin-top:2px">Fields each copy sets for itself, such as a tenant id or base URL. A copy's own values are never counted as drift.</div></div>
      <button class="btn btn-sm btn-ghost" id="tpl-params-edit" type="button">${ps.length ? 'Edit parameters' : 'Add parameters'}</button>
    </div>
    ${ps.length ? `
    <table class="data-table" style="width:100%;font-size:12px;margin-top:10px">
      <thead><tr><th>Parameter</th><th>Field</th><th>Type</th><th></th></tr></thead>
      <tbody>${ps.map(p => `
        <tr><td><strong style="font-weight:500">${esc(p.label)}</strong> <code style="font-family:var(--font-mono);font-size:11px;color:var(--text-secondary)">${esc(p.key)}</code>
          ${p.description ? `<div style="font-size:11px;color:var(--text-secondary)">${esc(p.description)}</div>` : ''}</td>
          <td>${esc(paramWhere(p))}</td><td>${esc(p.kind)}</td>
          <td>${p.required ? chip('required') : chip('template value if empty')}</td></tr>`).join('')}
      </tbody>
    </table>` : '<p style="font-size:12px;color:var(--text-secondary);margin:8px 0 0">None. Every copy gets exactly the template.</p>'}
    <div id="tpl-params-form"></div>`;
}

function slugKey(s) {
  const k = String(s || '').toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^[^a-z]+/, '').replace(/_+$/, '');
  return k.slice(0, 40) || 'param';
}

async function renderParamsEditor() {
  const t = _current.template;
  const box = body().querySelector('#tpl-params-form');
  box.innerHTML = '<div class="spinner"></div>';
  let cand;
  try {
    cand = await get(`/api/templates/${enc(t.id)}/parameters/candidates`);
  } catch (e) {
    box.innerHTML = errBox(e.message);
    return;
  }
  const fields = cand.fields || [];
  const fkey = f => JSON.stringify([f.node, f.path, f.workflow || '']);
  const unkey = k => { const [node, path, workflow] = JSON.parse(k); return workflow ? { node, path, workflow } : { node, path }; };
  const wfNames = Object.fromEntries((cand.workflows || []).map(w => [w.key, w.name]));
  // Each row: primary field, plus the other fields holding the same value that it also sets.
  const rows = (t.parameters || []).map(p => ({ ...p, primary: p.fields[0] ? fkey(p.fields[0]) : '',
    also: new Set(p.fields.slice(1).map(fkey)) }));
  const twins = (primary) => {
    const f = fields.find(x => fkey(x) === primary);
    if (!f || f.value === '') return [];
    // digest is of the full value: `value` is cut at 200 characters, so equal prefixes are not a match.
    return fields.filter(x => fkey(x) !== primary && (x.digest ?? x.value) === (f.digest ?? f.value) && x.kind === f.kind);
  };
  const fieldOpts = (sel) => {
    const byNode = {};
    fields.forEach(f => {
      const group = f.workflow ? `${wfNames[f.workflow] || f.workflow} › ${f.node}` : f.node;
      (byNode[group] = byNode[group] || []).push(f);
    });
    return '<option value="">Pick a field…</option>' + Object.entries(byNode).map(([node, fs]) => `
      <optgroup label="${attr(node)}">${fs.map(f => {
        const v = fkey(f);
        const val = f.value === '' ? '(empty)' : f.value.length > 40 ? `${f.value.slice(0, 40)}…` : f.value;
        return `<option value="${attr(v)}" ${sel === v ? 'selected' : ''}>${esc(f.path)} = ${esc(val)}</option>`;
      }).join('')}</optgroup>`).join('');
  };
  // A generated key never repeats another row's: the API refuses duplicate keys.
  const uniqueKey = (k, i) => {
    const taken = new Set(rows.filter((_, j) => j !== i).map(p => p.key).filter(Boolean));
    if (!taken.has(k)) return k;
    let n = 2;
    while (taken.has(`${k.slice(0, 37)}_${n}`)) n += 1;
    return `${k.slice(0, 37)}_${n}`;
  };
  const draw = () => {
    box.innerHTML = `
      <div style="margin-top:12px;padding-top:12px;border-top:1px solid var(--border-dim)">
        <div style="font-size:12px;color:var(--text-secondary);margin-bottom:8px">Fields from v${esc(cand.version)}. The source workflow keeps its own value, which is the default for copies without one. Saving does not change any copy; new values are written on the next rollout or from a copy's panel.</div>
        ${rows.map((p, i) => `
          <div class="tpl-prow" data-i="${i}" style="display:flex;gap:8px;flex-wrap:wrap;align-items:flex-end;margin-bottom:8px">
            <label style="flex:2;min-width:240px;margin:0"><span style="font-size:11px;color:var(--text-secondary)">Field</span>
              <select class="p-field">${fieldOpts(p.primary)}</select>
              ${twins(p.primary).map(x => `<label style="display:flex;gap:6px;align-items:center;font-size:11px;margin:4px 0 0;color:var(--text-secondary)"><input type="checkbox" class="p-also" value="${attr(fkey(x))}" style="width:auto;margin:0" ${p.also.has(fkey(x)) ? 'checked' : ''}> Also set ${x.workflow ? `${esc(wfNames[x.workflow] || x.workflow)} › ` : ''}${esc(x.node)} › ${esc(x.path)} (same value)</label>`).join('')}</label>
            <label style="flex:1;min-width:150px;margin:0"><span style="font-size:11px;color:var(--text-secondary)">Label</span>
              <input class="p-label" maxlength="80" value="${attr(p.label || '')}"></label>
            <label style="width:150px;margin:0"><span style="font-size:11px;color:var(--text-secondary)">Key</span>
              <input class="p-key" maxlength="40" value="${attr(p.key || '')}" style="font-family:var(--font-mono)"></label>
            <label style="margin:0 0 6px;display:flex;gap:6px;align-items:center;font-size:12px" title="A copy cannot be rolled out without its own value"><input type="checkbox" class="p-req" style="width:auto;margin:0" ${p.required ? 'checked' : ''}> Required</label>
            <button class="btn btn-sm btn-ghost p-del" type="button" style="color:var(--error)">Remove</button>
          </div>`).join('') || '<p style="font-size:12px;color:var(--text-secondary)">No parameters.</p>'}
        <div style="display:flex;gap:8px;justify-content:space-between;margin-top:8px">
          <button class="btn btn-sm btn-ghost" id="p-add" type="button">Add a parameter</button>
          <span style="display:flex;gap:8px">
            <button class="btn btn-sm btn-ghost" id="p-cancel" type="button">Cancel</button>
            <button class="btn btn-sm btn-primary" id="p-save" type="button">Save parameters</button>
          </span>
        </div>
      </div>`;
    const read = () => box.querySelectorAll('.tpl-prow').forEach(r => {
      const p = rows[Number(r.dataset.i)];
      p.primary = r.querySelector('.p-field').value;
      p.also = new Set([...r.querySelectorAll('.p-also:checked')].map(c => c.value));
      Object.assign(p, { label: r.querySelector('.p-label').value.trim(),
        key: r.querySelector('.p-key').value.trim(), required: r.querySelector('.p-req').checked });
    });
    box.querySelectorAll('.tpl-prow').forEach(r => {
      const i = Number(r.dataset.i);
      r.querySelector('.p-field').addEventListener('change', (ev) => {
        const { node, path, workflow } = ev.target.value ? unkey(ev.target.value) : {};
        const label = r.querySelector('.p-label');
        const key = r.querySelector('.p-key');
        const leaf = (path || '').split('.').filter(x => !/^\d+$/.test(x) && x !== 'value').pop() || '';
        // A member's field names its workflow too: two members can hold the same node and field.
        const wf = workflow ? (wfNames[workflow] || workflow) : '';
        if (!label.value) label.value = `${wf ? `${wf} › ` : ''}${node} ${leaf}`.trim();
        if (!key.value) key.value = uniqueKey(slugKey(`${wf ? `${wf}_` : ''}${node}_${leaf}`), i);
        read();
        rows[i].also = new Set(twins(rows[i].primary).map(fkey));   // same value elsewhere: set it too by default
        draw();
      });
      r.querySelector('.p-label').addEventListener('input', (ev) => {
        const key = r.querySelector('.p-key');
        if (!rows[i].key) key.value = slugKey(ev.target.value);
      });
      r.querySelector('.p-del').addEventListener('click', () => { read(); rows.splice(i, 1); draw(); });
    });
    box.querySelector('#p-add').addEventListener('click', () => { read(); rows.push({ key: '', label: '', primary: '', also: new Set(), required: false }); draw(); });
    box.querySelector('#p-cancel').addEventListener('click', () => { box.innerHTML = ''; });
    box.querySelector('#p-save').addEventListener('click', async (ev) => {
      read();
      if (rows.some(p => !p.primary)) { toast('Pick a field for every parameter, or remove it.', 'warning'); return; }
      const parameters = rows.map(p => ({ key: p.key, label: p.label, description: p.description || '',
        required: p.required, fields: [p.primary, ...p.also].map(unkey) }));
      ev.target.disabled = true;
      try {
        await put(`/api/templates/${enc(t.id)}/parameters`, { parameters });
        toast('Parameters saved', 'success');
        openTemplate(t.id);
      } catch (e) {
        toast(e.message, 'error');
        ev.target.disabled = false;
      }
    });
  };
  if (!rows.length) rows.push({ key: '', label: '', primary: '', also: new Set(), required: false });
  draw();
}

function valuesChip(lk) {
  const n = Object.keys(lk.params || {}).length;
  return n ? chip(`${n} customer value${n === 1 ? '' : 's'}`) : '';
}

function valuesSection(pm) {
  if (!pm || !(pm.spec || []).length) return '';
  const vals = pm.values || {};
  return `
    <div style="margin-top:12px;padding:10px 12px;border:1px solid var(--border-dim);border-radius:var(--radius)">
      <div style="display:flex;justify-content:space-between;gap:8px;align-items:center;flex-wrap:wrap">
        <div><span style="font-size:13px;font-weight:500">Customer values</span>
          <span style="font-size:12px;color:var(--text-secondary)">This copy's own settings. Not counted as drift. Empty uses the template's value.</span></div>
        <button class="btn btn-sm btn-primary" id="tpl-values-save" type="button">Save and apply to this copy</button>
      </div>
      <div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:8px;margin-top:8px">
        ${pm.spec.map(p => {
          const v = vals[p.key];
          const live = pm.current ? pm.current[p.key] : undefined;
          const own = v !== undefined && v !== null && v !== '';
          const handEdited = live !== undefined && String(live) !== String(own ? v : pm.defaults[p.key]);
          return `<label style="margin:0"><span style="font-size:11px;color:var(--text-secondary)">${esc(p.label)}${p.required ? ' *' : ''} <span style="color:var(--text-muted)">${esc(paramWhere(p))}</span></span>
            <input class="tpl-val" data-key="${attr(p.key)}" value="${attr(own ? fmtVal(v) : '')}" placeholder="${attr(`template: ${fmtVal(pm.defaults[p.key])}`)}">
            ${handEdited ? `<span style="font-size:11px;color:var(--warning)">Edited by hand on the instance: ${esc(fmtVal(live))}</span>` : ''}</label>`;
        }).join('')}
      </div>
    </div>`;
}

async function saveCopyValues(btn, box, linkId) {
  const values = {};
  box.querySelectorAll('.tpl-val').forEach(i => { values[i.dataset.key] = i.value.trim(); });
  btn.disabled = true;
  try {
    const r = await put(`/api/templates/links/${enc(linkId)}/params`, { values });
    const row = (r.targets || [])[0] || {};
    const ok = row.status === 'succeeded';
    toast(`${ok ? 'Applied' : 'Not applied'}: ${row.message || ''}`, ok ? 'success' : 'warning');
    await openTemplate(_current.template.id);
    await showLinkDiff(linkId);
  } catch (e) {
    toast(e.message, 'error');
    btn.disabled = false;
  }
}

/**
 * The picked targets, in pick order: [{key, id (instance), name, project_id, project_name, label}].
 * A whole instance (project_id '') stands for all of its team projects; the server expands it.
 * Its key is the instance id, which is also the personal project's: values given there apply
 * to every project on the instance that has none of its own.
 */
function selectedTargets(box) {
  const t = _current.template;
  const out = new Map();
  const add = (iid, pid = '', pname = '') => {
    if (!_instances.some(i => i.id === iid)) return;
    // The source itself, when its project is known (while it is not, preflight decides).
    if (iid === t.source_instance_id && pid && pid === t.source_project_id) return;
    const key = tKey(iid, pid);
    const name = instName(iid);
    const label = pid ? tLabel(name, pname, pid) : `${name} › ${ALL_TEAM}`;
    const had = out.get(key);
    if (had) {
      // The whole instance and its personal project share a key: one row for both.
      if (had.label !== label && had.project_id !== pid) had.label = `${name} › ${ALL_TEAM} and personal`;
      return;
    }
    out.set(key, { key, id: iid, name, project_id: pid, project_name: pname, label });
  };
  box.querySelectorAll('.ro-group:checked').forEach(c => {
    (_groups.find(g => g.id === c.value)?.members || []).forEach(m => add(m.instance_id, m.project_id, m.project_name));
  });
  box.querySelectorAll('.ro-inst:checked').forEach(c => add(c.value));
  box.querySelectorAll('.ro-proj:checked').forEach(c => add(c.dataset.inst, c.value, c.dataset.name));
  return [...out.values()];
}

function showPicked(box) {
  const el = box.querySelector('#ro-picked');
  const n = selectedTargets(box).length;
  if (el) el.textContent = n ? `${plural(n, 'target')} picked` : '';
}

function renderValuesGrid(box, linkByKey, preset = {}) {
  const ps = paramsOf();
  const el = box.querySelector('#ro-values');
  if (!ps.length) { el.innerHTML = ''; return; }
  const keep = gridValues(box);
  Object.entries(preset).forEach(([iid, vals]) => { keep[iid] = { ...(keep[iid] || {}), ...vals }; });
  const targets = selectedTargets(box);
  const saved = (key) => (linkByKey[key] || {}).params || {};
  const has = (iid, key) => saved(iid)[key] !== undefined && saved(iid)[key] !== '';
  const needs = (iid) => ps.some(p => p.required && !has(iid, p.key) && !((keep[iid] || {})[p.key]));
  const rowTags = (iid) => [needs(iid) ? 'needs' : 'ok', ps.some(p => has(iid, p.key)) ? 'saved' : 'unsaved'].join(' ');
  const needCount = targets.filter(i => needs(i.key)).length;
  el.innerHTML = `
    <div style="margin-top:16px">
      <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:4px">
        <div style="font-size:12px;color:var(--text-secondary)">Customer values. Empty keeps the copy's saved value, or the template's for a new copy. * is required.${
          needCount ? ` <span style="color:var(--warning)">${plural(needCount, 'target')} still need a value.</span>` : ''} A value for an instance applies to each of its projects.</div>
        <div style="display:flex;gap:6px">
          <button class="btn btn-sm btn-ghost" id="ro-csv-out" type="button" title="Every instance with its saved values, one column per parameter"${targets.length ? '' : ' disabled'}>Export CSV</button>
          <label class="btn btn-sm btn-ghost" style="margin:0" title="Columns: instance_id (an instance id, or instance:project) or instance, then one per parameter key. Rows for unselected instances select them.">Import CSV
            <input type="file" id="ro-csv-in" accept=".csv,text/csv" hidden></label>
        </div>
      </div>
      ${targets.length ? `${filterBar('ro-values', targets.length, { placeholder: 'Search instances',
        statuses: [['', 'Every instance'], ['needs', 'Needs a value'], ['saved', 'Has saved values'], ['unsaved', 'No saved values']],
        initial: needCount ? 'needs' : '' })}
      <div style="overflow:auto;border:1px solid var(--border-dim);border-radius:var(--radius)">
        <table class="data-table" style="width:100%;font-size:12px">
          <thead><tr><th>Target</th>${ps.map(p => `<th title="${attr(paramWhere(p))}">${esc(p.label)}${p.required ? ' *' : ''}</th>`).join('')}</tr></thead>
          <tbody>${targets.map(i => `<tr class="ro-vrow" data-inst="${attr(i.key)}" data-search="${attr(searchText(i.label))}" data-status="${attr(rowTags(i.key))}"><td style="white-space:nowrap">${esc(i.label)}</td>${ps.map(p => {
              const typed = (keep[i.key] || {})[p.key] || '';
              const h = has(i.key, p.key);
              const ph = h ? `saved: ${fmtVal(saved(i.key)[p.key])}` : p.required ? 'needed' : 'template value';
              return `<td><input class="ro-val${p.required && !h ? ' ro-needed' : ''}" data-inst="${attr(i.key)}" data-key="${attr(p.key)}" value="${attr(typed)}" placeholder="${attr(ph)}" style="min-width:140px${p.required && !h && !typed ? ';border-color:var(--warning)' : ''}"></td>`;
            }).join('')}</tr>`).join('')}</tbody>
        </table>
      </div>` : ''}
    </div>`;
  el.querySelectorAll('.ro-needed').forEach(i => i.addEventListener('input', () => {
    i.style.borderColor = i.value.trim() ? '' : 'var(--warning)';
    const row = i.closest('tr');
    const still = [...row.querySelectorAll('.ro-needed')].some(x => !x.value.trim());
    row.dataset.status = row.dataset.status.replace(/\b(needs|ok)\b/, still ? 'needs' : 'ok');
  }));
  wireFilter(el, 'ro-values', 'tbody tr.ro-vrow');
  el.querySelector('#ro-csv-out')?.addEventListener('click', () => {
    const typed = gridValues(box);
    download(`${_current.template.name.replace(/[^\w.-]+/g, '-')}-values.csv`, toCsv([
      ['instance_id', 'instance', ...ps.map(p => p.key), EXPORT_MARK],
      ...targets.map(i => [i.key, i.label, ...ps.map(p => {
        const v = (typed[i.key] || {})[p.key] ?? saved(i.key)[p.key];
        return v === undefined || v === null ? '' : typeof v === 'object' ? JSON.stringify(v) : v;
      }), '']),
    ]));
  });
  el.querySelector('#ro-csv-in')?.addEventListener('change', async (e) => {
    const file = e.target.files[0];
    if (!file) return;
    const r = importValues(parseCsv(await file.text()), ps, selectedTargets(box));
    if (r.error) { toast(r.error, 'error'); return; }
    let added = 0;
    Object.keys(r.values).forEach(key => {
      if (key.includes(':')) return;     // a project row names a project already picked
      const cb = box.querySelector(`.ro-inst[value="${CSS.escape(key)}"]`);
      if (cb && !cb.disabled && !cb.checked && !selectedTargets(box).some(t => t.id === key)) { cb.checked = true; added += 1; }
    });
    // A row for an instance fills each of its picked projects too.
    const picked = selectedTargets(box);
    Object.entries({ ...r.values }).forEach(([key, vals]) => {
      picked.filter(t => t.id === key && t.project_id).forEach(t => { r.values[t.key] = { ...vals, ...(r.values[t.key] || {}) }; });
    });
    renderValuesGrid(box, linkByKey, r.values);
    resetCredPlan(box);
    showPicked(box);
    const n = Object.keys(r.values).length;
    toast(`Values for ${plural(n, 'instance')}${added ? `, ${added} newly selected` : ''}${r.unmatched.length
      ? `. Not matched: ${r.unmatched.slice(0, 5).join(', ')}${r.unmatched.length > 5 ? ` and ${r.unmatched.length - 5} more` : ''}` : ''}${
      r.ignored.length ? `. Columns ignored: ${r.ignored.join(', ')}` : ''}`, r.unmatched.length ? 'warning' : 'success');
  });
}

/** Rows of a values CSV to {target key: {key: value}}. Matches by instance_id (or a picked target's key), then by name. */
function importValues(rows, ps, picked = []) {
  if (rows.length < 2) return { error: 'The CSV has no rows under its header.' };
  const head = rows[0].map(h => h.trim());
  const lower = head.map(h => h.toLowerCase());
  const idCol = lower.indexOf('instance_id');
  const nameCol = lower.indexOf('instance');
  if (idCol < 0 && nameCol < 0) return { error: 'The CSV needs an instance_id or instance column.' };
  const keyOf = {};
  ps.forEach(p => { keyOf[p.key.toLowerCase()] = p.key; keyOf[String(p.label || '').toLowerCase()] = p.key; });
  const cols = [];
  const ignored = [];
  const fromExport = lower.includes(EXPORT_MARK);
  head.forEach((h, n) => {
    if (n === idCol || n === nameCol || lower[n] === EXPORT_MARK) return;
    if (keyOf[lower[n]]) cols.push([n, keyOf[lower[n]]]); else if (h) ignored.push(h);
  });
  if (!cols.length) return { error: `No column matches a parameter (${ps.map(p => p.key).join(', ')}).` };
  const byId = new Map([..._instances.map(i => [i.id, i.id]), ...picked.map(t => [t.key, t.key])]);
  const byName = new Map([..._instances.map(i => [i.name.trim().toLowerCase(), i.id]),
    ...picked.map(t => [t.label.trim().toLowerCase(), t.key])]);
  const values = {};
  const unmatched = [];
  const clean = (v) => fromCsvCell(v, fromExport).trim();
  rows.slice(1).forEach(r => {
    const iid = (idCol >= 0 && byId.get((r[idCol] || '').trim()))
      || (nameCol >= 0 && byName.get((r[nameCol] || '').trim().toLowerCase()));
    if (!iid || iid === _current.template.source_instance_id) {   // a project key never equals an instance id
      unmatched.push((r[idCol] ?? r[nameCol] ?? '').trim() || '(blank)');
      return;
    }
    cols.forEach(([n, key]) => {
      const v = clean(r[n] || '');
      if (v) (values[iid] = values[iid] || {})[key] = v;
    });
  });
  return { values, unmatched, ignored };
}

function gridValues(box) {
  const out = {};
  box.querySelectorAll('.ro-val').forEach(i => {
    if (!i.value.trim()) return;
    (out[i.dataset.inst] = out[i.dataset.inst] || {})[i.dataset.key] = i.value.trim();
  });
  return out;
}

// ── Rollout wizard ───────────────────────────────────────────────────────────

function renderRolloutWizard() {
  const { template: t, versions, links } = _current;
  const box = body().querySelector('#tpl-rollout');
  const linkByKey = Object.fromEntries(links.map(l => [linkKey(l), l]));
  // An instance row counts every copy on it; the project list shows each project's own status.
  const copiesOn = (iid) => links.filter(l => l.instance_id === iid);
  const isSrc = (iid) => iid === t.source_instance_id;
  const targets = _instances;
  box.innerHTML = `
    <div class="card" style="padding:16px">
      <div style="display:flex;justify-content:space-between"><strong style="font-size:14px">Roll out ${esc(t.name)}</strong>
        <button class="btn btn-sm btn-ghost" id="ro-close" type="button">Close</button></div>
      <div style="display:flex;gap:16px;flex-wrap:wrap;margin-top:12px">
        <label style="margin:0;min-width:140px"><span style="font-size:12px;color:var(--text-secondary)">Version</span>
          <select id="ro-version">${versions.map(v => `<option value="${attr(v.version)}">v${esc(v.version)}${v.version === t.latest_version ? ' (latest)' : ''}</option>`).join('')}</select></label>
        <label style="margin:0;min-width:220px"><span style="font-size:12px;color:var(--text-secondary)">Copies with local changes</span>
          <select id="ro-local">
            <option value="skip">Skip them and report</option>
            <option value="merge">Update and keep local changes</option>
            <option value="overwrite">Overwrite them (snapshot kept)</option>
          </select></label>
        <label style="margin:0;width:120px"><span style="font-size:12px;color:var(--text-secondary)">Canary first</span>
          <input id="ro-canary" type="number" min="0" value="0" title="Run this many targets first and stop if any fails. 0 runs all at once."></label>
        <label style="margin:0;width:120px"><span style="font-size:12px;color:var(--text-secondary)">In parallel</span>
          <input id="ro-conc" type="number" min="1" max="10" value="4"></label>
      </div>
      <div style="display:flex;gap:16px;flex-wrap:wrap;margin-top:10px;font-size:13px">
        <label style="margin:0;display:flex;gap:6px;align-items:center"><input type="checkbox" id="ro-activate" style="width:auto;margin:0"> Activate after deploy</label>
        <label style="margin:0;display:flex;gap:6px;align-items:center"><input type="checkbox" id="ro-takeover" style="width:auto;margin:0"> Take over same-named workflows</label>
        <label style="margin:0;display:flex;gap:6px;align-items:center"><input type="checkbox" id="ro-marker" style="width:auto;margin:0" checked> Add the "Managed by n8n Agency" note</label>
        <label style="margin:0;display:flex;gap:6px;align-items:center" title="Create missing credentials on each target from the Secrets store (install operators only)"><input type="checkbox" id="ro-autoprov" style="width:auto;margin:0"> Create credentials from Secrets</label>
      </div>
      <div style="display:flex;gap:24px;flex-wrap:wrap;margin-top:16px">
        <div style="min-width:220px">
          <div style="font-size:12px;color:var(--text-secondary);margin-bottom:4px">Groups</div>
          ${_groups.length ? _groups.map(g => `
            <label style="display:flex;gap:6px;align-items:center;margin:2px 0;font-size:13px">
              <input type="checkbox" class="ro-group" value="${attr(g.id)}" style="width:auto;margin:0">
              ${esc(g.name)} <span style="font-size:11px;color:var(--text-secondary)">${plural((g.members || []).length, 'target')}</span></label>`).join('')
            : '<div style="font-size:12px;color:var(--text-secondary)">No groups yet (Groups tab).</div>'}
        </div>
        <div style="flex:1;min-width:280px">
          <div style="font-size:12px;color:var(--text-secondary);margin-bottom:4px;display:flex;gap:8px">Instances
            <a href="#" id="ro-all">${targets.length >= THRESHOLD ? 'select matching' : 'all'}</a><a href="#" id="ro-none">${targets.length >= THRESHOLD ? 'clear matching' : 'none'}</a>
            <span id="ro-picked" style="margin-left:auto"></span></div>
          <div style="font-size:11px;color:var(--text-secondary);margin-bottom:4px">Copies go only where you pick. Ticking an instance deploys to <strong style="font-weight:500">all of its team projects</strong>, never its personal project. Open Projects to pick some of them, or its personal project.</div>
          ${filterBar('ro-inst', targets.length, { placeholder: 'Search instances or groups',
            statuses: [['', 'Every instance'], ['new', 'No copy yet'], ['deployed', 'Has a copy'], ['behind', 'Update available'], ['changed', 'With local changes']] })}
          <div style="max-height:260px;overflow:auto;border:1px solid var(--border-dim);border-radius:var(--radius)">
            ${targets.map((i, n) => {
              const on = copiesOn(i.id);
              return `
              <div class="ro-irow" data-search="${attr(searchText(i.name, ...(i.groups || [])))}" data-status="${attr(on.length ? `deployed ${on.map(linkTags).join(' ')}` : 'new')}" style="padding:6px 10px;border-bottom:1px solid var(--border-dim)">
                <div style="display:flex;gap:8px;align-items:center;font-size:13px">
                  <input type="checkbox" class="ro-inst" id="ro-i-${n}" value="${attr(i.id)}" style="width:auto;margin:0" title="Deploys to every team project on this instance, not its personal project${isSrc(i.id) ? ' (the source workflow\'s own project is skipped)' : ''}">
                  <label for="ro-i-${n}" style="margin:0">${esc(i.name)}${isSrc(i.id) ? ' <span style="font-size:11px;color:var(--text-secondary)">(source)</span>' : ''}</label>
                  <a href="#" class="ro-proj-btn" data-inst="${attr(i.id)}" data-box="ro-p-${n}" style="font-size:11px;white-space:nowrap" title="Pick specific projects on this instance, or its personal project">Projects ▸</a>
                  <span style="flex:1"></span>
                  ${(i.groups || []).map(chip).join(' ')}
                  ${on.length ? chip(`${on.length} ${on.length === 1 ? 'copy' : 'copies'}`) : '<span style="font-size:11px;color:var(--text-secondary)">new</span>'}
                </div>
                <div id="ro-p-${n}" class="ro-projs" hidden style="padding:4px 0 2px 26px"></div>
              </div>`;
            }).join('') || '<div style="padding:10px;font-size:12px;color:var(--text-secondary)">No instances.</div>'}
          </div>
        </div>
      </div>
      <div id="ro-values"></div>
      <div id="ro-creds" style="margin-top:12px"></div>
      <div style="display:flex;gap:8px;justify-content:flex-end;margin-top:12px">
        <button class="btn btn-sm btn-primary" id="ro-preflight" type="button">Preflight</button>
      </div>
      <div id="ro-result" style="margin-top:12px"></div>
    </div>`;
  box.scrollIntoView({ behavior: 'smooth', block: 'start' });
  box.querySelector('#ro-close').addEventListener('click', () => { box.innerHTML = ''; stopPoll(); });
  const regrid = () => { renderValuesGrid(box, linkByKey); resetCredPlan(box); showPicked(box); };
  const f = wireFilter(box, 'ro-inst', '.ro-irow');
  const boxes = () => (f ? f.matching() : [...box.querySelectorAll('.ro-irow')]).map(r => r.querySelector('.ro-inst')).filter(c => !c.disabled);
  box.querySelector('#ro-all').addEventListener('click', (e) => { e.preventDefault(); boxes().forEach(c => { c.checked = true; }); regrid(); });
  box.querySelector('#ro-none').addEventListener('click', (e) => { e.preventDefault(); boxes().forEach(c => { c.checked = false; }); regrid(); });
  box.onchange = (e) => { if (e.target.matches('.ro-inst, .ro-group, .ro-proj')) regrid(); };
  wireProjectToggles(box, 'ro-proj-btn', (el, iid) => fillProjects(el, iid, 'ro-proj', new Set(),
    (pid) => { const lk = linkByKey[tKey(iid, pid)]; return lk ? badge(lk.status, `v${lk.version}`) : '<span style="font-size:11px;color:var(--text-secondary)">new</span>'; },
    (pid) => (isSrc(iid) && pid === t.source_project_id ? "The template's source workflow lives here" : '')));
  box.querySelector('#ro-preflight').addEventListener('click', () => runPreflight(box));
  _credPlan = null;
  _credPicks = {};
  resetCredPlan(box);
}

let _credPlan = null;      // last credential plan loaded in the wizard
let _credPicks = {};       // target key -> source credential id -> value shown in the table; outlives a target change
let _credSeq = 0;          // the latest plan request; an older answer is dropped

function rememberCredPicks(box) {
  box.querySelectorAll('.ro-cred').forEach(i => {
    (_credPicks[i.dataset.inst] = _credPicks[i.dataset.inst] || {})[i.dataset.src] = i.value.trim();
  });
}

function resetCredPlan(box) {
  const el = box.querySelector('#ro-creds');
  if (!el) return;
  // The table is open: reload it for the new targets and keep what was picked for the ones still there.
  if (_credPlan && selectedTargets(box).length) {
    rememberCredPicks(box);
    loadCredPlan(box);
    return;
  }
  _credPlan = null;
  el.innerHTML = selectedTargets(box).length
    ? '<button class="btn btn-sm btn-ghost" id="ro-creds-load" type="button" title="Pick, per target, which of its credentials each one the workflow uses maps to">Choose credentials per target</button>'
    : '';
  el.querySelector('#ro-creds-load')?.addEventListener('click', () => loadCredPlan(box));
}

async function loadCredPlan(box) {
  const el = box.querySelector('#ro-creds');
  el.innerHTML = '<div class="spinner"></div>';
  const req = rolloutRequest(box);
  const seq = ++_credSeq;
  let plan;
  try {
    plan = await post(`/api/templates/${enc(_current.template.id)}/credential-plan`,
      { version: req.version, instance_ids: req.instance_ids, group_ids: req.group_ids, projects: req.projects });
  } catch (e) {
    if (seq === _credSeq) el.innerHTML = errBox(e.message);
    return;
  }
  if (seq !== _credSeq) return;
  _credPlan = plan;
  const { slots, targets } = _credPlan;
  if (!slots.length) { el.innerHTML = '<div style="font-size:12px;color:var(--text-secondary)">This version uses no credentials.</div>'; return; }
  // A value picked in the table before the targets changed wins over the plan's preselection.
  const kept = (t, sl) => (_credPicks[t.target_key] || {})[sl.source_id];
  const curOf = (t, sl) => kept(t, sl) ?? (t.picks[sl.source_id] || (t.suggest || {})[sl.source_id] || '');
  const cell = (t, sl) => {
    const suggested = kept(t, sl) === undefined && !t.picks[sl.source_id] && (t.suggest || {})[sl.source_id];
    const cur = curOf(t, sl);
    if (t.options === null) {
      return `<input class="ro-cred" data-inst="${attr(t.target_key)}" data-src="${attr(sl.source_id)}" value="${attr(cur)}" placeholder="credential id" style="min-width:150px;font-family:var(--font-mono)">`;
    }
    const opts = t.options[sl.source_id] || [];
    if (!opts.length) return `<span style="font-size:11px;color:var(--warning)">none of this type here</span>`;
    return `<select class="ro-cred" data-inst="${attr(t.target_key)}" data-src="${attr(sl.source_id)}" style="min-width:150px">
      ${t.picks[sl.source_id] ? '' : `<option value="" ${cur ? '' : 'selected'}>Unresolved</option>`}
      ${opts.map(o => `<option value="${attr(o.id)}" ${o.id === cur ? 'selected' : ''}>${esc(o.name)}</option>`).join('')}</select>${suggested
      ? '<div style="font-size:10px;color:var(--text-secondary)">only one of this type here</div>' : ''}`;
  };
  const live = targets.filter(t => !t.skipped);
  const unresolvedOf = (t) => slots.filter(sl => !curOf(t, sl)).length;
  const credTags = (t) => (t.error ? 'error' : unresolvedOf(t) ? 'unresolved' : 'resolved');
  const open = live.filter(t => credTags(t) !== 'resolved').length;
  el.innerHTML = `
    ${filterBar('ro-creds', live.length, { placeholder: 'Search targets',
      statuses: [['', 'Every target'], ['unresolved', 'Unresolved credential'], ['error', 'Unreadable'], ['resolved', 'All resolved']],
      initial: open ? 'unresolved' : '' })}
    <div style="font-size:12px;color:var(--text-secondary);margin-bottom:4px">Credentials per target. A copy in a project can only use credentials shared with that project. Preselected: the copy's current credential, a match found on the instance, or the only credential of that type there. A copy with an unresolved credential is written inactive.</div>
    <div style="overflow:auto;border:1px solid var(--border-dim);border-radius:var(--radius)">
      <table class="data-table" style="width:100%;font-size:12px">
        <thead><tr><th>Target</th>${slots.map(sl => `<th title="${attr(sl.cred_type)}">${esc(sl.source_name || sl.source_id)}<div style="font-size:10px;color:var(--text-secondary)">${esc(sl.cred_type)}</div></th>`).join('')}</tr></thead>
        <tbody>${live.map(t => `<tr class="ro-crow" data-search="${attr(searchText(tLabel(t.instance_name, t.project_name, t.project_id)))}" data-status="${attr(credTags(t))}"><td style="white-space:nowrap">${esc(tLabel(t.instance_name, t.project_name, t.project_id))}</td>${t.error
          ? `<td colspan="${slots.length}" style="color:var(--error)">${esc(t.error)}</td>`
          : slots.map(sl => `<td>${cell(t, sl)}</td>`).join('')}</tr>`).join('')}</tbody>
      </table>
    </div>`;
  el.onchange = (e) => {
    const row = e.target.closest('tr.ro-crow');
    if (!row || !e.target.matches('.ro-cred') || row.dataset.status === 'error') return;
    row.dataset.status = [...row.querySelectorAll('.ro-cred')].some(x => !x.value.trim()) ? 'unresolved' : 'resolved';
  };
  wireFilter(el, 'ro-creds', 'tbody tr.ro-crow');
}

function credOverrides(box) {
  if (!_credPlan) return {};
  const out = {};
  box.querySelectorAll('.ro-cred').forEach(i => {
    const t = _credPlan.targets.find(x => x.target_key === i.dataset.inst);
    const v = i.value.trim();
    if (v && t && v !== (t.picks[i.dataset.src] || '')) (out[i.dataset.inst] = out[i.dataset.inst] || {})[i.dataset.src] = v;
  });
  return out;
}

function rolloutRequest(box) {
  return {
    version: Number(box.querySelector('#ro-version').value),
    instance_ids: [...box.querySelectorAll('.ro-inst:checked')].map(c => c.value),
    group_ids: [...box.querySelectorAll('.ro-group:checked')].map(c => c.value),
    projects: [...box.querySelectorAll('.ro-proj:checked')].map(c => ({ instance_id: c.dataset.inst, project_id: c.value, project_name: c.dataset.name })),
    options: {
      on_local_changes: box.querySelector('#ro-local').value,
      canary: Number(box.querySelector('#ro-canary').value) || 0,
      concurrency: Number(box.querySelector('#ro-conc').value) || 4,
      activate: box.querySelector('#ro-activate').checked,
      replace_unmanaged: box.querySelector('#ro-takeover').checked,
      add_marker: box.querySelector('#ro-marker').checked,
      auto_provision: box.querySelector('#ro-autoprov').checked,
      params: gridValues(box),
      cred_overrides: credOverrides(box),
    },
  };
}

const PLAN_COLOR = { ready: 'var(--success)', blocked: 'var(--error)', skipped: 'var(--text-secondary)',
  succeeded: 'var(--success)', failed: 'var(--error)', running: 'var(--info)', pending: 'var(--text-secondary)',
  rolled_back: 'var(--text-secondary)' };

function planChip(status) {
  return `<span style="font-size:12px;color:${PLAN_COLOR[status] || 'var(--text-secondary)'}">${esc(status.replace('_', ' '))}</span>`;
}

function unmappedCell(u) {
  if (!u || !u.length) return '';
  return `<div style="font-size:11px;color:var(--warning)">Unresolved: ${u.map(c => esc(`${c.name || c.source_id} (${c.cred_type})`)).join(', ')}</div>`;
}

async function runPreflight(box) {
  box._roPreflightOff?.();   // an earlier preflight's watch on the inputs
  const req = rolloutRequest(box);
  const out = box.querySelector('#ro-result');
  if (!req.instance_ids.length && !req.group_ids.length && !req.projects.length) { out.innerHTML = '<p style="font-size:12px;color:var(--warning)">Pick at least one instance, project or group.</p>'; return; }
  out.innerHTML = '<div class="spinner"></div>';
  let pf;
  try {
    pf = await post(`/api/templates/${enc(_current.template.id)}/preflight`, req);
  } catch (e) {
    out.innerHTML = errBox(e.message);
    return;
  }
  out.innerHTML = `
    <div style="font-size:13px;margin-bottom:6px">Preflight for v${esc(pf.version)}:
      <span style="color:var(--success)">${pf.ready} ready</span> &middot;
      <span style="color:var(--error)">${pf.blocked} blocked</span> &middot;
      <span style="color:var(--text-secondary)">${pf.skipped} skipped</span>. Nothing has been written.</div>
    ${(pf.problems || []).map(p => `<div style="font-size:12px;color:var(--warning)">${esc(p)}</div>`).join('')}
    ${filterBar('ro-pf', pf.targets.length, { placeholder: 'Search targets',
      statuses: [['', 'Every target'], ['blocked', 'Blocked'], ['ready', 'Ready'], ['skipped', 'Skipped'], ['unresolved', 'Unresolved credential']] })}
    <table class="data-table" style="width:100%;font-size:12px">
      <thead><tr><th>Target</th><th>Plan</th><th>Action</th><th>Detail</th></tr></thead>
      <tbody>${problemsFirst(pf.targets, ['blocked', 'ready', 'skipped']).map(r => `
        <tr class="ro-pfrow" data-search="${attr(searchText(tLabel(r.instance_name, r.project_name, r.project_id), r.message))}" data-status="${attr(`${r.status}${(r.unmapped || []).length ? ' unresolved' : ''}`)}"><td>${esc(tLabel(r.instance_name, r.project_name, r.project_id))}</td><td>${planChip(r.status)}</td><td>${esc(r.action || '')}</td>
          <td>${esc(r.message || '')}${unmappedCell(r.unmapped)}
            ${(r.conflicts || []).length ? `<div style="color:var(--error)">${(r.conflicts || []).map(c => esc(`${c.workflow ? `${c.workflow} › ` : ''}${c.where} ${c.field || c.note || ''}`)).join('; ')}</div>` : ''}
            ${(r.members || []).length ? `<div style="color:var(--text-secondary)">${r.members.map(m => esc(`${m.name}: ${m.action === 'none' ? 'unchanged' : m.action}`)).join(' · ')}</div>` : ''}</td></tr>`).join('')}
      </tbody>
    </table>
    <div style="display:flex;justify-content:flex-end;margin-top:10px">
      <button class="btn btn-sm btn-accent" id="ro-run" type="button" ${pf.ready ? '' : 'disabled'}>Roll out to ${plural(pf.ready, 'target')}</button>
    </div>`;
  wireFilter(out, 'ro-pf', 'tbody tr.ro-pfrow');
  const run = out.querySelector('#ro-run');
  // The plan is for the inputs as they were: a change to any of them retires it and asks for a new preflight.
  const off = () => {
    box.removeEventListener('input', onInput);
    box.removeEventListener('change', onInput);
  };
  box._roPreflightOff = off;
  const stale = () => {
    off();
    out.innerHTML = '<p style="font-size:12px;color:var(--warning)">The rollout settings changed after this preflight. Run Preflight again.</p>';
  };
  function onInput(e) {
    if (!out.contains(e.target) && !e.target.closest('.lf-bar')) stale();
  }
  box.addEventListener('input', onInput);
  box.addEventListener('change', onInput);
  run.addEventListener('click', async () => {
    // Select all / none and a reloaded credential table change the request without an input event.
    if (JSON.stringify(rolloutRequest(box)) !== JSON.stringify(req)) { stale(); return; }
    off();
    run.disabled = true;
    try {
      const r = await post(`/api/templates/${enc(_current.template.id)}/rollouts`, req);
      watchRollout(r.rollout_id, out, () => openTemplate(_current.template.id));
    } catch (e) {
      toast(e.message, 'error');
      run.disabled = false;
    }
  });
}

// ── Rollout progress and history ─────────────────────────────────────────────

/** Rows in the order given by `order` (status names), the rest after, stable within a status. */
function problemsFirst(rows, order) {
  const rank = (st) => { const n = order.indexOf(st); return n < 0 ? order.length : n; };
  return rows.map((r, n) => [r, n]).sort((a, b) => rank(a[0].status) - rank(b[0].status) || a[1] - b[1]).map(x => x[0]);
}

const RUN_ORDER = ['failed', 'running', 'pending', 'rolled_back', 'skipped', 'succeeded'];

function rolloutTable(r) {
  const by = {};
  r.targets.forEach(t => { by[t.status] = (by[t.status] || 0) + 1; });
  const total = r.targets.length || 1;
  const done = r.targets.filter(t => !['pending', 'running'].includes(t.status)).length;
  const big = r.targets.length >= THRESHOLD;
  const seg = (st, color) => (by[st] ? `<div style="width:${(100 * by[st]) / total}%;background:${color}" title="${by[st]} ${st}"></div>` : '');
  return `
    <div style="display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap">
      <div style="font-size:13px"><strong style="font-weight:500">${esc(r.template_name)}</strong> v${esc(r.version)}: ${planChip(r.status)}
        <span style="color:var(--text-secondary)">${done} of ${r.targets.length} done</span>
        ${big ? RUN_ORDER.filter(st => by[st]).map(st => `&middot; <span style="color:${PLAN_COLOR[st]}">${by[st]} ${esc(st.replace('_', ' '))}</span>`).join(' ') : ''}</div>
      ${['completed', 'halted'].includes(r.status) && r.targets.some(t => t.status === 'succeeded')
        ? '<button class="btn btn-sm btn-ghost ro-rollback" type="button">Roll back this rollout</button>' : ''}
    </div>
    ${big ? `<div style="display:flex;height:6px;border-radius:3px;overflow:hidden;background:var(--border-dim);margin-top:8px">
      ${seg('succeeded', 'var(--success)')}${seg('failed', 'var(--error)')}${seg('skipped', 'var(--text-secondary)')}${seg('rolled_back', 'var(--text-secondary)')}${seg('running', 'var(--info)')}</div>` : ''}
    ${filterBar('ro-run', r.targets.length, { placeholder: 'Search targets',
      statuses: [['', 'Every target'], ...RUN_ORDER.filter(st => by[st]).map(st => [st, st.replace('_', ' ')])] })}
    <table class="data-table" style="width:100%;font-size:12px;margin-top:8px">
      <thead><tr><th>Target</th><th>Status</th><th>Action</th><th>Detail</th></tr></thead>
      <tbody>${(big ? problemsFirst(r.targets, RUN_ORDER) : r.targets).map(t => `
        <tr class="ro-runrow" data-search="${attr(searchText(tLabel(t.instance_name, t.project_name, t.project_id), t.message))}" data-status="${attr(t.status)}"><td>${esc(tLabel(t.instance_name, t.project_name, t.project_id))}${t.status === 'rolled_back' ? '' : n8nLink(t.workflow_url, 'n8n ↗')}</td><td>${planChip(t.status)}</td><td>${esc(t.action)}${t.activated ? ' (active)' : ''}</td>
          <td>${esc(t.message || '')}${unmappedCell(t.unmapped)}</td></tr>`).join('')}</tbody>
    </table>`;
}

function watchRollout(id, el, onDone) {
  stopPoll();
  const tick = async () => {
    let r;
    try { r = await get(`/api/templates/rollouts/${enc(id)}`); } catch (e) { el.innerHTML = errBox(e.message); return; }
    const state = filterState(el, 'ro-run');
    el.innerHTML = rolloutTable(r);
    wireFilter(el, 'ro-run', 'tbody tr.ro-runrow', { state });
    bindRollback(el, id, () => watchRollout(id, el, onDone));
    if (r.status === 'running' || r.status === 'rolling_back') { _pollTimer = setTimeout(tick, 1500); return; }
    if (onDone) {
      toast(`Rollout ${r.status}: ${r.targets.filter(t => t.status === 'succeeded').length} succeeded, ${r.targets.filter(t => t.status === 'failed').length} failed`, r.status === 'completed' ? 'success' : 'warning');
      const cb = onDone;
      onDone = null;
      setTimeout(async () => { await cb(); }, 1200);
    }
  };
  tick();
}

function bindRollback(el, id, after) {
  const b = el.querySelector('.ro-rollback');
  if (!b) return;
  b.addEventListener('click', async () => {
    if (!confirm('Roll back every target this rollout wrote to? Replaced workflows get their previous definition back, created ones are deleted.')) return;
    b.disabled = true;
    try {
      const r = await post(`/api/templates/rollouts/${enc(id)}/rollback`, {});
      toast(`Rolled back ${r.rolled_back}${r.failed ? `, ${r.failed} failed` : ''}`, r.failed ? 'warning' : 'success');
      after();
    } catch (e) {
      toast(e.message, 'error');
      b.disabled = false;
    }
  });
}

async function renderRolloutList() {
  const el = body();
  el.innerHTML = '<div class="spinner"></div>';
  let rows = [];
  try { rows = (await get('/api/templates/rollouts')).rollouts || []; } catch (e) { el.innerHTML = errBox(e.message); return; }
  el.innerHTML = rows.length ? `
    <div class="card" style="padding:0;overflow:auto">
      <table class="data-table" style="width:100%;font-size:13px">
        <thead><tr><th>Started</th><th>Template</th><th>Status</th><th>Targets</th></tr></thead>
        <tbody>${rows.map(r => `
          <tr class="ro-row" data-id="${attr(r.id)}" style="cursor:pointer">
            <td>${esc(r.created_at)}</td><td>${esc(r.template_name)} v${esc(r.version)}</td><td>${planChip(r.status)}</td>
            <td><span style="color:var(--success)">${r.succeeded} ok</span>${r.failed ? ` &middot; <span style="color:var(--error)">${r.failed} failed</span>` : ''}${r.skipped ? ` &middot; ${r.skipped} skipped` : ''} of ${r.target_count}</td>
          </tr>`).join('')}</tbody>
      </table>
    </div>
    <div id="ro-detail" style="margin-top:16px"></div>` : '<div class="empty-state" style="padding:32px"><p>No rollouts yet.</p></div>';
  el.querySelectorAll('.ro-row').forEach(r => r.addEventListener('click', () => {
    const d = el.querySelector('#ro-detail');
    d.innerHTML = '<div class="card" style="padding:16px"><div class="spinner"></div></div>';
    const inner = d.querySelector('.card');
    watchRollout(r.dataset.id, inner, null);
  }));
}

// ── Groups ───────────────────────────────────────────────────────────────────

async function renderGroups(editing = null) {
  await loadInstances();
  const el = body();
  const g = editing ? _groups.find(x => x.id === editing) : null;
  const gm = g ? (g.members || []) : [];
  const members = new Set(gm.filter(m => !m.project_id).map(m => m.instance_id));   // whole instances
  const projOf = (iid) => new Set(gm.filter(m => m.instance_id === iid && m.project_id).map(m => m.project_id));
  // Members outside this view (another workspace) are not listed; saving keeps them.
  const hidden = g ? gm.filter(m => !_instances.some(i => i.id === m.instance_id)).length + (g.hidden_members || 0) : 0;
  const memberLabel = (m) => {
    const name = m.instance_name || instName(m.instance_id);
    return m.project_id ? tLabel(name, m.project_name, m.project_id) : `${name} › ${ALL_TEAM}`;
  };
  el.innerHTML = `
    <div class="card" style="padding:16px">
      <strong style="font-size:14px">${g ? `Edit ${esc(g.name)}` : 'New group'}</strong>
      <p style="font-size:12px;color:var(--text-secondary);margin:4px 0 12px">A group is a named set of instances, or of n8n projects on them, to roll out to together. Ticking an instance means all of its team projects, never its personal project; open Projects to pick some of them, or its personal project. An instance can be in several groups.${hidden ? ` ${plural(hidden, 'member')} outside this view ${hidden === 1 ? 'is' : 'are'} kept.` : ''}</p>
      <div style="display:flex;gap:12px;flex-wrap:wrap">
        <label style="flex:1;min-width:200px;margin:0"><span style="font-size:12px;color:var(--text-secondary)">Name</span>
          <input id="grp-name" maxlength="80" value="${attr(g ? g.name : '')}"></label>
        <label style="flex:2;min-width:240px;margin:0"><span style="font-size:12px;color:var(--text-secondary)">Description (optional)</span>
          <input id="grp-desc" maxlength="500" value="${attr(g ? g.description : '')}"></label>
      </div>
      <div style="margin-top:10px;max-height:320px;overflow:auto;border:1px solid var(--border-dim);border-radius:var(--radius)">
        ${_instances.map((i, n) => {
          const picked = projOf(i.id);
          return `
          <div style="padding:6px 10px;border-bottom:1px solid var(--border-dim)">
            <div style="display:flex;gap:8px;align-items:center;font-size:13px">
              <input type="checkbox" class="grp-inst" id="grp-i-${n}" value="${attr(i.id)}" style="width:auto;margin:0" title="All team projects on this instance, not its personal project" ${members.has(i.id) ? 'checked' : ''}>
              <label for="grp-i-${n}" style="margin:0">${esc(i.name)}</label>
              <a href="#" class="grp-proj-btn" data-inst="${attr(i.id)}" data-box="grp-p-${n}" style="font-size:11px;white-space:nowrap">Projects ▸</a>
              <span style="flex:1"></span>
              ${(i.groups || []).map(chip).join(' ')}
              ${picked.size ? chip(`${picked.size} ${picked.size === 1 ? 'project' : 'projects'}`) : ''}
            </div>
            <div id="grp-p-${n}" hidden style="padding:4px 0 2px 26px"></div>
          </div>`;
        }).join('') || '<div style="padding:10px;font-size:12px;color:var(--text-secondary)">No instances connected.</div>'}
      </div>
      <div style="display:flex;gap:8px;justify-content:flex-end;margin-top:12px">
        ${g ? '<button class="btn btn-sm btn-ghost" id="grp-cancel" type="button">Cancel</button>' : ''}
        <button class="btn btn-sm btn-primary" id="grp-save" type="button">${g ? 'Save group' : 'Create group'}</button>
      </div>
    </div>
    <div class="card" style="padding:0;margin-top:16px;overflow:auto">
      ${_groups.length ? `
      <table class="data-table" style="width:100%;font-size:13px">
        <thead><tr><th>Group</th><th>Members</th><th></th></tr></thead>
        <tbody>${_groups.map(x => `
          <tr><td><strong style="font-weight:500">${esc(x.name)}</strong>${x.description ? `<div style="font-size:11px;color:var(--text-secondary)">${esc(x.description)}</div>` : ''}</td>
            <td style="display:flex;gap:4px;flex-wrap:wrap">${(x.members || []).map(m => chip(memberLabel(m))).join('') || '<span style="font-size:12px;color:var(--text-secondary)">empty</span>'}</td>
            <td style="text-align:right;white-space:nowrap">
              <button class="btn btn-sm btn-ghost grp-edit" data-id="${attr(x.id)}" type="button">Edit</button>
              <button class="btn btn-sm btn-ghost grp-del" data-id="${attr(x.id)}" type="button" style="color:var(--error)">Delete</button></td></tr>`).join('')}
        </tbody>
      </table>` : '<div class="empty-state" style="padding:20px"><p>No groups yet.</p></div>'}
    </div>`;
  el.querySelector('#grp-cancel')?.addEventListener('click', () => renderGroups());
  wireProjectToggles(el, 'grp-proj-btn', (box, iid) => fillProjects(box, iid, 'grp-proj', projOf(iid)));
  el.querySelector('#grp-save').addEventListener('click', async () => {
    // Projects of an instance whose list was never opened, or did not load, keep what the group had.
    // The personal entry is on the page once a box has rendered, even when team projects were not listed.
    const boxOf = (b) => el.querySelector(`#${b.dataset.box}`);
    const opened = new Set([...el.querySelectorAll('.grp-proj-btn')].filter(b => boxOf(b).dataset.listed).map(b => b.dataset.inst));
    const shown = new Set([...el.querySelectorAll('.grp-proj-btn')].filter(b => boxOf(b).dataset.shown).map(b => b.dataset.inst));
    const kept = gm.filter(m => m.project_id && _instances.some(i => i.id === m.instance_id)
      && !(m.project_id === PERSONAL ? shown : opened).has(m.instance_id));
    const payload = {
      name: el.querySelector('#grp-name').value.trim(),
      description: el.querySelector('#grp-desc').value,
      instance_ids: [...el.querySelectorAll('.grp-inst:checked')].map(c => c.value),
      members: [
        ...kept.map(m => ({ instance_id: m.instance_id, project_id: m.project_id, project_name: m.project_name })),
        ...[...el.querySelectorAll('.grp-proj:checked')].map(c => ({ instance_id: c.dataset.inst, project_id: c.value, project_name: c.dataset.name })),
      ],
    };
    if (!payload.name) { toast('Give the group a name.', 'warning'); return; }
    try {
      if (g) await put(`/api/templates/groups/${enc(g.id)}`, payload);
      else await post('/api/templates/groups', payload);
      toast(g ? 'Group saved' : 'Group created', 'success');
      renderGroups();
    } catch (e) {
      toast(e.message, 'error');
    }
  });
  el.querySelectorAll('.grp-edit').forEach(b => b.addEventListener('click', () => renderGroups(b.dataset.id)));
  el.querySelectorAll('.grp-del').forEach(b => b.addEventListener('click', async () => {
    const x = _groups.find(y => y.id === b.dataset.id);
    if (!confirm(`Delete group '${x?.name}'? Its instances are not affected.`)) return;
    try { await del(`/api/templates/groups/${enc(b.dataset.id)}`); renderGroups(); } catch (e) { toast(e.message, 'error'); }
  }));
}
