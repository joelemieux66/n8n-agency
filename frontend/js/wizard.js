/**
 * First-run setup wizard. 6 steps, modal overlay, renders into #wizard-body.
 *
 * Shown when no n8n instances are configured. After finishing, writes:
 *   - Reusable secrets          (POST /api/admin/secrets)       [optional, each]
 *   - n8n instance              (POST /api/n8n/instances)       [required]
 *   - AI provider config        (POST /api/assistant/config)    [optional]
 *
 * Credentials (n8n API key, LLM key) are promoted to the secrets store on
 * save via POST /api/admin/secrets/promote unless the user already picked a
 * $VAR ref from the Use-existing-secret dropdown.
 */

import { get, post, apiFetch, eventStream, adminAccess } from './api.js';
import { esc, attr, safeUrl } from './lib/html.js';
import * as adminUnlock from './components/admin-unlock.js';
import * as modal from './components/modal.js';
import * as toast from './components/toast.js';
import { secretField, invalidateRefsCache } from './components/secretfield.js';
import * as connectN8nGuide from './components/connect-n8n-guide.js';
import * as errorHandlerPrompt from './components/error-handler-prompt.js';

const STEPS = [
  { id: 'welcome',  label: 'Welcome'        },
  { id: 'stack',    label: 'Stand up stack' },
  { id: 'secrets',  label: 'Secrets'        },
  { id: 'n8n',      label: 'Connect n8n'    },
  { id: 'ai',       label: 'AI assistant'   },
  { id: 'mirror',   label: 'Sync to n8n'    },
  { id: 'done',     label: 'Done'           },
];

// Step ids that only apply to the "have-n8n" / "walk-through" / "cloud" paths.
// The "stand-up-stack" path skips these because the stack deploy stands up
// n8n + any other selected services in one shot, with no manual API-key
// shuffling in the middle.
const STACK_PATH_SKIPS = new Set(['secrets', 'n8n', 'ai', 'mirror']);

// And the stack step itself only applies to the stack path.
function _stepAppliesToPath(stepId, path) {
  if (path === 'stand-up-stack') return !STACK_PATH_SKIPS.has(stepId);
  if (stepId === 'stack') return false;
  return true;
}

function _nextApplicableStep(from) {
  for (let i = from + 1; i < STEPS.length; i++) {
    if (_stepAppliesToPath(STEPS[i].id, state.data.path)) return i;
  }
  return STEPS.length - 1;
}

function _prevApplicableStep(from) {
  for (let i = from - 1; i >= 0; i--) {
    if (_stepAppliesToPath(STEPS[i].id, state.data.path)) return i;
  }
  return 0;
}

// Default rows pre-populated in the Secrets step — names only, no values.
const DEFAULT_SECRET_ROWS = [
  { name: 'ANTHROPIC_KEY',  value: '' },
  { name: 'OPEN_AI_KEY',     value: '' },
  { name: 'OPEN_ROUTER_KEY', value: '' },
];

// Holders for SecretField instances so we can read getValue() at save time.
let n8nKeyField = null;
let aiKeyField = null;

// Cache of provider -> model list, keyed by provider id. Populated lazily by
// fetchModels() on first open of each provider in the AI step.
const modelCache = {};
// provider -> the server's default model id, from the same response.
const modelDefaults = {};

const state = {
  step: 0,
  data: {
    path: null,         // 'have-n8n' | 'cloud' | 'walk-through' | 'stand-up-stack'
    ai: null,           // { provider, api_key, model } or null
    n8n: null,          // { name, url, api_key, tested } or null
    secrets: [],        // [ { name, value }, ... ]
    aiTestResult: null,  // { ok, message }
    n8nTestResult: null,
    mirror: null,        // { instanceId, instanceName, items: [...], results: [...] } — populated by the Sync step
    dockerReachable: null, // GET /api/containers/status: true, false, or null until it answers
    // Stand-up-stack step state.
    stack: {
      templates: [],        // catalogue from GET /api/containers/templates
      selected: {},         // template_id -> { selected: bool, fields: {field_id: value} }
      deploying: false,
      progress: [],         // [{template_id, status: 'pending'|'running'|'ok'|'failed', message}]
      attempted: false,     // true once a deploy run has finished (even with failures)
      edited: false,        // true once the user typed in a service's Settings
      done: false,          // true only if every member of the queue succeeded
    },
  },
};

// ── Entry point ─────────────────────────────────────────────────────────────

// Empty wizard state, as on first open.
function freshData() {
  return {
    path: null,
    ai: null,
    n8n: null,
    secrets: DEFAULT_SECRET_ROWS.map(r => ({ ...r })),
    aiTestResult: null,
    n8nTestResult: null,
    mirror: null,
    dockerReachable: null,
    stack: { templates: [], selected: {}, deploying: false, progress: [], attempted: false, edited: false, done: false },
  };
}

// Removes every typed key and generated password: empties the body, clears
// and removes the secret fields, and replaces the state that held the values.
function wipe() {
  for (const field of [n8nKeyField, aiKeyField]) {
    if (!field) continue;
    field.setValue('');
    field.destroy();
  }
  n8nKeyField = null;
  aiKeyField = null;
  document.getElementById('wizard-body').innerHTML = '';
  state.step = 0;
  state.data = freshData();
}

export function open() {
  wipe();
  stackSettingsOpen.clear();
  lastStep = -1;
  wireModal();
  if (!isOpen()) returnFocus = document.activeElement;
  render();
  probeDocker();
  document.getElementById('wizard-close-btn').classList.toggle('hidden', !canDismiss());
  modal.show('wizard-modal');
  wireFooter();
  focusTitle();
}

// ── Open install: steps that need an installation administrator ─────────────

// Edge mode with the gate off and no admin token unlocked: the caller is an
// operator, so the stack, secrets, AI and credential sync steps cannot save.
function adminLocked() {
  const access = adminAccess();
  return access.open && !access.unlocked;
}

const ADMIN_UNLOCK_BUTTON = '<button class="btn btn-sm" id="wizard-admin-unlock" type="button">Unlock installation administration</button>';

// Welcome step: what is locked and the two ways forward, before any step that needs them.
function adminWelcomeNote() {
  if (!adminLocked()) return '';
  const canUnlock = adminAccess().tokenConfigured;
  const { ways } = adminUnlock.waysForward();
  return `
    <div class="wizard-callout" role="note" id="wizard-admin-note">
      <p class="wizard-callout-title">Some steps need an installation administrator</p>
      <p>This install is open: everyone who reaches it is an operator. Deploying a stack, storing secrets, the AI assistant settings and syncing credentials to n8n need an installation administrator${canUnlock ? '' : ', and this install has no admin token yet'}. There are two ways forward:</p>
      <ol>${ways.map(w => `<li>${esc(w)}</li>`).join('')}</ol>
      <p>Without either you can still connect an n8n you already run. Its API key is then stored with the instance, not as a named secret.</p>
      ${canUnlock ? ADMIN_UNLOCK_BUTTON : ''}
    </div>`;
}

// A later step that cannot save while locked: one line and the unlock button.
function adminStepNote(what) {
  if (!adminLocked()) return '';
  const canUnlock = adminAccess().tokenConfigured;
  const next = canUnlock
    ? 'Unlock it, or skip this step.'
    : 'Set AGD_ADMIN_TOKEN or AGD_AUTH_MODE=local on the server and restart, or skip this step.';
  return `
    <div class="wizard-callout" role="note">
      <p class="wizard-callout-title">Installation administration is locked</p>
      <p>${esc(what)} ${next}</p>
      ${canUnlock ? ADMIN_UNLOCK_BUTTON : ''}
    </div>`;
}

/** Renders the open step again, after installation administration was unlocked or locked. */
export function refresh() {
  if (!isOpen()) return;
  probeDocker();
  render();
}

// Whether this dashboard can reach Docker, per GET /api/containers/status.
// The route needs an installation administrator, so a locked open install does not ask.
function dockerStatus() {
  if (adminLocked()) return Promise.resolve(false);
  return get('/api/containers/status').then(res => !!res && res.reachable === true, () => false);
}

// After a deploy run. A run without failures shows Docker answers; a run with
// failures asks again, so the result can name Docker when it is the cause.
async function recheckDocker(data) {
  const failed = data.stack.progress.some(p => p.status === 'failed');
  data.dockerReachable = failed ? await dockerStatus() : true;
}

// Asks once on open. The Welcome step recommends the stack path only on a
// yes; on a no it preselects connecting an instance.
function probeDocker() {
  const data = state.data;
  dockerStatus().then(reachable => {
    // Reopened since the request went out.
    if (state.data !== data) return;
    data.dockerReachable = reachable;
    if (!reachable && !data.path) data.path = 'have-n8n';
    if (STEPS[state.step].id === 'welcome') render();
  });
}

export function close() {
  closeSecretDropdowns();
  modal.hide('wizard-modal');
  wipe();
  const back = returnFocus;
  returnFocus = null;
  if (back && back !== document.body && document.contains(back) && typeof back.focus === 'function') back.focus();
}

// ── Dialog plumbing: dismiss rules, Esc, focus trap, focus restore ─────────

// Element focused before open(); focus goes back to it on close().
let returnFocus = null;
// Step rendered last; render() uses it to tell a step change from a re-render.
let lastStep = -1;
let modalWired = false;
// Stack-picker services whose Settings disclosure is open, kept across re-renders.
const stackSettingsOpen = new Set();

// First run (no instance yet) cannot be dismissed: same rule as the backdrop
// click before this redesign.
function canDismiss() {
  return !!window.__hasInstances;
}

// True while the "Close setup?" confirm is on screen.
let closeConfirmOpen = false;

// True when closing would lose typed input or the view of a running deploy.
function hasUnsavedWork() {
  const { stack } = state.data;
  if (stack.deploying) return true;
  const id = STEPS[state.step].id;
  if (id === 'stack') return !!stack.edited && !stack.attempted;
  if (id === 'secrets') return state.data.secrets.some(r => r.value);
  if (id === 'n8n') {
    const n = state.data.n8n || {};
    return !!(n.name || n.url || (n8nKeyField && n8nKeyField.getValue()));
  }
  if (id === 'ai') return !!readAIKey();
  return false;
}

// Esc, the close button and the backdrop: close, after a confirm when
// something would be lost.
async function requestClose() {
  if (!canDismiss() || closeConfirmOpen) return;
  if (hasUnsavedWork()) {
    closeConfirmOpen = true;
    const ok = await modal.openModal({
      title: 'Close setup?',
      body: state.data.stack.deploying
        ? 'A deploy is running. If you close setup, its progress no longer shows here. Check Containers for the result.'
        : 'What you typed on this step is not saved and will be cleared.',
      confirmLabel: 'Close setup',
      cancelLabel: 'Keep going',
      danger: true,
      triggerEl: document.activeElement,
    });
    closeConfirmOpen = false;
    if (!ok) return;
  }
  close();
}

export function isOpen() {
  const m = document.getElementById('wizard-modal');
  return !!m && !m.classList.contains('hidden');
}

function dialogEl() {
  return document.querySelector('#wizard-modal .wizard-content');
}

function focusTitle() {
  const t = document.getElementById('wizard-title');
  if (t) t.focus({ preventScroll: true });
}

function wireModal() {
  if (modalWired) return;
  modalWired = true;
  const modalEl = document.getElementById('wizard-modal');
  modalEl.addEventListener('click', (e) => {
    if (e.target === modalEl) requestClose();
  });
  document.getElementById('wizard-close-btn').addEventListener('click', () => requestClose());
  document.addEventListener('keydown', onDialogKeydown);
}

// Tab stops in DOM order. Of each radio group only the checked radio (or the
// first one when none is checked) is a tab stop, as in the browser.
function tabStops(root) {
  const sel = 'a[href],button:not([disabled]),input:not([disabled]),select:not([disabled]),textarea:not([disabled]),summary,[tabindex]:not([tabindex="-1"])';
  const seenGroups = new Set();
  return [...root.querySelectorAll(sel)].filter(el => {
    if (!el.getClientRects().length || getComputedStyle(el).visibility === 'hidden') return false;
    if (el.type === 'radio' && el.name) {
      const group = [...root.querySelectorAll(`input[type="radio"][name="${CSS.escape(el.name)}"]`)];
      const stop = group.find(r => r.checked) || group[0];
      if (el !== stop || seenGroups.has(el.name)) return false;
      seenGroups.add(el.name);
    }
    return true;
  });
}

function onDialogKeydown(e) {
  // While the close confirm is up, its own key handling applies.
  if (!isOpen() || closeConfirmOpen) return;
  if (e.key === 'Escape') {
    // An open "Use existing secret" list (secretField renders it on <body>)
    // closes first; the next Esc closes the wizard.
    if (closeSecretDropdowns()) {
      e.preventDefault();
      return;
    }
    if (!e.defaultPrevented && canDismiss()) {
      e.preventDefault();
      requestClose();
    }
    return;
  }
  if (e.key !== 'Tab') return;
  const dialog = dialogEl();
  const stops = tabStops(dialog);
  if (!stops.length) return;
  const first = stops[0];
  const last = stops[stops.length - 1];
  const active = document.activeElement;
  if (!dialog.contains(active)) {
    e.preventDefault();
    (e.shiftKey ? last : first).focus();
  } else if (e.shiftKey && (active === first || active.id === 'wizard-title')) {
    e.preventDefault();
    last.focus();
  } else if (!e.shiftKey && active === last) {
    e.preventDefault();
    first.focus();
  }
}

// secretField closes its list on any outside click; simulate one. Returns
// true when a list was open.
function closeSecretDropdowns() {
  const open = [...document.querySelectorAll('.secret-field-dropdown')].some(d => !d.hidden);
  if (open) document.body.dispatchEvent(new MouseEvent('click', { bubbles: true }));
  return open;
}

// A selector that finds the same control again after the body is re-rendered.
function focusKey(el) {
  if (!el || el === document.body) return null;
  if (el.id) return `#${CSS.escape(el.id)}`;
  if (el.name && (el.type === 'radio' || el.type === 'checkbox')) {
    return `input[name="${CSS.escape(el.name)}"][value="${CSS.escape(el.value)}"]`;
  }
  return null;
}

// ── Footer navigation ───────────────────────────────────────────────────────

function wireFooter() {
  const back = document.getElementById('wizard-back');
  const skip = document.getElementById('wizard-skip');
  const next = document.getElementById('wizard-next');
  back.onclick = () => {
    if (state.step > 0) {
      state.step = _prevApplicableStep(state.step);
      render();
    }
  };
  skip.onclick = () => {
    const id = STEPS[state.step].id;
    if (id === 'ai') state.data.ai = null;
    if (id === 'secrets') state.data.secrets = [];
    if (id === 'n8n') state.data.n8n = null;
    if (id === 'mirror') state.data.mirror = null;
    if (id === 'stack') {
      // Skipping stand-up-stack means: deploy nothing, fall through to the
      // legacy n8n/AI/mirror path. Flip the user's path so subsequent steps
      // include the manual configuration UI.
      state.data.path = 'have-n8n';
    }
    state.step = _nextApplicableStep(state.step);
    render();
  };
  next.onclick = () => advance();
}

async function advance() {
  const id = STEPS[state.step].id;
  if (id === 'welcome') {
    if (!state.data.path) { toast.error('Pick an option to continue'); return; }
    if (state.data.path === 'stand-up-stack' && adminLocked()) {
      toast.error('Deploying a stack needs installation administration. Unlock it first, or pick another option.');
      return;
    }
    state.step = _nextApplicableStep(state.step);
    return render();
  }
  if (id === 'stack') {
    // First press of Next deploys; subsequent press (after the loop finishes,
    // success OR partial failure) advances. Failed members are not auto-retried
    // by Next — the user can click "Retry failed" inline first.
    if (!state.data.stack.attempted) {
      if (state.data.stack.deploying) return;
      await deployStack();
      return;
    }
    if (!stackDeployedN8n()) {
      toast.error('n8n is not running yet. Retry the deploy, or select Use existing n8n.');
      return;
    }
    state.step = _nextApplicableStep(state.step);
    return render();
  }
  if (id === 'secrets') {
    await saveSecrets();
    invalidateRefsCache();
    state.step = _nextApplicableStep(state.step);
    return render();
  }
  if (id === 'n8n') {
    const ok = await saveN8n();
    if (!ok) return;
    state.step = _nextApplicableStep(state.step);
    return render();
  }
  if (id === 'ai') {
    // Read the live key from the SecretField / Ollama input at save time.
    // state.data.ai.api_key is not kept in sync by the SecretField (it exposes
    // getValue() instead of writing back to state), so checking state.data.ai
    // .api_key here would always see "" and skip the save. Bug: post-wizard
    // /api/assistant/config would return api_key_display: "" even after the
    // user picked $ANTHROPIC_KEY from the dropdown.
    if (state.data.ai && readAIKey()) {
      await saveAI();
    }
    state.step = _nextApplicableStep(state.step);
    return render();
  }
  if (id === 'mirror') {
    // The Mirror button on this step does the POST directly — advance just
    // moves on. User can also skip this step entirely via the Skip button.
    state.step = _nextApplicableStep(state.step);
    return render();
  }
  if (id === 'done') {
    // The stack path is set up only once its n8n runs. Without it, back to the stack step.
    if (state.data.path === 'stand-up-stack' && !stackDeployedN8n()) {
      state.step = STEPS.findIndex(s => s.id === 'stack');
      return render();
    }
    try { await post('/api/admin/setup-complete', {}); } catch {}
    // Stack path deployed n8n but could not register it (no API key yet).
    const deployedN8n = (state.data.path === 'stand-up-stack' && state.data.n8n && state.data.n8n.url)
      ? state.data.n8n.url : '';
    const registeredN8n = (state.data.path !== 'stand-up-stack' && state.data.n8n && state.data.n8n.url)
      ? state.data.n8n.url : '';
    close();
    if (window.__refreshInstances) window.__refreshInstances();
    if (window.__nav) window.__nav('dashboard');
    if (deployedN8n) {
      // The connect guide chains the error-handler prompt.
      setTimeout(() => connectN8nGuide.open(deployedN8n, { force: true }), 400);
    } else if (registeredN8n) {
      let host = '';
      try { host = new URL(registeredN8n).hostname; } catch { /* ignore */ }
      setTimeout(() => errorHandlerPrompt.open({ n8nHost: host, force: true }), 400);
    }
  }
}

// ── Rendering ───────────────────────────────────────────────────────────────

function render() {
  const dialog = dialogEl();
  const bodyEl = document.getElementById('wizard-body');
  const active = document.activeElement;
  const focusInDialog = !!dialog && dialog.contains(active);
  const key = focusInDialog ? focusKey(active) : null;
  const stepChanged = state.step !== lastStep;
  const scrollTop = bodyEl ? bodyEl.scrollTop : 0;
  lastStep = state.step;

  renderStepIndicator();
  renderBody();
  renderFooter();

  if (stepChanged) {
    if (bodyEl) bodyEl.scrollTop = 0;
    // Move focus to the new heading so keyboard and screen reader users land
    // on the new step instead of on a control that no longer exists.
    if (focusInDialog) focusTitle();
    return;
  }
  if (bodyEl) bodyEl.scrollTop = scrollTop;
  if (key && dialog) {
    const again = dialog.querySelector(key);
    if (again && again !== document.activeElement) again.focus({ preventScroll: true });
  }
}

// Steps on the user's current path. The step the user is on always shows,
// even when it is not on the path (cannot happen today, but cheap to guard).
function visibleSteps() {
  return STEPS
    .map((s, i) => ({ ...s, index: i }))
    .filter(s => s.index === state.step || _stepAppliesToPath(s.id, state.data.path));
}

const ICON_CHECK = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="5 12 10 17 19 7"/></svg>';
const ICON_CROSS = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" aria-hidden="true"><line x1="6" y1="6" x2="18" y2="18"/><line x1="18" y1="6" x2="6" y2="18"/></svg>';
const ICON_DOT = '<svg width="12" height="12" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="4" fill="currentColor"/></svg>';
const ICON_RING = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><circle cx="12" cy="12" r="7"/></svg>';

function renderStepIndicator() {
  const el = document.getElementById('wizard-steps');
  const steps = visibleSteps();
  const pos = steps.findIndex(s => s.index === state.step);
  el.style.setProperty('--wizard-steps', String(steps.length));
  el.innerHTML = steps.map((s, i) => {
    const status = i < pos ? 'done' : i === pos ? 'active' : '';
    const node = status === 'done' ? ICON_CHECK : String(i + 1);
    const srState = status === 'done' ? ', done' : status === 'active' ? ', current step' : '';
    return `<li class="wizard-step ${status}"${status === 'active' ? ' aria-current="step"' : ''}>`
      + `<span class="wizard-step-node" aria-hidden="true">${node}</span>`
      + `<span class="wizard-step-label">${esc(s.label)}<span class="sr-only">${srState}</span></span>`
      + `</li>`;
  }).join('');
  document.getElementById('wizard-step-count').textContent = `Step ${pos + 1} of ${steps.length}`;
}

function renderFooter() {
  const id = STEPS[state.step].id;
  const back = document.getElementById('wizard-back');
  const skip = document.getElementById('wizard-skip');
  const next = document.getElementById('wizard-next');
  back.style.visibility = state.step === 0 ? 'hidden' : 'visible';
  const skippable = new Set(['ai', 'secrets', 'n8n', 'mirror', 'stack']);
  skip.style.display = skippable.has(id) ? '' : 'none';
  if (id === 'stack') {
    // Skip on this step switches to the connect-existing-n8n path.
    skip.textContent = state.data.stack.deploying ? 'Skip' : 'Use existing n8n';
    next.textContent = state.data.stack.attempted ? 'Next' : 'Deploy stack';
    next.disabled = state.data.stack.deploying;
  } else {
    skip.textContent = 'Skip';
    next.disabled = false;
    next.textContent = id === 'done' ? 'Go to dashboard' : id === 'n8n' ? 'Connect and continue' : 'Next';
  }
}

function renderBody() {
  const el = document.getElementById('wizard-body');
  const id = STEPS[state.step].id;
  const view = {
    welcome: renderWelcome,
    stack: renderStack,
    secrets: renderSecrets,
    n8n: renderN8n,
    ai: renderAI,
    mirror: renderMirror,
    done: renderDone,
  }[id]();
  document.getElementById('wizard-title').innerHTML = esc(view.title)
    + (view.tag ? ` <span class="wizard-tag">${esc(view.tag)}</span>` : '');
  document.getElementById('wizard-subtitle').textContent = view.subtitle || '';
  dialogEl().classList.toggle('wizard-wide', !!view.wide);
  el.innerHTML = view.html || '';
  bindBody(id);
  // Present on a step that is locked on an open install. Unlocking renders the step again.
  const unlock = document.getElementById('wizard-admin-unlock');
  if (unlock) unlock.addEventListener('click', () => { adminUnlock.openDialog(); });
}

// One row of a selectable group: a real radio or checkbox inside a label that
// spans the whole row. `extra` renders below the label, inside the row.
function optionRow({ type, name, value, checked, title, desc, tags = '', inputClass = '', inputAttrs = '', extra = '' }) {
  const id = `wz-${name}-${value}`.replace(/[^A-Za-z0-9_-]/g, '_');
  const cls = type === 'radio' ? 'wizard-radio' : 'wizard-check';
  return `
    <div class="wizard-option${checked ? ' selected' : ''}">
      <label class="wizard-option-main" for="${id}">
        <input type="${type}" class="${cls} ${inputClass}" id="${id}" name="${attr(name)}" value="${attr(value)}"${checked ? ' checked' : ''} aria-describedby="${id}-desc" ${inputAttrs}>
        <span class="wizard-option-copy">
          <span class="wizard-option-title">${title}${tags}</span>
          <span class="wizard-option-desc" id="${id}-desc">${desc}</span>
        </span>
      </label>${extra}
    </div>`;
}

function tag(text, accent = false) {
  return `<span class="wizard-tag${accent ? ' wizard-tag-accent' : ''}">${esc(text)}</span>`;
}

// ── Step: Welcome ───────────────────────────────────────────────────────────

function renderWelcome() {
  const opt = (id, title, desc, tags = '') => optionRow({
    type: 'radio', name: 'wizard-path', value: id, checked: state.data.path === id,
    title: esc(title), desc: esc(desc), tags,
  });
  const docker = state.data.dockerReachable;
  const stackDesc = 'Deploy n8n, Postgres, Redis and other services in one click, into the Docker daemon this dashboard runs on. '
    + (adminLocked() ? 'Needs installation administration, which is locked on this install.'
      : docker === false ? 'This dashboard cannot reach Docker right now.' : 'Best for a fresh self-hosted install.');
  return {
    title: 'Welcome to n8n Agency',
    subtitle: 'Choose how you want to start. You can skip every step after this one.',
    html: `
      <div class="wizard-options" role="radiogroup" aria-labelledby="wizard-title">
        ${opt('stand-up-stack', 'Stand up my stack on this host', stackDesc, docker === true ? tag('Recommended', true) : '')}
        ${opt('have-n8n', 'I already have n8n running', 'Self-hosted on a VPS, in Docker, on bare metal or anywhere else. You need its URL and an API key.')}
        ${opt('walk-through', 'Walk me through self-hosting', 'Short guides for Docker Compose, DigitalOcean, Hostinger and Railway, shown on the Connect n8n step.')}
        ${opt('cloud', 'n8n Cloud account', 'A paid n8n Cloud workspace. Not tested yet. To try it, use your workspace URL and an API key from n8n Cloud.', tag('Beta'))}
      </div>
      ${adminWelcomeNote()}`,
  };
}

// ── Step: Stand Up Stack ────────────────────────────────────────────────────

// Defaults shown pre-checked on the stack picker. These two are the headline
// pair for "fresh self-host install": an automation engine and a place to
// store the credentials it will use.
const STACK_DEFAULT_SELECTED = new Set(['n8n', 'infisical']);

// Per-template auto-mint policy for fields the wizard does not surface.
// Returns a value for a field when the wizard wants to fill it server-side
// rather than ask the user. Empty string leaves it blank.
function _stackAutoFill(templateId, fieldId) {
  if (fieldId === 'password' || fieldId === 'root_password') {
    return _genStackPassword(16);
  }
  return '';
}

function _genStackPassword(length) {
  const lower = 'abcdefghijkmnopqrstuvwxyz';
  const upper = 'ABCDEFGHJKLMNPQRSTUVWXYZ';
  const digits = '23456789';
  const all = lower + upper + digits;
  const buf = new Uint32Array(length);
  crypto.getRandomValues(buf);
  const out = [upper[buf[0] % upper.length], digits[buf[1] % digits.length]];
  for (let i = 2; i < length; i++) out.push(all[buf[i] % all.length]);
  const shuffle = new Uint32Array(length);
  crypto.getRandomValues(shuffle);
  for (let i = length - 1; i > 0; i--) {
    const j = shuffle[i] % (i + 1);
    [out[i], out[j]] = [out[j], out[i]];
  }
  return out.join('');
}

function _ensureStackHydrated() {
  // Lazy fetch on first render of the step.
  const stack = state.data.stack;
  if (stack.templates.length || stack._loading) return;
  stack._loading = true;
  get('/api/containers/templates').then(res => {
    // Closed or reopened since the request went out: mint nothing.
    if (state.data.stack !== stack) return;
    stack.templates = (res.templates || []);
    // Pre-build the selection map for every template so re-renders keep
    // user edits across check/uncheck toggles.
    for (const t of stack.templates) {
      if (stack.selected[t.id]) continue;
      const fields = {};
      for (const f of t.fields) {
        if (f.default !== undefined && f.default !== null && f.default !== '') {
          fields[f.id] = String(f.default);
        } else {
          fields[f.id] = _stackAutoFill(t.id, f.id);
        }
      }
      stack.selected[t.id] = {
        selected: STACK_DEFAULT_SELECTED.has(t.id),
        fields,
      };
    }
    stack._loading = false;
    // Re-render only if the user is still on the stack step.
    if (STEPS[state.step].id === 'stack') render();
  }).catch(err => {
    stack._loading = false;
    stack._error = err.message || 'Failed to load templates';
    if (STEPS[state.step].id === 'stack') render();
  });
}

function renderStack() {
  _ensureStackHydrated();
  const s = state.data.stack;
  const title = 'Stand up your stack';

  if (s._error) {
    return {
      title,
      subtitle: 'The service catalog did not load.',
      html: `<div class="wizard-callout wizard-callout-error" role="alert"><p class="wizard-callout-title">Could not load templates</p><p>${esc(s._error)}</p></div>`,
    };
  }
  if (s._loading || !s.templates.length) {
    return { title, subtitle: 'Pick the services to deploy on this host.', html: '<p class="wizard-empty" role="status">Loading the service catalog…</p>' };
  }

  if (s.deploying || s.attempted) {
    // Progress / result UI. Shown during the loop and after, regardless of
    // whether every member succeeded. A partial failure must not bounce the
    // user back to the picker (would obscure what just happened and re-arm
    // the Deploy stack button, looking like a UI loop).
    const STATUS = {
      ok:      { icon: ICON_CHECK, word: 'Ready' },
      failed:  { icon: ICON_CROSS, word: 'Failed' },
      running: { icon: ICON_DOT,   word: 'Running' },
      pending: { icon: ICON_RING,  word: 'Waiting' },
    };
    const rows = s.progress.map(p => {
      const st = STATUS[p.status] || STATUS.pending;
      const msg = p.message ? `${st.word}: ${p.message}` : st.word;
      const link = p.status === 'ok' && p.url
        ? `<a class="wizard-status-link" href="${attr(safeUrl(p.url))}" target="_blank" rel="noopener">${esc(p.url)}</a>` : '';
      return `
        <li class="wizard-status-row ${attr(p.status)}">
          <span class="wizard-status-icon">${st.icon}</span>
          <span class="wizard-status-name">${esc(p.template_name || p.template_id)}${link ? `<br>${link}` : ''}</span>
          <span class="wizard-status-msg">${esc(msg)}</span>
        </li>`;
    }).join('');
    const okItems = s.progress.filter(p => p.status === 'ok' && p.url);
    const failedItems = s.progress.filter(p => p.status === 'failed');

    // A 503 from the deploy call, or an unreachable status after the run, means Docker is out of reach.
    const dockerDown = failedItems.some(p => p.httpStatus === 503)
      || (failedItems.length > 0 && state.data.dockerReachable === false);
    const cause = dockerDown
      ? 'This dashboard cannot reach the Docker daemon. Make sure /var/run/docker.sock is mounted into the dashboard container, then retry.'
      : 'The host port is often already in use. Stop whatever holds it, then retry. Or finish these deploys later in Containers.';
    const noN8n = !s.deploying && !stackDeployedN8n();
    const unfinished = 'Setup is not finished until n8n runs. Select Use existing n8n to connect an instance you already have.';
    const banner = s.deploying ? '' : failedItems.length ? `
      <div class="wizard-callout wizard-callout-error" role="alert">
        <p class="wizard-callout-title">${failedItems.length} service${failedItems.length === 1 ? '' : 's'} did not deploy</p>
        <p>${cause}</p>
        ${noN8n ? `<p>${unfinished}</p>` : ''}
        <button class="btn btn-sm" id="wizard-stack-retry" type="button">Retry failed</button>
      </div>
    ` : noN8n ? `
      <div class="wizard-callout" role="status">
        <p class="wizard-callout-title">n8n is not part of this stack</p>
        <p>${unfinished}</p>
      </div>
    ` : '';

    const header = s.deploying ? 'Standing up your stack'
      : !failedItems.length ? 'Stack deployed'
      : okItems.length ? `Stack partly deployed (${okItems.length}/${s.progress.length})`
      : 'Stack not deployed';
    const subtitle = s.deploying
      ? 'The first run can take a few minutes while images download.'
      : !failedItems.length
      ? 'Open each service to finish its one-time setup.'
      : okItems.length
      ? `${okItems.length} service${okItems.length === 1 ? '' : 's'} ready. Open each one to finish its first-run setup.`
      : 'No service was deployed.';

    return {
      title: header,
      subtitle,
      html: `<ul class="wizard-status-list" aria-live="polite">${rows}</ul>${banner}`,
    };
  }

  // Picker UI.
  const cardFor = (t) => {
    const sel = s.selected[t.id] || { selected: false, fields: {} };
    const userFields = (t.fields || []).filter(f =>
      // instance_name / port and auto-generated secrets are not asked for;
      // they keep their defaults.
      f.id !== 'instance_name' && f.id !== 'port' && !(t.auto_secrets || []).includes(f.id)
    );
    const tags = (t.bundle ? tag('Bundle') : '') + (t.community ? tag('Community') : '');
    const settings = sel.selected && userFields.length ? `
      <details class="wizard-option-settings" data-tid="${attr(t.id)}"${stackSettingsOpen.has(t.id) ? ' open' : ''}>
        <summary>Settings (${userFields.length})</summary>
        <div class="wizard-fields">
          ${userFields.map(f => {
            const val = sel.fields[f.id] != null ? sel.fields[f.id] : '';
            const type = f.type === 'password' ? 'text' : (f.type === 'number' ? 'number' : 'text');
            const fieldId = `wz-f-${t.id}-${f.id}`.replace(/[^A-Za-z0-9_-]/g, '_');
            return `
              <label for="${fieldId}">${esc(f.label)}</label>
              <input type="${type}" id="${fieldId}" class="wizard-stack-field" data-tid="${attr(t.id)}" data-fid="${attr(f.id)}" value="${attr(val)}" placeholder="${attr(f.placeholder || '')}" autocomplete="off" spellcheck="false">
            `;
          }).join('')}
        </div>
      </details>` : '';
    return optionRow({
      type: 'checkbox', name: 'wizard-stack', value: t.id, checked: sel.selected,
      title: esc(t.name), desc: esc(t.description), tags,
      inputClass: 'wizard-stack-check', inputAttrs: `data-tid="${attr(t.id)}"`, extra: settings,
    });
  };

  const selectedCount = Object.values(s.selected).filter(v => v.selected).length;
  const preselected = s.templates.filter(t => STACK_DEFAULT_SELECTED.has(t.id)).map(t => t.name);
  const preNote = preselected.length
    ? ` ${preselected.join(' and ')} ${preselected.length === 1 ? 'is' : 'are'} selected to start.` : '';

  return {
    title: 'Stand up your stack',
    subtitle: `Pick the services to deploy into this host's Docker daemon.${preNote} You can change everything later in Containers.`,
    html: `
      <fieldset class="wizard-options" id="wizard-stack-grid">
        <legend class="sr-only">Services to deploy</legend>
        ${s.templates.map(cardFor).join('')}
      </fieldset>
      <p class="wizard-stack-meta" role="status">${selectedCount} selected. Passwords are generated for you. To see or change one, open the service's Settings before you deploy. Setup does not show them again.</p>
    `,
  };
}

// True once the n8n container of the stack path came up.
function stackDeployedN8n() {
  return state.data.stack.progress.some(p => p.template_id === 'n8n' && p.status === 'ok');
}

async function deployStack() {
  const data = state.data;
  const s = data.stack;
  if (s.deploying) return;
  const queue = Object.entries(s.selected)
    .filter(([, v]) => v.selected)
    .map(([tid, v]) => ({
      template_id: tid,
      template_name: (s.templates.find(t => t.id === tid) || {}).name || tid,
      fields: v.fields,
    }));
  if (!queue.length) {
    toast.error('Pick at least one service to deploy');
    return;
  }
  s.deploying = true;
  s.attempted = false;
  s.done = false;
  s.progress = queue.map(q => ({
    template_id: q.template_id,
    template_name: q.template_name,
    status: 'pending',
    message: '',
    url: '',
  }));
  render();

  for (let i = 0; i < queue.length; i++) {
    const item = queue[i];
    s.progress[i].status = 'running';
    s.progress[i].message = 'Pulling image…';
    render();
    try {
      const res = await post('/api/containers/deploy', {
        template_id: item.template_id,
        fields: item.fields,
      });
      await _streamStackDeploy(res.deploy_id, s.progress[i]);
    } catch (err) {
      s.progress[i].status = 'failed';
      s.progress[i].message = err.message || 'deploy failed';
      s.progress[i].httpStatus = err.status;
      render();
      // Continue with the remaining items rather than halt. n8n failing because
      // its port is taken should not prevent Infisical from coming up. Failed
      // items can be retried via the inline Retry failed button.
    }
  }

  await recheckDocker(data);
  s.deploying = false;
  s.attempted = true;
  s.done = s.progress.every(p => p.status === 'ok' || p.status === 'skipped');
  // If the deploy queue included n8n, capture its URL into n8n state so the
  // post-stack flow can offer auto-registration once the user completes the
  // owner setup. Tracked as task #16.
  const n8n = s.progress.find(p => p.template_id === 'n8n' && p.status === 'ok');
  if (n8n && n8n.url) {
    data.n8n = { name: 'n8n', url: n8n.url, api_key: '', tested: false };
  }
  render();
}

async function retryFailedStack() {
  const data = state.data;
  const s = data.stack;
  if (s.deploying) return;
  const failedIdx = s.progress
    .map((p, i) => p.status === 'failed' ? i : -1)
    .filter(i => i >= 0);
  if (!failedIdx.length) return;

  s.deploying = true;
  for (const i of failedIdx) {
    s.progress[i].status = 'running';
    s.progress[i].message = 'Pulling image…';
    s.progress[i].url = '';
    s.progress[i].httpStatus = undefined;
  }
  render();

  for (const i of failedIdx) {
    const slot = s.progress[i];
    const sel = s.selected[slot.template_id];
    if (!sel) continue;
    try {
      const res = await post('/api/containers/deploy', {
        template_id: slot.template_id,
        fields: sel.fields,
      });
      await _streamStackDeploy(res.deploy_id, slot);
    } catch (err) {
      slot.status = 'failed';
      slot.message = err.message || 'deploy failed';
      slot.httpStatus = err.status;
      render();
    }
  }

  await recheckDocker(data);
  s.deploying = false;
  s.done = s.progress.every(p => p.status === 'ok' || p.status === 'skipped');
  const n8n = s.progress.find(p => p.template_id === 'n8n' && p.status === 'ok');
  if (n8n && n8n.url) {
    data.n8n = { name: 'n8n', url: n8n.url, api_key: '', tested: false };
  }
  render();
}

function _streamStackDeploy(deployId, slot) {
  return new Promise((resolve, reject) => {
    const src = eventStream(`/api/containers/deploy/${deployId}/progress`);
    let lastMessage = '';
    src.onmessage = (e) => {
      let item;
      try { item = JSON.parse(e.data); } catch { return; }
      if (item === null) { src.close(); return; }
      if (item.event === 'step') {
        lastMessage = item.message;
        slot.message = item.message;
        render();
        return;
      }
      if (item.event === 'bundle_step') {
        slot.message = `Container ${item.current}/${item.total}: ${item.container_name}`;
        render();
        return;
      }
      if (item.event === 'done') {
        slot.status = 'ok';
        slot.message = item.bundle ? `Bundle ready (${(item.containers || []).length} containers)` : 'Container started';
        slot.url = item.primary_url || item.url || '';
        render();
        src.close();
        resolve();
        return;
      }
      if (item.event === 'error') {
        slot.status = 'failed';
        slot.message = item.message || lastMessage || 'deploy failed';
        render();
        src.close();
        reject(new Error(slot.message));
      }
    };
    src.onerror = () => {
      slot.status = 'failed';
      slot.message = slot.message || 'lost progress stream';
      render();
      src.close();
      reject(new Error(slot.message));
    };
  });
}

// ── Step: Secrets (moved to position 3) ─────────────────────────────────────

function renderSecrets() {
  const rows = state.data.secrets.length ? state.data.secrets : [{ name: '', value: '' }];
  return {
    title: 'Store your API keys',
    tag: 'Optional',
    subtitle: 'Keep keys in one encrypted place and use them anywhere as $NAME. Fill in what you have and leave the rest blank.',
    html: `
      ${adminStepNote('Storing secrets needs an installation administrator.')}
      <div id="wizard-secrets-rows">
        ${rows.map((r, i) => `
          <div class="wizard-secret-row" data-i="${i}">
            <input type="text" class="wizard-secret-name" id="wz-secret-name-${i}" aria-label="Secret name" placeholder="NAME, e.g. ANTHROPIC_KEY" value="${attr(r.name)}" autocomplete="off" spellcheck="false">
            <input type="password" class="wizard-secret-value" id="wz-secret-value-${i}" aria-label="Value for ${attr(r.name || 'this secret')}" placeholder="Paste the value" value="${attr(r.value)}" autocomplete="off">
            <button class="btn btn-sm btn-ghost wizard-secret-remove wizard-icon-btn" id="wz-secret-remove-${i}" type="button" aria-label="Remove ${attr(r.name || 'this secret')}">${ICON_CROSS}</button>
          </div>
        `).join('')}
      </div>
      <button class="btn btn-sm" id="wizard-secret-add" type="button">Add another</button>
      <p class="wizard-note">Saved with Fernet authenticated encryption. Use $NAME in instance and assistant settings.</p>
    `,
  };
}

// ── Step: Connect n8n ───────────────────────────────────────────────────────

const DOCKER_PLATFORMS = [
  {
    id: 'macos',
    name: 'macOS',
    blurb: 'Docker Desktop handles the daemon + CLI. Works on Intel and Apple Silicon.',
    steps: [
      'Install <a href="https://www.docker.com/products/docker-desktop/" target="_blank" rel="noopener">Docker Desktop for Mac</a> and open it once so the whale icon appears in the menu bar.',
      'In Terminal: <code>mkdir n8n &amp;&amp; cd n8n</code>',
      'Create <code>docker-compose.yml</code> with the content from the official guide below.',
      'Run <code>docker compose up -d</code>.',
      'Open <code>http://localhost:5678</code>, create an admin account, go to Settings &rarr; API, generate an API key.',
      'Paste <code>http://localhost:5678</code> and the API key below.',
    ],
  },
  {
    id: 'windows',
    name: 'Windows',
    blurb: 'Docker Desktop installs WSL 2 automatically if it is not already enabled.',
    steps: [
      'Install <a href="https://www.docker.com/products/docker-desktop/" target="_blank" rel="noopener">Docker Desktop for Windows</a>. On first run it will ask to enable WSL 2 — accept.',
      'Open PowerShell (or Windows Terminal): <code>mkdir n8n; cd n8n</code>',
      'Create <code>docker-compose.yml</code> with the content from the official guide below (Notepad or VS Code works).',
      'Run <code>docker compose up -d</code>.',
      'Open <code>http://localhost:5678</code>, create an admin account, go to Settings &rarr; API, generate an API key.',
      'Paste <code>http://localhost:5678</code> and the API key below.',
    ],
  },
  {
    id: 'linux',
    name: 'Linux / VPS',
    blurb: 'Any Linux box with Docker + Docker Compose installed. Typical for a VPS or home server.',
    steps: [
      'Install Docker Engine + Compose plugin (<a href="https://docs.docker.com/engine/install/" target="_blank" rel="noopener">official install</a>).',
      'On your server: <code>mkdir n8n &amp;&amp; cd n8n</code>',
      'Create <code>docker-compose.yml</code> with the content from the official guide below.',
      'Run <code>docker compose up -d</code>.',
      'Open <code>http://&lt;your-server-ip&gt;:5678</code>, create an admin account, go to Settings &rarr; API, generate an API key.',
      'Paste the URL and API key below.',
    ],
  },
];

const PLATFORM_GUIDES = [
  {
    id: 'docker',
    name: 'Docker Compose',
    difficulty: 'easy',
    blurb: 'Recommended for most self-hosters. Pick your OS below for the right install steps.',
    platforms: DOCKER_PLATFORMS,
    link: { label: 'Official Docker guide', url: 'https://docs.n8n.io/hosting/installation/docker/' },
  },
  {
    id: 'digitalocean',
    name: 'DigitalOcean',
    difficulty: 'easy',
    blurb: 'One-click marketplace droplet. Ships with Docker + n8n pre-configured.',
    steps: [
      'Create a DigitalOcean account (free credit often available).',
      'Marketplace &rarr; search "n8n" &rarr; Create Droplet (cheapest tier fine to start).',
      'Follow the post-install wizard to set a domain and admin email.',
      'In n8n: Settings &rarr; API &rarr; Create API Key.',
      'Paste the URL and API key below.',
    ],
    link: { label: 'DigitalOcean n8n marketplace listing', url: 'https://marketplace.digitalocean.com/apps/n8n' },
  },
  {
    id: 'hostinger',
    name: 'Hostinger',
    difficulty: 'easy',
    blurb: 'VPS template with n8n pre-installed. Low monthly cost, beginner-friendly dashboard.',
    steps: [
      'Buy any Hostinger VPS plan (KVM 1 or higher).',
      'During VPS setup, pick the "n8n" template from the OS/application list.',
      'Hostinger provisions it and gives you the URL + first admin credentials.',
      'In n8n: Settings &rarr; API &rarr; Create API Key.',
      'Paste the URL and API key below.',
    ],
    link: { label: 'Hostinger n8n VPS setup', url: 'https://www.hostinger.com/tutorials/how-to-install-n8n' },
  },
  {
    id: 'railway',
    name: 'Railway',
    difficulty: 'easy',
    blurb: 'Deploy from a template in one click. Great if you do not want to manage a server.',
    steps: [
      'Sign up at railway.app (GitHub OAuth works).',
      'New Project &rarr; Deploy a Template &rarr; search "n8n" &rarr; pick the official template.',
      'Wait 1-2 minutes for the build. Railway assigns you a public URL.',
      'Open the URL, create an admin account, go to Settings &rarr; API, generate an API key.',
      'Paste the URL and API key below.',
    ],
    link: { label: 'Railway n8n template', url: 'https://railway.app/template/n8n' },
  },
];

function _detectDefaultDockerPlatform() {
  const ua = (navigator.userAgent || '').toLowerCase();
  if (ua.includes('mac')) return 'macos';
  if (ua.includes('win')) return 'windows';
  return 'linux';
}

function renderN8n() {
  const n = state.data.n8n || {};
  const showGuides = state.data.path === 'walk-through';
  const activeGuide = n.guideTab || 'docker';
  const guide = PLATFORM_GUIDES.find(g => g.id === activeGuide);
  // Pre-select a sensible OS sub-tab for docker based on the user's own OS.
  const activeDockerOs = n.dockerOs || _detectDefaultDockerPlatform();
  const activePlatform = guide.platforms
    ? (guide.platforms.find(p => p.id === activeDockerOs) || guide.platforms[0])
    : null;
  const displayBlurb = activePlatform ? activePlatform.blurb : guide.blurb;
  const displaySteps = activePlatform ? activePlatform.steps : guide.steps;
  const guides = showGuides ? `
    <section aria-labelledby="wz-guide-label">
      <p class="wizard-section-label" id="wz-guide-label">Quick-start guide</p>
      <div class="wizard-platform-tabs" role="group" aria-labelledby="wz-guide-label">
        ${PLATFORM_GUIDES.map(g => `
          <button class="wizard-platform-tab" id="wz-guide-${g.id}" data-guide="${g.id}" type="button" aria-pressed="${g.id === activeGuide}">${g.name}</button>
        `).join('')}
      </div>
      <div class="wizard-platform-body">
        ${guide.platforms ? `
          <div class="wizard-os-tabs" role="group" aria-label="Operating system">
            ${guide.platforms.map(p => `
              <button type="button" class="wizard-docker-os-tab wizard-os-tab" id="wz-os-${p.id}" data-os="${p.id}" aria-pressed="${p.id === activePlatform.id}">${p.name}</button>
            `).join('')}
          </div>
        ` : ''}
        <p class="wizard-platform-blurb">${displayBlurb}</p>
        <ol>
          ${displaySteps.map(s => `<li>${s}</li>`).join('')}
        </ol>
        <p class="wizard-platform-link"><a href="${guide.link.url}" target="_blank" rel="noopener">${guide.link.label}</a></p>
      </div>
    </section>
  ` : '';
  return {
    title: 'Connect your n8n instance',
    subtitle: showGuides
      ? 'Follow a guide to get n8n running, then fill in the form.'
      : 'Paste the URL you open n8n at, plus an API key.',
    wide: showGuides,
    html: `
      <div class="wizard-n8n${showGuides ? ' with-guides' : ''}">
        ${guides}
        <div class="wizard-form">
          ${showGuides ? '<p class="wizard-section-label">Your instance</p>' : ''}
          <label for="wizard-n8n-name">
            Instance name
            <input type="text" id="wizard-n8n-name" name="instance-name" placeholder="e.g. Production" value="${attr(n.name || '')}" autocomplete="off">
          </label>
          <label for="wizard-n8n-url">
            n8n URL
            <input type="url" id="wizard-n8n-url" name="instance-url" placeholder="https://n8n.example.com" value="${attr(n.url || '')}" autocomplete="off" spellcheck="false">
          </label>
          <div>
            <div id="wizard-n8n-key-field"></div>
            <a class="wizard-help-link" href="https://docs.n8n.io/api/authentication/" target="_blank" rel="noopener">How to create an n8n API key</a>
            ${adminLocked() ? '<p class="wizard-note" id="wizard-n8n-admin-note">Installation administration is locked: type the key itself. It is stored encrypted with the instance, not as a named secret.</p>' : ''}
          </div>
          <div class="wizard-form-actions">
            <button class="btn btn-sm" id="wizard-n8n-test" type="button">Test connection</button>
            <div id="wizard-n8n-test-result" class="wizard-result" role="status" aria-live="polite"></div>
          </div>
        </div>
      </div>
    `,
  };
}

// ── Step: AI Assistant (now at position 4) ──────────────────────────────────

const AI_PROVIDERS = [
  {
    id: 'openrouter',
    name: 'OpenRouter',
    tag: 'recommended',
    blurb: 'One key, 11+ models (Claude, GPT-4o, Gemini, Llama). Easiest to get started.',
    keyUrl: 'https://openrouter.ai/keys',
    keyLabel: 'openrouter.ai/keys',
    placeholder: 'sk-or-...',
  },
  {
    id: 'openai',
    name: 'OpenAI',
    blurb: 'Direct API access to GPT-4o, GPT-4.1, and o-series reasoning models.',
    keyUrl: 'https://platform.openai.com/api-keys',
    keyLabel: 'platform.openai.com/api-keys',
    placeholder: 'sk-proj-...',
  },
  {
    id: 'anthropic',
    name: 'Anthropic',
    blurb: 'Direct API access to the Claude model family.',
    keyUrl: 'https://console.anthropic.com/settings/keys',
    keyLabel: 'console.anthropic.com/settings/keys',
    placeholder: 'sk-ant-...',
  },
  {
    id: 'ollama',
    name: 'Ollama',
    blurb: 'Run open-source models locally. No API key needed, just a URL.',
    keyUrl: 'https://ollama.com/download',
    keyLabel: 'ollama.com/download',
    placeholder: 'http://localhost:11434',
  },
];

function renderAI() {
  const ai = state.data.ai || {};
  const cur = AI_PROVIDERS.find(p => p.id === ai.provider);
  const isOllama = cur && cur.id === 'ollama';
  return {
    title: 'AI assistant',
    tag: 'Optional',
    subtitle: 'Turns on chat, error diagnosis and AI help in Code Lab. Pick a provider or skip. You can change this later in Settings.',
    html: `
      ${adminStepNote('Saving the AI assistant settings needs an installation administrator.')}
      <div class="wizard-options" role="radiogroup" aria-label="AI provider">
        ${AI_PROVIDERS.map(p => optionRow({
          type: 'radio', name: 'wizard-ai', value: p.id, checked: ai.provider === p.id,
          title: esc(p.name), desc: esc(p.blurb), tags: p.tag ? tag(p.tag, true) : '',
        })).join('')}
      </div>
      ${cur ? `
        <div class="wizard-ai-config">
          ${isOllama ? `
            <label for="wizard-ai-key">
              Ollama URL
              <input type="url" id="wizard-ai-key" placeholder="${cur.placeholder}" value="${attr(ai.api_key || '')}" autocomplete="off" spellcheck="false">
              <small>No Ollama yet? <a href="${cur.keyUrl}" target="_blank" rel="noopener">${cur.keyLabel}</a></small>
            </label>
          ` : `
            <div>
              <div id="wizard-ai-key-field"></div>
              <small>No key yet? <a href="${cur.keyUrl}" target="_blank" rel="noopener">${cur.keyLabel}</a></small>
            </div>
          `}
          <label for="wizard-ai-model">
            Model <span class="wizard-label-hint">optional, a default is picked if blank</span>
            <select id="wizard-ai-model"><option value="">Loading…</option></select>
            <input type="text" id="wizard-ai-model-custom" aria-label="Custom model name" placeholder="${modelHint(cur.id)}" style="display:none;margin-top:8px" value="${attr(ai.model || '')}" autocomplete="off" spellcheck="false">
          </label>
          <div class="wizard-form-actions">
            <button class="btn btn-sm" id="wizard-ai-test" type="button">Test connection</button>
            <div id="wizard-ai-test-result" class="wizard-result" role="status" aria-live="polite"></div>
          </div>
        </div>
      ` : ''}
    `,
  };
}

// Placeholder for the custom model field: the server's default for the provider.
function modelHint(provider) {
  return attr(modelDefaults[provider] || '');
}

// ── Step: Done ──────────────────────────────────────────────────────────────

function renderDone() {
  const ai = state.data.ai;
  const n8n = state.data.n8n;
  const secrets = state.data.secrets.filter(s => s.name && s.value);
  const none = (text) => `<span class="muted">${text}</span>`;
  return {
    title: "You're all set",
    subtitle: 'Here is what you set up. You can change any of it later in Settings.',
    html: `
      <dl class="wizard-summary">
        <div class="wizard-summary-row"><dt>Secrets</dt><dd>${secrets.length ? secrets.map(s => '$' + esc(s.name)).join(', ') : none('None')}</dd></div>
        <div class="wizard-summary-row"><dt>n8n</dt><dd>${n8n ? `${esc(n8n.name)} (${esc(n8n.url)})` : none('Not connected yet')}</dd></div>
        <div class="wizard-summary-row"><dt>AI assistant</dt><dd>${ai ? `${esc(ai.provider)}${ai.model ? ` / ${esc(ai.model)}` : ''}` : none('Skipped')}</dd></div>
      </dl>
      <p class="wizard-note">Where to go next: Workflows lists everything on your n8n instance, Errors shows recent failures, and Code Lab is where you write and test Code nodes with AI help.</p>
    `,
  };
}

// ── Step body bindings ──────────────────────────────────────────────────────

function bindBody(id) {
  if (id === 'welcome') {
    document.querySelectorAll('input[name="wizard-path"]').forEach(el => {
      el.addEventListener('change', () => { state.data.path = el.value; render(); });
    });
    return;
  }
  if (id === 'stack') {
    document.querySelectorAll('.wizard-stack-check').forEach(cb => {
      cb.addEventListener('change', () => {
        const tid = cb.dataset.tid;
        if (!state.data.stack.selected[tid]) state.data.stack.selected[tid] = { selected: false, fields: {} };
        state.data.stack.selected[tid].selected = cb.checked;
        render();
      });
    });
    document.querySelectorAll('.wizard-stack-field').forEach(input => {
      input.addEventListener('input', () => {
        const tid = input.dataset.tid;
        const fid = input.dataset.fid;
        if (!state.data.stack.selected[tid]) state.data.stack.selected[tid] = { selected: false, fields: {} };
        state.data.stack.selected[tid].fields[fid] = input.value;
        state.data.stack.edited = true;
      });
    });
    // Each row is a <label> around its checkbox, so the whole row toggles
    // natively. Remember which Settings disclosures are open across re-renders.
    document.querySelectorAll('.wizard-option-settings').forEach(d => {
      d.addEventListener('toggle', () => {
        if (d.open) stackSettingsOpen.add(d.dataset.tid);
        else stackSettingsOpen.delete(d.dataset.tid);
      });
    });
    const retryBtn = document.getElementById('wizard-stack-retry');
    if (retryBtn) {
      retryBtn.addEventListener('click', () => { retryFailedStack(); });
    }
    return;
  }
  if (id === 'secrets') {
    const readRows = () => [...document.querySelectorAll('.wizard-secret-row')].map(r => ({
      name: r.querySelector('.wizard-secret-name').value.trim().toUpperCase().replace(/\s+/g, '_'),
      value: r.querySelector('.wizard-secret-value').value,
    }));
    document.getElementById('wizard-secret-add').addEventListener('click', () => {
      state.data.secrets = readRows();
      state.data.secrets.push({ name: '', value: '' });
      render();
      const rowsEl = document.querySelectorAll('.wizard-secret-name');
      if (rowsEl.length) rowsEl[rowsEl.length - 1].focus();
    });
    document.querySelectorAll('.wizard-secret-remove').forEach(btn => {
      btn.addEventListener('click', () => {
        state.data.secrets = readRows();
        const i = parseInt(btn.closest('.wizard-secret-row').dataset.i, 10);
        state.data.secrets.splice(i, 1);
        render();
      });
    });
    document.querySelectorAll('.wizard-secret-name, .wizard-secret-value').forEach(el => {
      el.addEventListener('input', () => { state.data.secrets = readRows(); });
    });
    return;
  }
  if (id === 'n8n') {
    document.querySelectorAll('.wizard-platform-tab').forEach(el => {
      el.addEventListener('click', () => {
        state.data.n8n = state.data.n8n || {};
        state.data.n8n.guideTab = el.dataset.guide;
        render();
      });
    });
    document.querySelectorAll('.wizard-docker-os-tab').forEach(el => {
      el.addEventListener('click', () => {
        state.data.n8n = state.data.n8n || {};
        state.data.n8n.dockerOs = el.dataset.os;
        render();
      });
    });
    const nameEl = document.getElementById('wizard-n8n-name');
    const urlEl = document.getElementById('wizard-n8n-url');
    const keyContainer = document.getElementById('wizard-n8n-key-field');

    const n = state.data.n8n || {};
    // The field of the previous render goes, with its list on <body>.
    if (n8nKeyField) n8nKeyField.destroy();
    n8nKeyField = secretField({
      container: keyContainer,
      label: 'API Key',
      prefix: 'N8N_KEY',
      context: (n.name || '').trim(),
      initialValue: n.api_key || '',
      placeholder: 'Paste your n8n API key',
    });

    const store = () => {
      state.data.n8n = {
        ...state.data.n8n,
        name: nameEl.value.trim(),
        url: urlEl.value.trim(),
        api_key: n8nKeyField ? n8nKeyField.getValue() : '',
      };
      if (n8nKeyField) n8nKeyField.setContext(nameEl.value.trim());
    };
    [nameEl, urlEl].forEach(el => el && el.addEventListener('input', store));

    const testBtn = document.getElementById('wizard-n8n-test');
    if (testBtn) testBtn.addEventListener('click', () => testN8n());
    return;
  }
  if (id === 'ai') {
    document.querySelectorAll('input[name="wizard-ai"]').forEach(el => {
      el.addEventListener('change', () => {
        state.data.ai = { provider: el.value, api_key: '', model: '' };
        render();
      });
    });

    const ai = state.data.ai;
    if (ai) {
      const modelSel = document.getElementById('wizard-ai-model');
      const customEl = document.getElementById('wizard-ai-model-custom');
      const isOllama = ai.provider === 'ollama';

      if (isOllama) {
        const keyEl = document.getElementById('wizard-ai-key');
        if (keyEl) keyEl.addEventListener('input', () => { state.data.ai.api_key = keyEl.value; });
      } else {
        const keyContainer = document.getElementById('wizard-ai-key-field');
        if (keyContainer) {
          const provPrefix = `${(ai.provider || 'LLM').toUpperCase()}_KEY`;
          if (aiKeyField) aiKeyField.destroy();
          aiKeyField = secretField({
            container: keyContainer,
            label: 'API Key',
            prefix: provPrefix,
            context: '',
            initialValue: ai.api_key || '',
            placeholder: AI_PROVIDERS.find(p => p.id === ai.provider)?.placeholder || 'sk-...',
          });
        }
      }

      if (modelSel) {
        populateModelSelect(modelSel, customEl, ai.provider, ai.model).catch(() => {});
        modelSel.addEventListener('change', () => {
          if (modelSel.value === '__custom__') {
            if (customEl) {
              customEl.style.display = '';
              customEl.focus();
              state.data.ai.model = customEl.value || '';
            }
          } else {
            if (customEl) customEl.style.display = 'none';
            state.data.ai.model = modelSel.value;
          }
        });
      }
      if (customEl) {
        customEl.addEventListener('input', () => {
          if (modelSel && modelSel.value === '__custom__') {
            state.data.ai.model = customEl.value;
          }
        });
      }

      const testBtn = document.getElementById('wizard-ai-test');
      if (testBtn) testBtn.addEventListener('click', () => testAI());
    }
    return;
  }
  if (id === 'mirror') {
    bindMirror();
    return;
  }
}

// ── API actions ─────────────────────────────────────────────────────────────

async function fetchModels(provider, ollamaUrl = '') {
  if (modelCache[provider] && provider !== 'ollama') return modelCache[provider];
  try {
    const qs = new URLSearchParams({ provider });
    if (provider === 'ollama' && ollamaUrl) qs.set('ollama_url', ollamaUrl);
    const data = await get(`/api/assistant/models?${qs.toString()}`);
    const models = Array.isArray(data.models) ? data.models : [];
    modelCache[provider] = models;
    if (typeof data.default === 'string') modelDefaults[provider] = data.default;
    return models;
  } catch {
    modelCache[provider] = [];
    return [];
  }
}

async function populateModelSelect(modelSel, customEl, provider, currentModel) {
  const ollamaUrl = provider === 'ollama' ? (state.data.ai?.api_key || '') : '';
  const models = await fetchModels(provider, ollamaUrl);
  const cur = currentModel || '';
  const inList = cur && models.some(m => m.id === cur);
  if (customEl) customEl.placeholder = modelDefaults[provider] || '';

  if (provider === 'ollama' && !models.length) {
    // No Ollama running — show placeholder, leave field empty.
    modelSel.innerHTML = `
      <option value="">Start Ollama and refresh</option>
      <option value="__custom__">&mdash; custom model &mdash;</option>
    `;
    if (customEl) customEl.style.display = 'none';
    state.data.ai.model = '';
    return;
  }

  const options = models.map(m =>
    `<option value="${attr(m.id)}" ${m.id === cur ? 'selected' : ''}>${esc(m.name || m.id)}</option>`
  );
  options.push(`<option value="__custom__" ${cur && !inList ? 'selected' : ''}>&mdash; custom model &mdash;</option>`);
  modelSel.innerHTML = options.join('');

  if (cur && !inList) {
    // Current model is not in the list — treat as custom.
    modelSel.value = '__custom__';
    if (customEl) {
      customEl.style.display = '';
      customEl.value = cur;
    }
    state.data.ai.model = cur;
  } else if (!cur && models.length) {
    // Nothing chosen yet: the server default when listed, else the first model.
    const def = modelDefaults[provider];
    const pick = models.some(m => m.id === def) ? def : models[0].id;
    modelSel.value = pick;
    if (customEl) customEl.style.display = 'none';
    state.data.ai.model = pick;
  } else {
    if (customEl) customEl.style.display = 'none';
    state.data.ai.model = modelSel.value;
  }
}

function readAIKey() {
  const ai = state.data.ai;
  if (!ai) return '';
  if (ai.provider === 'ollama') {
    const keyEl = document.getElementById('wizard-ai-key');
    return keyEl ? keyEl.value : ai.api_key || '';
  }
  return aiKeyField ? aiKeyField.getValue() : (ai.api_key || '');
}

async function testAI() {
  const ai = state.data.ai;
  if (!ai) return;
  const key = readAIKey();
  if (!key) { toast.error(ai.provider === 'ollama' ? 'Enter your Ollama URL first' : 'Enter your API key first'); return; }
  const resultEl = document.getElementById('wizard-ai-test-result');
  resultEl.innerHTML = '<span class="muted">Testing…</span>';
  try {
    const body = { provider: ai.provider };
    if (ai.provider === 'ollama') body.ollama_url = key;
    else body.api_key = key;
    if (ai.model) body.model = ai.model;
    const r = await post('/api/admin/assistant/test', body);
    if (r.ok) {
      resultEl.innerHTML = `<span class="ok">Connected${r.model ? ` (${esc(r.model)})` : ''}</span>`;
    } else {
      resultEl.innerHTML = `<span class="err">${esc(r.error || 'Test failed')}</span>`;
    }
  } catch (e) {
    resultEl.innerHTML = `<span class="err">${esc(e.message)}</span>`;
  }
}

async function saveAI() {
  const ai = state.data.ai;
  if (!ai) return;
  if (adminLocked()) {
    toast.error('AI assistant settings were not saved: installation administration is locked.');
    return;
  }
  let key = readAIKey();
  ai.api_key = key;

  // Promote raw keys to secrets store (not Ollama URLs).
  if (key && !key.startsWith('$') && ai.provider !== 'ollama') {
    try {
      const r = await post('/api/admin/secrets/promote', {
        value: key,
        prefix: `${ai.provider.toUpperCase()}_KEY`,
        context: '',
      });
      if (r && r.ref) {
        key = r.ref;
        ai.api_key = key;
        invalidateRefsCache();
      }
    } catch (e) {
      toast.error(`Could not save API key to secrets: ${e.message}. Storing inline instead.`);
    }
  }

  const body = { provider: ai.provider, api_key: key };
  if (ai.model) body.model = ai.model;
  if (ai.provider === 'ollama') body.ollama_url = key;
  await post('/api/assistant/config', body).catch(() => {});
}

async function testN8n() {
  const n = state.data.n8n || {};
  const name = document.getElementById('wizard-n8n-name')?.value.trim() || n.name;
  const url = document.getElementById('wizard-n8n-url')?.value.trim() || n.url;
  const api_key = n8nKeyField ? n8nKeyField.getValue() : (n.api_key || '');
  if (!url || !api_key) { toast.error('Fill URL and API key first'); return; }
  state.data.n8n = { ...n, name, url, api_key };
  const resultEl = document.getElementById('wizard-n8n-test-result');
  resultEl.innerHTML = '<span class="muted">Testing…</span>';
  try {
    const r = await apiFetch('/api/n8n/test-creds', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ url, api_key }),
    }).catch(() => null);
    if (r) {
      const data = await r.json().catch(() => ({}));
      if (r.ok) {
        if (data.connected) {
          resultEl.innerHTML = '<span class="ok">Connected</span>';
          state.data.n8nTestResult = { ok: true };
          return;
        }
        resultEl.innerHTML = `<span class="err">${esc(data.message || 'Connection failed')}</span>`;
        return;
      }
      resultEl.innerHTML = `<span class="err">${esc(data.detail || data.message || `HTTP ${r.status}`)}</span>`;
      return;
    }
    resultEl.innerHTML = '<span class="muted">Checked again when you select Connect and continue.</span>';
  } catch (e) {
    resultEl.innerHTML = `<span class="err">${esc(e.message)}</span>`;
  }
}

async function saveN8n() {
  const nameEl = document.getElementById('wizard-n8n-name');
  const urlEl = document.getElementById('wizard-n8n-url');
  const name = nameEl ? nameEl.value.trim() : '';
  const url = urlEl ? urlEl.value.trim() : '';
  let api_key = n8nKeyField ? n8nKeyField.getValue() : '';

  if (!name || !url || !api_key) {
    toast.error('Fill in all three fields');
    return false;
  }

  // Promote raw key to secrets store. A locked open install cannot: the key stays with the instance.
  if (!api_key.startsWith('$') && !adminLocked()) {
    try {
      const r = await post('/api/admin/secrets/promote', {
        value: api_key,
        prefix: 'N8N_KEY',
        context: name,
      });
      if (r && r.ref) {
        api_key = r.ref;
        invalidateRefsCache();
      }
    } catch (e) {
      toast.error(`Could not save key to secrets: ${e.message}. Storing inline instead.`);
    }
  }

  state.data.n8n = { ...(state.data.n8n || {}), name, url, api_key };

  try {
    await post('/api/n8n/instances', { name, url, api_key });
    toast.success(`Connected to ${name}`);
    return true;
  } catch (e) {
    toast.error(`Could not connect: ${e.message}`);
    return false;
  }
}

async function saveSecrets() {
  const toSave = state.data.secrets.filter(s => s.name && s.value);
  if (toSave.length && adminLocked()) {
    toast.error('Secrets were not saved: installation administration is locked.');
    return;
  }
  let saved = 0;
  for (const s of toSave) {
    try {
      await post('/api/admin/secrets', { name: s.name, value: s.value });
      saved += 1;
    } catch (e) {
      toast.error(`Failed to save $${s.name}: ${e.message}`);
    }
  }
  if (saved) toast.success(`Saved ${saved} secret${saved === 1 ? '' : 's'}`);
}

// ── Step: Mirror (sync AgeniusDesk secrets to n8n as typed credentials) ─────

function renderMirror() {
  return {
    title: 'Sync credentials to n8n',
    subtitle: 'Push your secrets into n8n as typed credentials. Workflows reference them by ID, so raw values never land in workflow JSON. Skip any you do not need in n8n.',
    html: `
      ${adminStepNote('Reading stored secrets and syncing them to n8n needs an installation administrator.')}
      <div id="wizard-mirror-target" class="wizard-target"></div>
      <div id="wizard-mirror-list">
        <p class="wizard-empty" role="status">Loading secrets…</p>
      </div>
      <div id="wizard-mirror-result" class="wizard-mirror-results" aria-live="polite"></div>
      <div class="wizard-mirror-actions">
        <button class="btn" id="wizard-mirror-btn" type="button">Mirror to n8n</button>
        <span id="wizard-mirror-hint" class="wizard-note" aria-live="polite"></span>
      </div>
    `,
  };
}

async function bindMirror() {
  const targetEl = document.getElementById('wizard-mirror-target');
  const listEl = document.getElementById('wizard-mirror-list');
  const btn = document.getElementById('wizard-mirror-btn');
  const resultEl = document.getElementById('wizard-mirror-result');
  const hintEl = document.getElementById('wizard-mirror-hint');

  // Resolve the target n8n instance. The wizard just saved one in the previous
  // step; fall back to the active instance from the instances list otherwise.
  let instanceId = state.data.n8n?.id || '';
  let instanceName = state.data.n8n?.name || '';
  let instanceUrl = state.data.n8n?.url || '';
  if (!instanceId) {
    try {
      const r = await get('/api/n8n/instances');
      const instances = r.instances || [];
      if (instances.length) {
        const active = instances.find(i => i.active) || instances[0];
        instanceId = active.id;
        instanceName = active.name || '';
        instanceUrl = active.url || '';
      }
    } catch { /* fall through to the no-instance branch below */ }
  }

  if (!instanceId) {
    targetEl.textContent = '';
    listEl.innerHTML = `<p class="wizard-empty">No n8n instance is connected yet, so there is nothing to sync into. Go back to add one, or skip this step.</p>`;
    btn.disabled = true;
    return;
  }

  targetEl.innerHTML = `Target: <code>${esc(instanceName || instanceId)}</code> ${esc(instanceUrl)}`;

  // Fetch the credential-type list from THIS n8n instance — schemas are
  // fetched live from the target, so the dropdown only shows types the
  // instance actually supports. First call takes ~1s (parallel schema probes),
  // subsequent calls hit the backend's 5-min cache.
  let types = [];
  try {
    const r = await get(`/api/n8n-credentials/${encodeURIComponent(instanceId)}/mappings`);
    types = r.types || [];
  } catch (e) {
    listEl.innerHTML = `<div class="wizard-callout wizard-callout-error" role="alert"><p class="wizard-callout-title">Could not load credential types from n8n</p><p>${esc(e.message)}</p></div>`;
    btn.disabled = true;
    return;
  }

  // Pull the real stored secrets — includes anything added in the Secrets step
  // plus anything the AI Assistant step promoted (e.g. provider keys saved via
  // /api/admin/secrets/promote). Compound secrets are skipped here because
  // the batch UI expects one row per $NAME; they can be mirrored from the
  // Secrets page after the wizard closes.
  let storedSecrets = [];
  try {
    const r = await get('/api/admin/secrets');
    storedSecrets = (r.secrets || []).filter(s => s.kind !== 'compound');
  } catch {
    storedSecrets = [];
  }

  // Respect per-secret instance scope if any were set (wizard just configured
  // one instance so most will be unscoped — unscoped = everywhere).
  const secrets = storedSecrets.filter(s => {
    const scope = Array.isArray(s.allowed_instances) ? s.allowed_instances : [];
    return scope.length === 0 || scope.includes(instanceId);
  });

  if (!secrets.length) {
    listEl.innerHTML = `<p class="wizard-empty">No secrets to sync. Add some on the Secrets page after setup.</p>`;
    btn.disabled = true;
    return;
  }

  const items = secrets.map(s => {
    const detected = detectTypeClient(s.name, types);
    return {
      secret_name: s.name,
      credential_type: detected,
      skip: !detected, // no match → default to skip; user can flip.
    };
  });
  state.data.mirror = { instanceId, instanceName, items, results: null };

  listEl.innerHTML = `
    <div class="wizard-mirror-table" role="table" aria-label="Secrets to sync">
      <div class="wizard-mirror-head" role="row">
        <span role="columnheader">Secret</span>
        <span role="columnheader">Credential type</span>
        <span role="columnheader" class="wizard-mirror-skip-cell">Skip</span>
      </div>
      ${items.map((item, i) => `
        <div class="wizard-mirror-row" role="row" data-i="${i}">
          <code role="cell">$${esc(item.secret_name)}</code>
          <span role="cell">
            <select class="wizard-mirror-type" aria-label="n8n credential type for $${attr(item.secret_name)}">
              <option value="">Pick a type</option>
              ${types.map(t => `<option value="${attr(t.type)}" ${t.type === item.credential_type ? 'selected' : ''}>${esc(t.display_name)}</option>`).join('')}
            </select>
          </span>
          <span role="cell" class="wizard-mirror-skip-cell">
            <label><input type="checkbox" class="wizard-mirror-skip wizard-check" aria-label="Skip $${attr(item.secret_name)}" ${item.skip ? 'checked' : ''}></label>
          </span>
        </div>
      `).join('')}
    </div>
  `;

  listEl.querySelectorAll('.wizard-mirror-row').forEach(row => {
    const i = parseInt(row.dataset.i, 10);
    const typeSel = row.querySelector('.wizard-mirror-type');
    const skipCb = row.querySelector('.wizard-mirror-skip');
    typeSel.addEventListener('change', () => {
      state.data.mirror.items[i].credential_type = typeSel.value;
      // If the user picked a type, clear the auto-skip so their choice takes effect.
      if (typeSel.value) {
        state.data.mirror.items[i].skip = false;
        skipCb.checked = false;
      }
    });
    skipCb.addEventListener('change', () => {
      state.data.mirror.items[i].skip = skipCb.checked;
    });
  });

  btn.addEventListener('click', async () => {
    await doMirror(btn, hintEl, resultEl);
  });
}

function detectTypeClient(secretName, types) {
  const upper = (secretName || '').toUpperCase();
  for (const t of types) {
    for (const p of (t.name_patterns || [])) {
      if (upper.includes(p.toUpperCase())) return t.type;
    }
  }
  return '';
}

async function doMirror(btn, hintEl, resultEl) {
  const m = state.data.mirror;
  if (!m || !m.instanceId) return;

  // Only send items the user has actually decided about (has a type OR is skipped).
  // Items with no type and no skip check get treated as skipped implicitly.
  const payload = m.items.map(it => ({
    secret_name: it.secret_name,
    credential_type: it.credential_type || '',
    skip: !!(it.skip || !it.credential_type),
  }));

  btn.disabled = true;
  btn.textContent = 'Mirroring…';
  hintEl.textContent = '';
  resultEl.innerHTML = '';

  try {
    const r = await post(`/api/n8n-credentials/${m.instanceId}/mirror`, { items: payload });
    m.results = r.results || [];
    renderMirrorResults(resultEl, m.results);
    const ok = m.results.filter(x => x.status === 'ok').length;
    const err = m.results.filter(x => x.status === 'error').length;
    btn.textContent = err ? 'Mirror again' : 'Mirrored';
    hintEl.textContent = err ? 'Some items failed. Fix them and mirror again.' : 'Done. Select Next to finish.';
  } catch (e) {
    resultEl.innerHTML = `<div class="wizard-callout wizard-callout-error" role="alert"><p class="wizard-callout-title">Mirror failed</p><p>${esc(e.message)}</p></div>`;
    btn.textContent = 'Mirror to n8n';
  } finally {
    btn.disabled = false;
  }
}

function renderMirrorResults(container, results) {
  if (!results || !results.length) {
    container.innerHTML = '<p class="muted">No results.</p>';
    return;
  }
  const ok = results.filter(r => r.status === 'ok').length;
  const skipped = results.filter(r => r.status === 'skipped').length;
  const err = results.filter(r => r.status === 'error').length;
  container.innerHTML = `
    <div class="wizard-callout${err ? ' wizard-callout-error' : ''}">
      <p class="wizard-callout-title">${ok} mirrored, ${skipped} skipped, ${err} failed</p>
      <ul>
        ${results.map(r => {
          if (r.status === 'ok') {
            return `<li class="ok">Mirrored: $${esc(r.secret_name)} to ${esc(r.credential_name || r.credential_id || '')} <span class="muted">(${esc(r.credential_type)})</span></li>`;
          }
          if (r.status === 'skipped') {
            return `<li class="muted">Skipped: $${esc(r.secret_name)}</li>`;
          }
          return `<li class="err">Failed: $${esc(r.secret_name)}: ${esc(r.error || 'failed')}</li>`;
        }).join('')}
      </ul>
    </div>
  `;
}
