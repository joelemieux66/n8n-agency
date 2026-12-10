// Escaping checks for frontend/js/wizard.js.
//
// The wizard writes typed keys, instance names and URLs, and server-supplied
// template, model and credential-type strings into HTML attributes, then reads
// the inputs back from the DOM on "Add another", on typing and on Next. Each
// step is rendered with hostile values and with plain ones. Two properties:
//
//   1. Every control holds exactly the string it was given (the value round-trips).
//   2. The hostile render has the same tags and attribute names as the plain one.
//
// Exits non-zero (failing the pytest wrapper) on any violation.

import { loadWizard, tags, shape, settle, checker } from './wizard_harness.mjs';

const HOSTILE = [
  '{"type":"service_account","private_key":"-----BEGIN PRIVATE KEY-----\\nMIIE\\n-----END PRIVATE KEY-----\\n"}',
  '"><img src=x onerror=window.pwned=1>',
  '&quot;',
  'x" onmouseover="window.pwned=1',
  "it's <b>&amp; co",
];
const PLAIN = HOSTILE.map((_, i) => `plain${i}`);
const STEP = { stack: 1, secrets: 2, n8n: 3, ai: 4, mirror: 5 };

const { check, report } = checker();
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);

const tid = (s, i) => `t${i}${s}`;
const routes = (v) => async (path) => {
  if (path === '/api/containers/templates') {
    return { templates: v.map((s, i) => ({
      id: tid(s, i), name: s, description: s, bundle: false, community: false, auto_secrets: [],
      fields: [
        { id: 'instance_name', label: 'Instance name', type: 'text', default: 'x' },
        { id: `f${s}`, label: s, type: 'text', default: s, placeholder: s },
      ],
    })) };
  }
  if (path === '/api/containers/status') return { reachable: true };
  if (path.startsWith('/api/assistant/models')) return { models: v.map((s) => ({ id: s, name: s })) };
  if (path === '/api/n8n/instances') return { instances: [{ id: 'inst1', name: v[1], url: v[1], active: true }] };
  if (path.startsWith('/api/n8n-credentials/')) {
    return { types: v.map((s) => ({ type: s, display_name: s, name_patterns: [] })) };
  }
  if (path === '/api/admin/secrets') return { secrets: v.map((s) => ({ name: s, kind: 'simple' })) };
  return {};
};

function at(v, step, path = 'have-n8n') {
  const w = loadWizard({ get: routes(v), post: async () => ({}) });
  w.wizard.open();
  w.wizard.state.data.path = path;
  w.wizard.state.step = step;
  return w;
}

async function secrets(v, label) {
  const w = at(v, STEP.secrets);
  const { state } = w.wizard;
  state.data.secrets = v.map((s) => ({ name: s, value: s }));
  w.wizard.render();
  const html = w.dom.body.innerHTML;
  const held = (cls) => w.document.querySelectorAll(cls).map((el) => el.value);
  check(`${label} secrets: value inputs hold the values`, same(held('.wizard-secret-value'), v));
  check(`${label} secrets: name inputs hold the names`, same(held('.wizard-secret-name'), v));

  // "Add another" reads every row back from the DOM and renders again.
  await w.document.getElementById('wizard-secret-add').fire('click');
  check(`${label} secrets: Add another keeps the values`, same(state.data.secrets.map((r) => r.value), [...v, '']));
  check(`${label} secrets: values survive the re-render`, same(held('.wizard-secret-value'), [...v, '']));

  // So does typing in any row.
  const lastName = w.document.querySelectorAll('.wizard-secret-name').at(-1);
  const lastValue = w.document.querySelectorAll('.wizard-secret-value').at(-1);
  lastName.value = 'EXTRA';
  lastValue.value = 'typed';
  await lastValue.fire('input');
  check(`${label} secrets: typing keeps the other rows`, same(state.data.secrets.map((r) => r.value), [...v, 'typed']));

  // Next saves what the rows held.
  await w.wizard.advance();
  const saved = w.calls.post.filter(([p]) => p === '/api/admin/secrets').map(([, b]) => b.value);
  check(`${label} secrets: Next saves the values as typed`, same(saved, [...v, 'typed']));
  return html;
}

async function stackPicker(v, label) {
  const w = at(v, STEP.stack, 'stand-up-stack');
  const { state } = w.wizard;
  w.wizard.render();
  await settle();
  for (const sel of Object.values(state.data.stack.selected)) sel.selected = true;
  w.wizard.render();
  const html = w.dom.body.innerHTML;
  const ids = v.map(tid);
  const fields = w.document.querySelectorAll('.wizard-stack-field');
  check(`${label} stack: field values`, same(fields.map((el) => el.value), v));
  check(`${label} stack: field placeholders`, same(fields.map((el) => el.tag.attrs.placeholder), v));
  check(`${label} stack: field template ids`, same(fields.map((el) => el.dataset.tid), ids));
  check(`${label} stack: field ids`, same(fields.map((el) => el.dataset.fid), v.map((s) => `f${s}`)));
  const boxes = w.document.querySelectorAll('.wizard-stack-check');
  check(`${label} stack: checkbox values`, same(boxes.map((el) => el.value), ids));
  check(`${label} stack: checkbox template ids`, same(boxes.map((el) => el.dataset.tid), ids));
  check(`${label} stack: settings template ids`,
    same(w.document.querySelectorAll('.wizard-option-settings').map((el) => el.dataset.tid), ids));

  // Typing lands under the template and field it was typed into.
  for (const [i, el] of fields.entries()) {
    el.value = `typed${i}`;
    await el.fire('input');
    check(`${label} stack: typing reaches its field (${i})`, state.data.stack.selected[ids[i]].fields[`f${v[i]}`] === `typed${i}`);
  }
  return html;
}

async function stackProgress(v, label) {
  const w = at(v, STEP.stack, 'stand-up-stack');
  const { state } = w.wizard;
  w.wizard.render();
  await settle();
  state.data.stack.attempted = true;
  state.data.stack.progress = v.flatMap((s) => [
    { template_id: s, template_name: s, status: 'ok', message: s, url: s },
    { template_id: s, template_name: s, status: s, message: s, url: '' },
  ]);
  w.wizard.render();
  const html = w.dom.body.innerHTML;
  const found = tags(html);
  check(`${label} progress: link targets`, same(found.filter((t) => t.name === 'a').map((t) => t.attrs.href), v));
  check(`${label} progress: row classes`, same(
    found.filter((t) => t.name === 'li').map((t) => t.attrs.class),
    v.flatMap((s) => ['wizard-status-row ok', `wizard-status-row ${s}`]),
  ));
  return html;
}

async function connect(v, label) {
  const out = [];
  for (const s of v) {
    const w = at(v, STEP.n8n);
    w.wizard.state.data.n8n = { name: s, url: s };
    w.wizard.render();
    out.push(w.dom.body.innerHTML);
    check(`${label} n8n: name input`, w.document.getElementById('wizard-n8n-name')?.value === s);
    check(`${label} n8n: url input`, w.document.getElementById('wizard-n8n-url')?.value === s);
  }
  return out.join('\n');
}

async function assistant(v, label) {
  const out = [];
  for (const s of v) {
    const w = at(v, STEP.ai);
    w.wizard.state.data.ai = { provider: 'ollama', api_key: s, model: s };
    w.wizard.render();
    await settle();
    const models = w.document.getElementById('wizard-ai-model').innerHTML;
    out.push(w.dom.body.innerHTML, models);
    check(`${label} ai: Ollama URL input`, w.document.getElementById('wizard-ai-key')?.value === s);
    check(`${label} ai: custom model input`, w.document.getElementById('wizard-ai-model-custom')?.tag.attrs.value === s);
    check(`${label} ai: model options`, same(tags(models).map((t) => t.attrs.value), [...v, '__custom__']));
  }
  return out.join('\n');
}

async function mirror(v, label) {
  const w = at(v, STEP.mirror);
  w.wizard.render();
  await settle();
  const html = w.document.getElementById('wizard-mirror-list').innerHTML;
  const found = tags(html);
  check(`${label} mirror: type select labels`, same(
    found.filter((t) => t.name === 'select').map((t) => t.attrs['aria-label']),
    v.map((s) => `n8n credential type for $${s}`),
  ));
  check(`${label} mirror: skip labels`, same(
    found.filter((t) => t.name === 'input').map((t) => t.attrs['aria-label']),
    v.map((s) => `Skip $${s}`),
  ));
  check(`${label} mirror: type options`, same(
    found.filter((t) => t.name === 'option').map((t) => t.attrs.value),
    v.flatMap(() => ['', ...v]),
  ));
  return html;
}

for (const [name, scenario] of Object.entries({ secrets, stackPicker, stackProgress, connect, assistant, mirror })) {
  const plain = await scenario(PLAIN, 'plain');
  const hostile = await scenario(HOSTILE, 'hostile');
  check(`${name}: plain render has content`, tags(plain).length > 0);
  check(`${name}: hostile values add no element or attribute`, shape(plain) === shape(hostile));
}

report();
