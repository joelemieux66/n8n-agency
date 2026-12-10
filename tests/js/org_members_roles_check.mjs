// Members table checks for frontend/js/views/settings-org.js.
//
// The table is rendered from a members payload and the two selects of each row are read
// back. Three properties:
//
//   1. The org role select offers owner, admin and member, nothing else.
//   2. A member with no `*` workspace role shows a placeholder, not the first role in the list,
//      so picking any role fires a change.
//   3. A member with a `*` role shows that role and no placeholder.
//
// Exits non-zero (failing the pytest wrapper) on any violation.

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { loadHtmlLib } from './html_lib.mjs';

const here = dirname(fileURLToPath(import.meta.url));
const src = readFileSync(join(here, '..', '..', 'frontend', 'js', 'views', 'settings-org.js'), 'utf8')
  .replace(/^import .*$/gm, '')
  .replace(/export\s+(async\s+)?function/g, '$1function');

const base = { display_name: 'A', email: 'a@x.test', has_password: true, mfa_enabled: false, last_login_at: null };
const members = [
  { ...base, user_id: 'u_owner', org_role: 'owner', workspace_roles: { '*': 'admin' }, managed_by: 'admin' },
  { ...base, user_id: 'u_none', org_role: 'member', workspace_roles: {}, managed_by: 'admin' },
  { ...base, user_id: 'u_idp', org_role: 'member', workspace_roles: {}, managed_by: 'idp' },
  { ...base, user_id: 'u_some', org_role: 'member', workspace_roles: { ws_a: 'operator' }, managed_by: 'admin' },
  { ...base, user_id: 'u_op', org_role: 'member', workspace_roles: { '*': 'operator' }, managed_by: 'admin' },
];

const factory = new Function(
  'get', 'post', 'put', 'patch', 'del', 'toast', 'stepUp', 'ssoPopup', 'orgId', 'document', 'window', 'esc', 'attr',
  src + '\n;return { renderMembers };',
);
const noop = async () => ({});
const { esc, attr } = loadHtmlLib();
const { renderMembers } = factory(
  async () => ({ members }), noop, noop, noop, noop, { success() {}, error() {} }, noop, noop, () => 'default', {}, {}, esc, attr,
);

const box = { innerHTML: '', textContent: '', querySelectorAll: () => [] };
await renderMembers(box, 'owner');

const failures = [];
const check = (name, ok) => { if (!ok) failures.push(name); };

// One entry per row: the opening tag and the options of each select.
function selects(rowHtml) {
  const out = {};
  for (const m of rowHtml.matchAll(/<select class="(mem-role|mem-ws)"([^>]*)>([\s\S]*?)<\/select>/g)) {
    const options = [...m[3].matchAll(/<option value="([^"]*)"([^>]*)>([^<]*)<\/option>/g)]
      .map((o) => ({ value: o[1], selected: /\bselected\b/.test(o[2]), disabled: /\bdisabled\b/.test(o[2]), text: o[3] }));
    out[m[1]] = { disabled: /\bdisabled\b/.test(m[2]), options };
  }
  return out;
}
const rows = {};
for (const m of box.innerHTML.matchAll(/<tr data-id="([^"]+)">([\s\S]*?)<\/tr>/g)) rows[m[1]] = selects(m[2]);

check('one row per member', Object.keys(rows).length === members.length);
for (const [id, row] of Object.entries(rows)) {
  const roles = (row['mem-role'] || { options: [] }).options.map((o) => o.value);
  check(`org roles are owner, admin, member (${id})`, roles.join(',') === 'owner,admin,member');
}
const shown = (id) => ((rows[id] || {})['mem-ws'] || { options: [] }).options.filter((o) => o.selected);
const placeholder = (id, text) => {
  const sel = shown(id);
  check(`${id}: one selected option`, sel.length === 1);
  check(`${id}: placeholder "${text}"`, sel[0] && sel[0].value === '' && sel[0].disabled && sel[0].text === text);
};
placeholder('u_none', 'none');
placeholder('u_idp', 'none');
placeholder('u_some', 'per workspace');
check('u_op: operator selected', shown('u_op').length === 1 && shown('u_op')[0].value === 'operator');
check('u_op: no placeholder', rows.u_op['mem-ws'].options.every((o) => o.value !== ''));
check('u_none: select enabled', rows.u_none['mem-ws'].disabled === false);
check('u_idp: select disabled', rows.u_idp['mem-ws'].disabled === true && rows.u_idp['mem-role'].disabled === true);
check('owner: no workspace select', !rows.u_owner['mem-ws']);

if (failures.length) {
  console.error(failures.join('\n'));
  process.exit(1);
}
console.log('ok');
