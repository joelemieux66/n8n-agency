/**
 * Settings > Instances > Workspaces card.
 *
 * A workspace scopes what the dashboard shows. In edge mode it is not a
 * security boundary and the card says so: every operator can switch between
 * workspaces. With accounts, workspaces belong to the organization and a
 * member sees the ones on their membership. Secret resolution ignores them.
 */

import { get, post, put, del, getWorkspace } from '../api.js';
import * as toast from '../components/toast.js';
import { openModal } from '../components/modal.js';
import { esc, attr, jsStr } from '../lib/html.js';

const COLORS = ['#FF91AC', '#60a5fa', '#34d399', '#fbbf24', '#a78bfa', '#f472b6', '#38bdf8', '#fb923c'];

export async function renderWorkspacesCard(el) {
  const accounts = (window.__auth?.mode || 'edge') !== 'edge';
  el.innerHTML = `
    <div class="card" style="margin-bottom:16px">
      <div class="card-header">
        <span class="card-title">Workspaces</span>
        <button class="btn btn-sm btn-primary" onclick="window.__addWorkspace()">+ Add workspace</button>
      </div>
      <p style="font-size:12px;color:var(--text-secondary);margin-bottom:12px">
        A workspace scopes what you see: instances, errors, promotions, and agent runs.
        ${accounts
          ? 'Workspaces belong to this organization: admins see all of them, members see the ones on their membership. Secrets resolve regardless of scope.'
          : 'It is <strong>not a security boundary</strong>: every operator can switch between workspaces, and secrets resolve regardless of scope.'}
      </p>
      <div id="ws-list"><div class="spinner"></div></div>
    </div>
  `;
  window.__addWorkspace = addWorkspace;
  window.__renameWorkspace = renameWorkspace;
  window.__removeWorkspace = removeWorkspace;
  window.__wsProjects = projectsModal;
  loadWorkspaces();
}

export async function fetchWorkspaces() {
  try {
    return (await get('/api/workspaces')).workspaces || [];
  } catch { return []; }
}

async function loadWorkspaces() {
  const el = document.getElementById('ws-list');
  if (!el) return;
  const workspaces = await fetchWorkspaces();
  const current = getWorkspace();
  el.innerHTML = `<div class="table-wrap"><table>
    <thead><tr><th></th><th>Name</th><th>Instances</th><th></th></tr></thead>
    <tbody>${workspaces.map(ws => `
      <tr>
        <td><span class="instance-dot" style="background:${attr(ws.color || 'var(--accent)')}"></span></td>
        <td style="font-weight:500">
          ${esc(ws.name)}
          ${ws.id === current ? '<span class="pill pill-success" style="font-size:9px;margin-left:4px">CURRENT</span>' : ''}
          <div style="font-family:var(--font-mono);font-size:11px;color:var(--text-dim)">${esc(ws.id)}</div>
        </td>
        <td style="font-size:12px;color:var(--text-dim)">${ws.instance_count}</td>
        <td style="white-space:nowrap">
          <button class="btn btn-sm btn-ghost"
                  onclick="window.__renameWorkspace('${jsStr(ws.id)}','${jsStr(ws.name)}','${jsStr(ws.color)}')">Rename</button>
          <button class="btn btn-sm btn-ghost"
                  onclick="window.__wsProjects('${jsStr(ws.id)}','${jsStr(ws.name)}','${jsStr(ws.color)}')"
                  title="n8n team project this workspace owns on each licensed instance">Projects</button>
          ${ws.id === 'default' || workspaces.length <= 1
            ? '<span class="pill pill-neutral" style="font-size:9px" title="An organization keeps at least one workspace">Permanent</span>'
            : `<button class="btn btn-sm btn-ghost btn-danger"
                       onclick="window.__removeWorkspace('${jsStr(ws.id)}','${jsStr(ws.name)}',${ws.instance_count})">Remove</button>`}
        </td>
      </tr>
    `).join('')}</tbody>
  </table></div>`;
}

function formBody(name, color) {
  const body = document.createElement('div');
  body.innerHTML = `
    <label style="display:block">
      Name
      <input type="text" id="ws-name" value="${attr(name)}" placeholder="Acme" style="width:100%">
    </label>
    <label style="display:block;margin-top:10px">
      Color
      <div id="ws-colors" style="display:flex;gap:6px;flex-wrap:wrap;margin-top:6px">
        ${COLORS.map(c => `
          <span class="ws-swatch" data-color="${c}"
                style="display:inline-block;width:20px;height:20px;border-radius:50%;background:${c};cursor:pointer;
                       border:2px solid ${c === color ? 'var(--text-primary)' : 'transparent'}"></span>
        `).join('')}
      </div>
      <input type="hidden" id="ws-color" value="${attr(color || COLORS[0])}">
    </label>
  `;
  body.querySelectorAll('.ws-swatch').forEach(sw => {
    sw.addEventListener('click', () => {
      body.querySelectorAll('.ws-swatch').forEach(s => { s.style.borderColor = 'transparent'; });
      sw.style.borderColor = 'var(--text-primary)';
      body.querySelector('#ws-color').value = sw.dataset.color;
    });
  });
  return body;
}

async function addWorkspace() {
  const body = formBody('', COLORS[1]);
  if (!await openModal({ title: 'New workspace', body, confirmLabel: 'Create' })) return;
  const name = body.querySelector('#ws-name').value.trim();
  if (!name) { toast.error('A workspace needs a name'); return; }
  try {
    await post('/api/workspaces', { name, color: body.querySelector('#ws-color').value });
    toast.success(`Created ${name}`);
    await refresh();
  } catch (e) { toast.error(e.message); }
}

async function renameWorkspace(id, name, color) {
  const body = formBody(name, color || COLORS[0]);
  if (!await openModal({ title: `Rename ${name}`, body, confirmLabel: 'Save' })) return;
  const newName = body.querySelector('#ws-name').value.trim();
  if (!newName) { toast.error('A workspace needs a name'); return; }
  try {
    await put(`/api/workspaces/${encodeURIComponent(id)}`, {
      name: newName, color: body.querySelector('#ws-color').value,
    });
    toast.success('Saved');
    await refresh();
  } catch (e) { toast.error(e.message); }
}

async function removeWorkspace(id, name, count) {
  if (count > 0) {
    toast.error(`${name} still holds ${count} instance(s). Move them out first.`);
    return;
  }
  const ok = await openModal({
    title: `Remove ${name}?`,
    body: 'The workspace is removed. Nothing else is deleted.',
    confirmLabel: 'Remove',
    danger: true,
  });
  if (!ok) return;
  try {
    await del(`/api/workspaces/${encodeURIComponent(id)}`);
    toast.success(`Removed ${name}`);
    // Standing in the workspace that just went away: fall back to fleet-wide.
    if (getWorkspace() === id && window.__switchWorkspace) await window.__switchWorkspace('all');
    await refresh();
  } catch (e) { toast.error(e.message); }
}

async function refresh() {
  await loadWorkspaces();
  if (window.__refreshWorkspaces) await window.__refreshWorkspaces();
  if (window.__refreshSettingsInstances) await window.__refreshSettingsInstances();
}

// Workspace -> n8n team project mapping, one row per instance in the workspace.
async function projectsModal(id, name, color) {
  const existing = document.getElementById('ws-projects-modal');
  if (existing) existing.remove();
  const modal = document.createElement('div');
  modal.id = 'ws-projects-modal';
  modal.className = 'modal';
  modal.onclick = (e) => { if (e.target === modal) modal.remove(); };
  modal.innerHTML = `
    <div class="modal-content" style="max-width:720px">
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">
        <h2 style="margin:0;display:flex;align-items:center;gap:8px">
          <span class="instance-dot" style="background:${attr(color || 'var(--accent)')}"></span>${esc(name)} &ndash; Projects
        </h2>
        <button class="btn btn-sm btn-ghost" onclick="this.closest('.modal').remove()" style="font-size:18px">&times;</button>
      </div>
      <p style="font-size:12px;color:var(--text-secondary);margin-bottom:10px">
        On a licensed n8n this workspace owns one team project per instance. AGD roles map to project roles:
        viewer &rarr; Project Viewer, operator &rarr; Project Editor, admin &rarr; Project Admin.
      </p>
      <div id="wsp-body"><div class="spinner"></div></div>
    </div>`;
  document.body.appendChild(modal);
  const body = modal.querySelector('#wsp-body');
  const render = async () => {
    let data;
    try { data = await get(`/api/workspaces/${encodeURIComponent(id)}/projects`); }
    catch (e) { body.innerHTML = `<p style="color:var(--error)">${esc(e.message)}</p>`; return; }
    if (!data.instances.length) { body.innerHTML = '<p style="font-size:12px;color:var(--text-dim)">No instances in this workspace yet. Move one in from Settings &gt; Instances.</p>'; return; }
    body.innerHTML = data.instances.map(row => {
      const s = row.support;
      const state = row.project
        ? `<span class="pill pill-info" style="font-size:9px">${esc(row.project.name)}</span>`
        : (s.projects ? '<span class="pill pill-neutral" style="font-size:9px">Not linked</span>'
                      : `<span class="pill pill-neutral" style="font-size:9px" title="${attr(s.reason)}">${s.projects === null ? 'Unprobed' : 'Unavailable'}</span>`);
      return `<div class="card" style="margin-bottom:10px" data-inst="${attr(row.instance_id)}">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px">
          <div><b>${esc(row.instance_name)}</b> ${state}</div>
          <div style="white-space:nowrap">
            ${s.projects ? `<button class="btn btn-sm btn-ghost" data-act="open">${row.project ? 'Manage' : 'Link'}</button>` : ''}
            ${row.project ? '<button class="btn btn-sm btn-ghost btn-danger" data-act="unlink">Unlink</button>' : ''}
          </div>
        </div>
        <div class="wsp-detail" style="display:none;margin-top:8px"></div>
      </div>`;
    }).join('');
  };
  body.addEventListener('click', async (e) => {
    const btn = e.target.closest('button[data-act]');
    if (!btn) return;
    const card = btn.closest('[data-inst]');
    const iid = card.dataset.inst;
    const detail = card.querySelector('.wsp-detail');
    try {
      if (btn.dataset.act === 'unlink') {
        if (!confirm('Forget this mapping? The n8n project and its workflows stay as they are.')) return;
        await del(`/api/workspaces/${encodeURIComponent(id)}/projects/${iid}`);
        toast.success('Unlinked');
        await render();
      } else if (btn.dataset.act === 'open') {
        detail.style.display = '';
        detail.innerHTML = '<div class="spinner"></div>';
        await renderDetail(iid, detail);
      } else if (btn.dataset.act === 'link') {
        const sel = detail.querySelector('.wsp-project');
        const bodyReq = sel.value === '__create' ? { create: true, name } : { project_id: sel.value };
        await put(`/api/workspaces/${encodeURIComponent(id)}/projects/${iid}`, bodyReq);
        toast.success('Linked');
        await render();
      } else if (btn.dataset.act === 'members') {
        const members = [...detail.querySelectorAll('.wsp-member')].filter(r => r.querySelector('.wsp-on').checked)
          .map(r => ({ user_id: r.dataset.user, role: r.querySelector('.wsp-role').value }));
        const r = await put(`/api/workspaces/${encodeURIComponent(id)}/projects/${iid}/members`, { members });
        toast.success(`${r.count} member(s) set`);
        await renderDetail(iid, detail);
      } else if (btn.dataset.act === 'move') {
        const ids = [...detail.querySelectorAll('.wsp-wf:checked')].map(i => i.value);
        if (!ids.length) { toast.error('Pick at least one workflow'); return; }
        const r = await post(`/api/workspaces/${encodeURIComponent(id)}/projects/${iid}/move`, { workflow_ids: ids });
        r.failed.length ? toast.error(`${r.moved.length} moved, ${r.failed.length} failed: ${r.failed[0].error}`) : toast.success(`${r.moved.length} workflow(s) moved into ${r.project.name}`);
        await renderDetail(iid, detail);
      }
    } catch (err) { toast.error(err.message); }
  });
  const renderDetail = async (iid, detail) => {
    const d = await get(`/api/workspaces/${encodeURIComponent(id)}/projects/${iid}`);
    const s = d.support;
    if (!d.project) {
      detail.innerHTML = `<div style="display:flex;gap:8px;align-items:center">
        <select class="wsp-project" style="min-width:220px">
          ${s.can_create ? `<option value="__create">Create "${esc(name)}"</option>` : ''}
          ${d.team_projects.map(p => `<option value="${attr(p.id)}">${esc(p.name)}</option>`).join('')}
        </select>
        <button class="btn btn-sm btn-primary" data-act="link">Link</button>
        ${!s.can_create ? '<small style="color:var(--text-dim)">The instance key cannot create projects; mint a new key on the instance row.</small>' : ''}
      </div>`;
      return;
    }
    const memberOf = Object.fromEntries(d.members.map(m => [m.user_id, m]));
    const users = d.users.length ? d.users : d.members.map(m => ({ id: m.user_id, email: m.email, global_role: '' }));
    detail.innerHTML = `
      <div style="font-size:12px;font-weight:500;margin:6px 0">Members of ${esc(d.project.name)}</div>
      ${users.length ? `<table style="font-size:12px"><tbody>${users.map(u => {
        const m = memberOf[u.id];
        const locked = m && !m.role; // personalOwner or a custom role AGD does not map
        return `<tr class="wsp-member" data-user="${attr(u.id)}">
          <td><input type="checkbox" class="wsp-on" ${m ? 'checked' : ''} ${locked ? 'disabled' : ''}></td>
          <td>${esc(u.email)}</td>
          <td>${locked ? esc(m.n8n_role) : `<select class="wsp-role">${['viewer', 'operator', 'admin'].map(r => `<option value="${r}" ${m && m.role === r ? 'selected' : ''}>${r}</option>`).join('')}</select>`}</td>
        </tr>`;
      }).join('')}</tbody></table>
      <button class="btn btn-sm btn-primary" data-act="members" style="margin-top:6px" ${s.can_manage_members ? '' : 'disabled title="The instance key cannot manage members; mint a new key"'}>Save members</button>`
        : '<small style="color:var(--text-dim)">The instance key cannot list users; mint a new key on the instance row.</small>'}
      <div style="font-size:12px;font-weight:500;margin:12px 0 6px">Workflows</div>
      <div style="font-size:12px;color:var(--text-dim)">${d.workflows_inside.length} in the project</div>
      ${d.workflows_outside.length ? `<div style="max-height:180px;overflow:auto;margin-top:4px">${d.workflows_outside.map(w =>
        `<label style="display:block;font-size:12px"><input type="checkbox" class="wsp-wf" value="${attr(w.id)}"> ${esc(w.name)}${w.active ? ' <span class="pill pill-success" style="font-size:9px">active</span>' : ''}</label>`).join('')}</div>
      <button class="btn btn-sm btn-ghost" data-act="move" style="margin-top:6px" ${s.can_move ? '' : 'disabled'}>Move selected into ${esc(d.project.name)}</button>` : ''}
    `;
  };
  await render();
}
