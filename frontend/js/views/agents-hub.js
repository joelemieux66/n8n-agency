/**
 * Agents — one entry for building and managing agents.
 *
 * Tabs:
 *   Fleet    — the LangGraph fleet (views/langgraph.js): catalog, run, approve, history.
 *   Build    — the Agent Builder half of Code Lab (views/codelab.js, agent surface).
 *   Sessions — Claude Code session capture (views/agents.js).
 *
 * Nav opts: { tab, agentId, run } — `agentId`/`run` imply the Fleet tab.
 */

import * as fleet from './langgraph.js';
import * as build from './codelab.js';
import * as sessions from './agents.js';

const TABS = [
  ['fleet', 'Fleet', 'Run, watch, and approve the agent fleet'],
  ['build', 'Build', 'Write and register LangGraph or PydanticAI agents'],
  ['sessions', 'Sessions', 'Claude Code sessions captured by the hook'],
];
const STORE_KEY = 'agents-hub-tab';

let _active = null;   // sub-view module currently mounted
let _pane = null;

export async function render(container, opts) {
  opts = opts || window.__viewOpts || {};
  let tab = opts.tab || _stored() || 'fleet';
  if (opts.agentId || opts.run) tab = 'fleet';
  // Agent surface gate (AGD_AGENTS_ENABLED): without the fleet only Sessions remains.
  const agentsOn = window.__agentsEnabled !== false;
  if (!agentsOn) tab = 'sessions';

  container.innerHTML = `
    <div class="agents-hub-tabs" style="display:flex;gap:2px;margin-bottom:14px;border-bottom:1px solid var(--border-dim)">
      ${TABS.filter(([id]) => agentsOn || id === 'sessions').map(([id, label, title]) =>
        `<button class="tab-btn" data-tab="${id}" title="${title}">${label}</button>`).join('')}
    </div>
    <div id="agents-hub-pane"></div>
  `;
  _pane = container.querySelector('#agents-hub-pane');
  container.querySelectorAll('.agents-hub-tabs .tab-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
      // A tab click is a fresh visit: drop any deep-link opts from the nav.
      window.__viewOpts = null;
      show(container, btn.dataset.tab);
    });
  });
  await show(container, tab);
}

export function cleanup() {
  if (_active && typeof _active.cleanup === 'function') {
    try { _active.cleanup(); } catch { /* sub-view cleanup is best-effort */ }
  }
  _active = null;
}

async function show(container, tab) {
  cleanup();
  container.querySelectorAll('.agents-hub-tabs .tab-btn').forEach((b) => {
    b.classList.toggle('active', b.dataset.tab === tab);
  });
  try { localStorage.setItem(STORE_KEY, tab); } catch { /* ignore */ }
  _pane.innerHTML = '';
  if (tab === 'build') {
    _active = build;
    await build.render(_pane, { surface: 'agent' });
  } else if (tab === 'sessions') {
    _active = sessions;
    await sessions.render(_pane);
  } else {
    _active = fleet;
    await fleet.render(_pane);
  }
}

function _stored() {
  try { return localStorage.getItem(STORE_KEY); } catch { return null; }
}
