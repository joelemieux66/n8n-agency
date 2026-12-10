// Behaviour checks for frontend/js/wizard.js, run against the stub DOM in
// wizard_harness.mjs. Each section opens a fresh wizard with its own API stubs.
//
// Exits non-zero (failing the pytest wrapper) on any violation.

import { loadWizard, tags, settle, checker } from './wizard_harness.mjs';

const { check, report } = checker();

const TEMPLATES = [
  { id: 'n8n', name: 'n8n', description: 'Automation', auto_secrets: [], fields: [
    { id: 'instance_name', label: 'Instance name', type: 'text', default: 'n8n-1' },
    { id: 'password', label: 'Admin password', type: 'password', default: '' },
  ] },
  { id: 'postgres', name: 'Postgres', description: 'Database', auto_secrets: [], fields: [
    { id: 'password', label: 'Password', type: 'password', default: '' },
  ] },
];

// GET stub: `status` is the body of /api/containers/status, or an Error to throw.
const getter = (status) => async (path) => {
  if (path === '/api/containers/status') {
    if (status instanceof Error) throw status;
    return status;
  }
  if (path === '/api/containers/templates') return { templates: TEMPLATES };
  return {};
};

const accentTags = (w) => tags(w.dom.body.innerHTML).filter((t) => (t.attrs.class || '').includes('wizard-tag-accent'));
const checkedPath = (w) => w.document.querySelectorAll('input[name="wizard-path"]').filter((el) => el.checked).map((el) => el.value);

// ── Welcome: the Recommended label follows GET /api/containers/status ────────

{
  const w = loadWizard({ get: getter({ reachable: true, containers: 3 }), post: async () => ({}) });
  w.wizard.open();
  check('welcome: no label before Docker status answers', accentTags(w).length === 0);
  check('welcome: nothing preselected before Docker status answers', checkedPath(w).length === 0);
  await settle();
  check('welcome: Docker status was asked', w.calls.get.includes('/api/containers/status'));
  check('welcome: label shown when Docker is reachable', accentTags(w).length === 1);
  check('welcome: label sits on the stack option',
    /Stand up my stack on this host<span class="wizard-tag wizard-tag-accent">Recommended<\/span>/.test(w.dom.body.innerHTML));
  check('welcome: nothing preselected when Docker is reachable', checkedPath(w).length === 0);
}

for (const [name, status] of [
  ['unreachable', { reachable: false }],
  ['an error answer', Object.assign(new Error('HTTP 404'), { status: 404 })],
  ['an answer without the flag', {}],
]) {
  const w = loadWizard({ get: getter(status), post: async () => ({}) });
  w.wizard.open();
  await settle();
  check(`welcome: no Recommended label on ${name}`, !w.dom.body.innerHTML.includes('Recommended'));
  check(`welcome: connect-existing preselected on ${name}`, checkedPath(w).join() === 'have-n8n');
  check(`welcome: stack option says Docker is out of reach on ${name}`,
    w.dom.body.innerHTML.includes('cannot reach Docker'));
}

{
  // A choice made before the status answers is kept.
  const w = loadWizard({ get: getter({ reachable: false }), post: async () => ({}) });
  w.wizard.open();
  const cloud = w.document.querySelectorAll('input[name="wizard-path"]').find((el) => el.value === 'cloud');
  await cloud.fire('change');
  await settle();
  check('welcome: an earlier choice survives the status answer', checkedPath(w).join() === 'cloud');
}

// ── Stack path: a failed deploy names its cause and does not finish setup ────

const STEP = { stack: 1, secrets: 2, done: 6 };
const next = (w) => w.dom.fixed['wizard-next'].fire('click');
const completed = (w) => w.calls.post.some(([p]) => p === '/api/admin/setup-complete');
const title = (w) => w.dom.fixed['wizard-title'].innerHTML;
const dockerError = () => Object.assign(
  new Error('Docker daemon unreachable. Make sure /var/run/docker.sock is mounted.'), { status: 503 });
const BLAMES_DOCKER = 'cannot reach the Docker daemon';
const BLAMES_PORTS = 'host port is often already in use';

// Opens the wizard, picks the stack path, selects `select` and presses Deploy stack.
// `deploy` answers POST /api/containers/deploy; `outcomes` is the last progress event per template.
async function deployed({ status, deploy, outcomes = {}, select = ['n8n', 'postgres'] }) {
  const w = loadWizard({
    get: getter(status),
    post: async (path, body) => (path === '/api/containers/deploy' ? deploy(body) : {}),
  });
  w.EventSource.respond = (es) => es.send(outcomes[es.url.split('/')[4]]);
  w.wizard.open();
  await settle();
  await w.document.querySelectorAll('input[name="wizard-path"]').find((el) => el.value === 'stand-up-stack').fire('change');
  await next(w);
  await settle();
  for (const t of TEMPLATES) {
    const box = w.document.querySelectorAll('.wizard-stack-check').find((el) => el.dataset.tid === t.id);
    box.checked = select.includes(t.id);
    await box.fire('change');
  }
  await next(w);
  return w;
}
const started = (body) => ({ ok: true, deploy_id: body.template_id });
const UP = { event: 'done', url: 'http://localhost:5678' };
const PORT_TAKEN = { event: 'error', message: 'Bind for 0.0.0.0:5678 failed: port is already allocated' };

{
  // No Docker socket: every deploy call answers 503.
  const w = await deployed({ status: { reachable: false }, deploy: () => { throw dockerError(); } });
  const html = w.dom.body.innerHTML;
  check('no docker: both deploys were tried', w.calls.post.filter(([p]) => p === '/api/containers/deploy').length === 2);
  check('no docker: the result names Docker', html.includes(BLAMES_DOCKER));
  check('no docker: the result does not blame ports', !html.includes(BLAMES_PORTS));
  check('no docker: the result says setup is not finished', html.includes('Setup is not finished'));
  check('no docker: the heading does not claim a deploy', title(w) === 'Stack not deployed');
  check('no docker: retry is offered', !!w.document.getElementById('wizard-stack-retry'));

  await next(w);
  check('no docker: Next stays on the stack step', w.wizard.state.step === STEP.stack);
  check('no docker: Next says why', w.calls.toastError.some((m) => m.includes('n8n is not running')));
  check('no docker: setup is not marked complete', !completed(w));

  // Even if the Done step were reached, it must not complete setup.
  w.wizard.state.step = STEP.done;
  await w.wizard.advance();
  check('no docker: Done does not mark setup complete', !completed(w));
  check('no docker: Done goes back to the stack step', w.wizard.state.step === STEP.stack);
  check('no docker: the wizard stays open', !w.dom.fixed['wizard-modal'].classList.contains('hidden'));

  // "Use existing n8n" is the way on.
  await w.dom.fixed['wizard-skip'].fire('click');
  check('no docker: Use existing n8n switches to the connect path',
    w.wizard.state.step === STEP.secrets && w.wizard.state.data.path === 'have-n8n');
}

{
  // Docker answered on open and went away before the deploy: the 503 alone names it.
  const w = await deployed({ status: { reachable: true }, deploy: () => { throw dockerError(); } });
  check('503 only: the result names Docker', w.dom.body.innerHTML.includes(BLAMES_DOCKER));
}

{
  // The deploy call fails some other way and the status check says Docker is out of reach.
  const w = await deployed({
    status: { reachable: false },
    deploy: () => { throw Object.assign(new Error('HTTP 502'), { status: 502 }); },
  });
  check('status only: the result names Docker', w.dom.body.innerHTML.includes(BLAMES_DOCKER));
}

{
  // Docker is fine, the port is taken: the port hint stays.
  const w = await deployed({ status: { reachable: true }, deploy: started, outcomes: { n8n: PORT_TAKEN, postgres: UP } });
  const html = w.dom.body.innerHTML;
  check('port taken: the result blames ports', html.includes(BLAMES_PORTS));
  check('port taken: the result does not name Docker', !html.includes(BLAMES_DOCKER));
  check('port taken: the heading counts what deployed', title(w) === 'Stack partly deployed (1/2)');
  await next(w);
  check('port taken: Next stays while n8n is down', w.wizard.state.step === STEP.stack && !completed(w));

  // Retry brings n8n up; setup can finish.
  w.EventSource.respond = (es) => es.send(UP);
  await w.document.getElementById('wizard-stack-retry').fire('click');
  await settle();
  check('retry: no failure left', !w.document.getElementById('wizard-stack-retry'));
  await next(w);
  check('retry: Next reaches Done', w.wizard.state.step === STEP.done);
  await next(w);
  check('retry: Done marks setup complete', completed(w));
  check('retry: the connect guide opens for the new n8n',
    w.calls.followUps.some(([kind, url]) => kind === 'guide' && url === UP.url));
}

{
  // A stack without n8n deploys cleanly but is not a finished setup.
  const w = await deployed({ status: { reachable: true }, deploy: started, outcomes: { postgres: UP }, select: ['postgres'] });
  check('no n8n: the result says n8n is missing', w.dom.body.innerHTML.includes('n8n is not part of this stack'));
  await next(w);
  check('no n8n: Next stays on the stack step', w.wizard.state.step === STEP.stack && !completed(w));
}

{
  // The other paths still finish without an instance, as before.
  const w = loadWizard({ get: getter({ reachable: false }), post: async () => ({}) });
  w.wizard.open();
  await settle();
  w.wizard.state.step = STEP.done;
  await w.wizard.advance();
  check('connect path: Done still marks setup complete', completed(w));
  check('connect path: Done closes the wizard', w.dom.fixed['wizard-modal'].classList.contains('hidden'));
}

// ── Closing: Esc, the close button and the backdrop ask before losing work ──

const isOpen = (w) => !w.dom.fixed['wizard-modal'].classList.contains('hidden');
const esc = (w) => w.document.fire('keydown', { key: 'Escape' });
const CLOSERS = {
  Esc: esc,
  'the close button': (w) => w.dom.fixed['wizard-close-btn'].fire('click'),
  'the backdrop': (w) => w.dom.fixed['wizard-modal'].fire('click'),
};

// A reopened wizard (an instance exists, so it can be dismissed) on `step` of the connect path.
async function reopened({ step = 0, confirm, ...rest } = {}) {
  const w = loadWizard({ get: getter({ reachable: true }), post: async () => ({}), hasInstances: true, confirm, ...rest });
  w.wizard.open();
  await settle();
  if (step) {
    w.wizard.state.data.path = 'have-n8n';
    w.wizard.state.step = step;
    w.wizard.render();
    await settle();
  }
  return w;
}
const typeSecret = async (w, value = 'sk-live-typed') => {
  const input = w.document.querySelectorAll('.wizard-secret-value')[0];
  input.value = value;
  await input.fire('input');
};

for (const [name, closeWith] of Object.entries(CLOSERS)) {
  const clean = await reopened();
  await closeWith(clean);
  check(`close: ${name} closes an untouched wizard without asking`, !isOpen(clean) && clean.calls.confirm.length === 0);

  const kept = await reopened({ step: 2, confirm: async () => false });
  await typeSecret(kept);
  await closeWith(kept);
  check(`close: ${name} asks when a secret is typed`, kept.calls.confirm.length === 1);
  check(`close: ${name} keeps the wizard open on "Keep going"`, isOpen(kept));
  check(`close: ${name} keeps the typed value on "Keep going"`,
    kept.wizard.state.data.secrets[0].value === 'sk-live-typed' && kept.dom.body.innerHTML.includes('wizard-secret-row'));

  const gone = await reopened({ step: 2, confirm: async () => true });
  await typeSecret(gone);
  await closeWith(gone);
  check(`close: ${name} closes after "Close setup"`, gone.calls.confirm.length === 1 && !isOpen(gone));
}

{
  // First run: no instance yet, so the wizard cannot be dismissed at all.
  const w = loadWizard({ get: getter({ reachable: true }), post: async () => ({}) });
  w.wizard.open();
  await settle();
  for (const closeWith of Object.values(CLOSERS)) await closeWith(w);
  check('close: first run cannot be dismissed', isOpen(w) && w.calls.confirm.length === 0);
}

{
  // One confirm at a time: Esc while it is up belongs to the confirm.
  let answer;
  const w = await reopened({ step: 2, confirm: () => new Promise((resolve) => { answer = resolve; }) });
  await typeSecret(w);
  const first = esc(w);
  await settle();
  await esc(w);
  await CLOSERS['the close button'](w);
  check('close: a second Esc or click does not stack confirms', w.calls.confirm.length === 1 && isOpen(w));
  answer(false);
  await first;
  await esc(w);
  check('close: after "Keep going" the next Esc asks again', w.calls.confirm.length === 2);
}

{
  // Connect n8n: a typed name, URL or key counts.
  const w = await reopened({ step: 3, confirm: async () => false });
  await esc(w);
  check('close: an empty Connect n8n step closes without asking', w.calls.confirm.length === 0 && !isOpen(w));
  const typed = await reopened({ step: 3, confirm: async () => false });
  typed.calls.secretFields.at(-1).setValue('n8n_api_typed');
  await esc(typed);
  check('close: a typed n8n API key asks', typed.calls.confirm.length === 1 && isOpen(typed));
}

{
  // AI assistant: a typed provider key counts.
  const w = await reopened({ step: 4, confirm: async () => false });
  await w.document.querySelectorAll('input[name="wizard-ai"]').find((el) => el.value === 'openai').fire('change');
  await settle();
  w.calls.secretFields.at(-1).setValue('sk-proj-typed');
  await esc(w);
  check('close: a typed AI key asks', w.calls.confirm.length === 1 && isOpen(w));
}

{
  // A running deploy asks, and says so.
  const w = loadWizard({
    get: getter({ reachable: true }), hasInstances: true, confirm: async () => false,
    post: async (path, body) => (path === '/api/containers/deploy' ? started(body) : {}),
  });
  w.wizard.open();
  await settle();
  await w.document.querySelectorAll('input[name="wizard-path"]').find((el) => el.value === 'stand-up-stack').fire('change');
  await next(w);
  await settle();
  await esc(w);
  check('close: an untouched stack picker closes without asking', w.calls.confirm.length === 0 && !isOpen(w));

  w.wizard.open();
  await settle();
  await w.document.querySelectorAll('input[name="wizard-path"]').find((el) => el.value === 'stand-up-stack').fire('change');
  await next(w);
  await settle();
  const field = w.document.querySelectorAll('.wizard-stack-field')[0];
  field.value = 'my-own-password';
  await field.fire('input');
  await esc(w);
  check('close: an edited stack setting asks', w.calls.confirm.length === 1 && isOpen(w));

  next(w); // Deploy stack; the progress stream never answers, so it keeps running.
  await settle();
  check('close: the deploy is running', w.wizard.state.data.stack.deploying === true);
  await esc(w);
  check('close: a running deploy asks', w.calls.confirm.length === 2 && isOpen(w));
  check('close: the question names the deploy', /deploy is running/.test(w.calls.confirm.at(-1).body));
  check('close: the progress view is still there', w.dom.body.innerHTML.includes('wizard-status-list'));
}

// ── Stack picker: the copy about generated passwords is true ────────────────

{
  const w = loadWizard({ get: getter({ reachable: true }), post: async () => ({}) });
  w.wizard.open();
  await settle();
  await w.document.querySelectorAll('input[name="wizard-path"]').find((el) => el.value === 'stand-up-stack').fire('change');
  await next(w);
  await settle();
  const html = w.dom.body.innerHTML;
  const minted = w.wizard.state.data.stack.selected.n8n.fields.password;
  const shown = w.document.querySelectorAll('.wizard-stack-field')
    .filter((el) => el.dataset.tid === 'n8n' && el.dataset.fid === 'password').map((el) => el.value);
  check('passwords: the picker points at Settings', html.includes("open the service's Settings before you deploy"));
  check('passwords: the picker does not promise them after deploy', !html.includes('shown after deploy'));
  check('passwords: the generated one is in the Settings of its service', minted.length === 16 && shown.join() === minted);
}

// ── After the wizard closes, no key or generated password is left behind ────

const SECRET = 'sk-live-left-behind';
const holdsNoSecret = (w, name) => {
  const { data } = w.wizard.state;
  check(`${name}: the hidden body is empty`, w.dom.body.innerHTML === '');
  check(`${name}: no secret value in state`, data.secrets.every((r) => !r.value));
  check(`${name}: no n8n or AI key in state`, data.n8n === null && data.ai === null);
  check(`${name}: no generated password in state`, Object.keys(data.stack.selected).length === 0);
  check(`${name}: the secret fields are dropped`,
    w.wizard.keyFields().n8nKeyField === null && w.wizard.keyFields().aiKeyField === null);
  check(`${name}: every secret field was cleared and removed`,
    w.calls.secretFields.every((f) => f.destroyed && f.getValue() === ''));
  check(`${name}: nothing typed is left in the wizard`, !JSON.stringify(data).includes(SECRET));
};

{
  // Completed: secrets saved, n8n connected, AI key typed, then Go to dashboard.
  const w = await reopened({ step: 2 });
  await typeSecret(w, SECRET);
  await next(w);
  w.document.getElementById('wizard-n8n-name').value = 'Production';
  w.document.getElementById('wizard-n8n-url').value = 'https://n8n.example.com';
  w.calls.secretFields.at(-1).setValue(SECRET);
  await next(w);
  await w.document.querySelectorAll('input[name="wizard-ai"]').find((el) => el.value === 'openai').fire('change');
  await settle();
  w.calls.secretFields.at(-1).setValue(SECRET);
  check('wipe: the wizard held the keys while open', w.calls.secretFields.length >= 2
    && w.wizard.state.data.secrets[0].value === SECRET);
  await next(w); // AI assistant
  await next(w); // Sync to n8n
  check('wipe: the walk reached Done', w.wizard.state.step === STEP.done);
  await next(w);
  check('wipe: completing closes the wizard', !isOpen(w) && completed(w));
  holdsNoSecret(w, 'wipe after completing');
}

{
  // Dismissed from the Secrets step with a typed value.
  const w = await reopened({ step: 2, confirm: async () => true });
  await typeSecret(w, SECRET);
  await esc(w);
  check('wipe: dismissing closes the wizard', !isOpen(w));
  holdsNoSecret(w, 'wipe after dismissing');
}

{
  // Dismissed from the stack picker, which holds generated passwords.
  let templates;
  const w = loadWizard({
    hasInstances: true,
    post: async () => ({}),
    get: async (path) => {
      if (path === '/api/containers/templates') return new Promise((resolve) => { templates = resolve; });
      return { reachable: true };
    },
  });
  const toPicker = async () => {
    w.wizard.open();
    await settle();
    await w.document.querySelectorAll('input[name="wizard-path"]').find((el) => el.value === 'stand-up-stack').fire('change');
    await next(w);
    await settle();
  };
  await toPicker();
  templates({ templates: TEMPLATES });
  await settle();
  const minted = w.wizard.state.data.stack.selected.n8n?.fields.password || '';
  check('wipe: the picker minted a password', minted.length === 16);
  await esc(w);
  check('wipe: the picker closed', !isOpen(w));
  holdsNoSecret(w, 'wipe after the stack picker');
  check('wipe: the minted password is gone', !JSON.stringify(w.wizard.state.data).includes(minted));

  // A catalog answer that arrives after the close mints nothing.
  await toPicker();
  await esc(w);
  templates({ templates: TEMPLATES });
  await settle();
  holdsNoSecret(w, 'wipe with a late catalog answer');
}

// ── Open install (edge mode, gate off): the wizard says what is locked first ──

const pick = (w, value) => w.document.querySelectorAll('input[name="wizard-path"]').find((el) => el.value === value).fire('change');
const refused = () => Object.assign(new Error('Installation administrator required'), { status: 403 });

{
  // Admin token configured, not unlocked.
  const w = loadWizard({
    get: async (path) => { if (path.startsWith('/api/containers')) throw refused(); return {}; },
    post: async (path) => { if (path.startsWith('/api/admin') || path.startsWith('/api/assistant')) throw refused(); return {}; },
    admin: { open: true, tokenConfigured: true, unlocked: false },
  });
  w.wizard.open();
  await settle();
  const html = () => w.dom.body.innerHTML;
  check('open install: the welcome step explains the lock', html().includes('id="wizard-admin-note"'));
  check('open install: the first way forward is the admin token', html().includes('Unlock installation administration with the admin token (AGD_ADMIN_TOKEN).'));
  check('open install: the second way forward is local mode', html().includes('AGD_AUTH_MODE=local'));
  check('open install: the unlock is offered on the welcome step', !!w.document.getElementById('wizard-admin-unlock'));
  check('open install: the operator path is named', html().includes('you can still connect an n8n you already run'));
  check('open install: the admin-only Docker route is not asked', !w.calls.get.includes('/api/containers/status'));
  check('open install: connect-existing is preselected', checkedPath(w).join() === 'have-n8n');
  check('open install: the stack option says why it is unavailable', html().includes('Needs installation administration'));
  check('open install: Docker is not blamed', !html().includes('cannot reach Docker'));

  await w.document.getElementById('wizard-admin-unlock').fire('click');
  check('open install: the button opens the unlock dialog', w.calls.unlockDialogs === 1);

  await pick(w, 'stand-up-stack');
  await next(w);
  check('open install: the stack path does not start while locked', w.wizard.state.step === 0);
  check('open install: the stack path says what it needs',
    w.calls.toastError.some((m) => m.includes('needs installation administration')));
  check('open install: no deploy was tried', !w.calls.post.some(([p]) => p === '/api/containers/deploy'));

  // The connect path works for an operator: the key stays with the instance.
  await pick(w, 'have-n8n');
  await next(w);
  check('open install: the secrets step says it is locked',
    w.wizard.state.step === STEP.secrets && html().includes('Storing secrets needs an installation administrator.')
    && !!w.document.getElementById('wizard-admin-unlock'));
  w.wizard.state.data.secrets[0].value = 'typed-secret-value';
  await next(w);
  check('open install: a typed secret is not posted while locked', !w.calls.post.some(([p]) => p === '/api/admin/secrets'));
  check('open install: the secrets step does not claim a save',
    !w.calls.toastSuccess.some((m) => m.startsWith('Saved')) && w.calls.toastError.some((m) => m.includes('Secrets were not saved')));
  check('open install: the n8n step says where the key goes', html().includes('id="wizard-n8n-admin-note"'));
  w.document.getElementById('wizard-n8n-name').value = 'Production';
  w.document.getElementById('wizard-n8n-url').value = 'https://n8n.example.com';
  w.wizard.keyFields().n8nKeyField.setValue('n8n-api-key-value');
  await next(w);
  check('open install: the key is not promoted to a secret', !w.calls.post.some(([p]) => p === '/api/admin/secrets/promote'));
  const created = w.calls.post.find(([p]) => p === '/api/n8n/instances');
  check('open install: the instance is created with the typed key', !!created && created[1].api_key === 'n8n-api-key-value');
  check('open install: no failure toast on the connect path', !w.calls.toastError.some((m) => m.includes('Could not')));
  check('open install: the AI step says it is locked',
    html().includes('Saving the AI assistant settings needs an installation administrator.'));
}

{
  // No admin token on the server: nothing to unlock, both settings are named.
  const w = loadWizard({ get: async () => ({}), post: async () => ({}), admin: { open: true, tokenConfigured: false, unlocked: false } });
  w.wizard.open();
  await settle();
  const html = w.dom.body.innerHTML;
  check('no admin token: the welcome step says so', html.includes('this install has no admin token yet'));
  check('no admin token: both settings are named', html.includes('Set AGD_ADMIN_TOKEN on the server') && html.includes('AGD_AUTH_MODE=local'));
  check('no admin token: no unlock button', !w.document.getElementById('wizard-admin-unlock'));
}

{
  // Unlocking while the wizard is open: the note goes and Docker is asked.
  const admin = { open: true, tokenConfigured: true, unlocked: false };
  const w = loadWizard({ get: getter({ reachable: true }), post: async () => ({}), admin });
  w.wizard.open();
  await settle();
  check('unlock: Docker was not asked while locked', !w.calls.get.includes('/api/containers/status'));
  admin.unlocked = true;
  w.wizard.refresh();
  await settle();
  check('unlock: the note is gone', !w.dom.body.innerHTML.includes('wizard-admin-note'));
  check('unlock: Docker is asked', w.calls.get.includes('/api/containers/status'));
  check('unlock: the stack path is recommended again', accentTags(w).length === 1);
}

{
  // A gated or signed-in install never shows the note.
  const w = loadWizard({ get: getter({ reachable: true }), post: async () => ({}) });
  w.wizard.open();
  await settle();
  check('gated install: no admin note', !w.dom.body.innerHTML.includes('wizard-admin-note'));
}

report();
