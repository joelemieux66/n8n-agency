// Exercise the actual renderers and fetch bridge without mounting the full SPA.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

async function internals(path, names, prelude = '') {
  const source = readFileSync(new URL('../../frontend/js/' + path, import.meta.url), 'utf8');
  const module = prelude + source.replace(/^import .*?;$/gm, '') + '\nexport { ' + names.join(',') + ' };';
  return import('data:text/javascript;base64,' + Buffer.from(module).toString('base64'));
}

let request;
globalThis.window = {
  location: new URL('https://dashboard.example'),
  fetch: async (url, init) => {
    request = { url, init };
    return new Response('ok');
  },
};
const { hostFetch, makeCommunityView, moduleViewUrl } =
  await internals('community-modules.js', ['hostFetch', 'makeCommunityView', 'moduleViewUrl']);
assert.equal(moduleViewUrl('/modules/sample/static/', 'pages/index.html'), '/modules/sample/static/pages/index.html');
for (const view of ['../../../api/n8n/instances', '/api/n8n/instances', 'a/../../b', 'index.html?x=1', 'index.html#x',
                    '..', 'a//b', 'a\\b', '%2e%2e/x', 'https://other.example/x', '']) {
  assert.throws(() => moduleViewUrl('/modules/sample/static/', view), view);
}
await hostFetch('sample', { path: '/api/sample/items?page=1', opts: { headers: { Accept: 'application/json' } } });
assert.equal(request.url, '/api/sample/items?page=1');
assert.equal(request.init.redirect, 'error');
for (const path of ['/api/other', '/api/sample2', '/api/sample/../other', '/api/sample/%2fother',
                    '/api/sample/%252fother', '//other.example/api/sample', '/api/sample/a%5cb']) {
  await assert.rejects(hostFetch('sample', { path }));
}
await assert.rejects(hostFetch('sample', { path: '/api/sample', opts: { headers: { Authorization: 'test' } } }));

let sandbox;
globalThis.document = {
  createElement: () => ({
    style: {},
    setAttribute: (name, value) => { if (name === 'sandbox') sandbox = value.split(' '); },
    set textContent(v) { this.innerHTML = String(v).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;'); },
  }),
};
window.addEventListener = () => {};
globalThis.fetch = async () => new Response('');
await makeCommunityView({ moduleId: 'sample', staticBase: '/modules/sample/static/', viewPath: 'index.html' })
  .render({ appendChild: () => {} });
assert(sandbox.includes('allow-scripts'));
assert(!sandbox.includes('allow-same-origin'));
assert(!sandbox.includes('allow-popups-to-escape-sandbox'));

const { esc, attr, jsStr } = await internals('lib/html.js', []);
Object.assign(globalThis, { esc, attr, jsStr });
globalThis.LOOKBACK_OPTIONS = [];
const { renderErrorItem, renderGroupItem } = await internals('views/errors.js', ['renderErrorItem', 'renderGroupItem']);
window.__n8nUrl = 'https://n8n.example/subpath/';
const record = { workflow_id: 'workflow "quoted"', instance_id: 'my "instance"', execution_id: 'run/1', count: 1 };
for (const markup of [renderErrorItem(record), renderGroupItem({ ...record, last_execution_id: record.execution_id })]) {
  assert(markup.includes('title="my &quot;instance&quot;"'));
  assert(markup.includes('href="https://n8n.example/subpath/workflow/workflow%20%22quoted%22/executions/run%2F1"'));
}
window.__n8nUrl = 'data:text/plain,untrusted';
assert(!renderErrorItem(record).includes('href="data:'));

const { renderConfigCard } = await internals('views/assistant.js', ['renderConfigCard']);
const context = { recent_errors: true, workflow_list: false };
const scopedControls = renderConfigCard(context, false);
assert(scopedControls.includes('id="ctx-errors"'));
assert(!scopedControls.includes('id="provider-select"'));
assert(!scopedControls.includes('id="test-connection-btn"'));
assert(renderConfigCard(context, true).includes('id="provider-select"'));
