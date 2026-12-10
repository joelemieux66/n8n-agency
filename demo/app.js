/* n8n Agency clickable demo — static, nothing wired.
   Two simulated n8n instances with seeded workflows, errors, and
   pre-written AI root-cause analyses. */

'use strict';

/* ── Seeded data ───────────────────────────────────────── */

const SPARK = '<svg class="spark" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 3l1.9 5.8L19.7 11 13.9 12.9 12 18.7 10.1 12.9 4.3 11 10.1 9.1z"/></svg>';

const INSTANCES = {
  test: {
    name: 'Test',
    stats: {
      workflows: 95, active: 21, failureRate: '2%', errors24h: 21,
      executions: 50, successPct: '98%', activePct: 22,
    },
    // 30 runs: s=success e=error r=running d=dim/empty
    timeline: 'ssssssssssesssssssssesssssssdr',
    errors: [
      {
        name: 'Engagement Tracker', msg: 'The service is receiving too many requests from you',
        count: 7, time: 'Jun 27, 04:59:18 PM', ago: 'just now',
        ai: {
          conf: 'high',
          root: 'The downstream API is <b>rate limiting</b> your requests (HTTP 429). All 7 failures landed inside a ~4 minute window on the same <b>HTTP Request</b> node, which means a burst of executions exceeded the provider\'s per-minute quota rather than a one-off blip.',
          evidence: [
            '7 occurrences in 24h, all on node <b>"Fetch engagement"</b> (HTTP Request).',
            'Error text "too many requests" maps to status <b>429</b>.',
            'Failures are clustered, not spread out — consistent with quota exhaustion, not an outage.',
          ],
          fix: 'Throttle the node so you stay under the quota. Two options:',
          steps: [
            'On the HTTP Request node, enable <b>Retry On Fail</b> (3 attempts, 5s+ wait) so transient 429s self-heal.',
            'For sustained volume, batch upstream with <b>Split In Batches</b> + a <b>Wait</b> node between batches.',
          ],
          code: '<span class="c">// Wait node expression — back off when rate limited</span>\n<span class="k">const</span> retryAfter = $json.headers?.[<span class="s">"retry-after"</span>] ?? <span class="s">5</span>;\n<span class="k">return</span> { waitSeconds: Number(retryAfter) };',
        },
      },
      {
        name: 'GLOBAL — Error Poller → Mission Control', msg: 'Authorization failed - please check your credentials',
        count: 3, time: 'Jun 26, 07:59:38 PM', ago: '17h ago',
        ai: {
          conf: 'high',
          root: 'The credential used to reach <b>Mission Control</b> is rejected (401/403). Because it fails identically on every run, this is an <b>expired or rotated key</b>, not a transient network issue.',
          evidence: [
            '3 of 3 runs failed with the same auth error — deterministic, not flaky.',
            'Message "Authorization failed" indicates the token was received but refused.',
            'No partial successes, so the request reaches the server before being denied.',
          ],
          fix: 'Rotate and re-link the credential:',
          steps: [
            'Open <b>Secrets</b> and update <b>$MISSION_CONTROL_KEY</b> with a fresh token.',
            'Click <b>Sync to n8n</b>, then re-open the node and confirm the credential is selected.',
            'Use <b>Test connection</b> to verify before re-running.',
          ],
        },
      },
      {
        name: 'Lead Enrichment', msg: 'Multiple matches found',
        count: 4, time: 'Jun 26, 07:59:38 PM', ago: '17h ago',
        ai: {
          conf: 'med',
          root: 'The enrichment lookup returned <b>more than one record</b> for a query that a downstream node expects to be unique. The workflow has no tie-breaker, so an ambiguous match throws instead of picking a row.',
          evidence: [
            '"Multiple matches found" is raised by the consuming node, not the lookup itself.',
            '4 occurrences — likely the same fuzzy-match inputs (company names without a domain).',
          ],
          fix: 'Disambiguate before the consuming node:',
          steps: [
            'Add a <b>Sort</b> (by match score, descending) then <b>Limit</b> to 1 item.',
            'Or branch with an <b>IF</b> node and route multi-match cases to a manual-review queue.',
          ],
          code: '<span class="c">// Keep the highest-confidence match</span>\n<span class="k">return</span> $input.all()\n  .sort((a, b) =&gt; b.json.score - a.json.score)\n  .slice(<span class="s">0</span>, <span class="s">1</span>);',
        },
      },
      {
        name: 'List Mail Folders (throwaway)', msg: 'Bad request - please check your parameters',
        count: 1, time: 'Jun 26, 07:59:38 PM', ago: '17h ago',
        ai: {
          conf: 'med',
          root: 'The provider rejected the request payload (HTTP 400). One or more parameters are <b>missing or malformed</b> for this endpoint.',
          evidence: [
            'Single occurrence — consistent with a one-off bad input or a node misconfiguration.',
            '"Bad request" is a client-side error, so retrying unchanged will fail the same way.',
          ],
          fix: 'Inspect the outgoing request:',
          steps: [
            'Open the node\'s last execution and check the resolved parameters against the API docs.',
            'Confirm required fields are mapped and no expression resolved to <code>undefined</code>.',
          ],
        },
      },
      {
        name: 'Booking Bot (dev)', msg: 'Bad request - please check your parameters',
        count: 1, time: 'Jun 26, 07:59:38 PM', ago: '17h ago',
        ai: {
          conf: 'med',
          root: 'A required parameter resolved to an empty value before the request was sent, producing a 400 from the API.',
          evidence: [
            'Dev workflow — likely an expression referencing a field that is not present on every item.',
            'Single failure, no retries logged.',
          ],
          fix: 'Guard the input mapping:',
          steps: [
            'Add a <b>Set</b> node with defaults for optional fields.',
            'Use a <b>Filter</b> to drop items missing required fields before the request.',
          ],
        },
      },
      {
        name: 'Lead Scraper', msg: 'there is no parameter $1',
        count: 2, time: 'Jun 26, 07:59:38 PM', ago: '17h ago',
        ai: {
          conf: 'high',
          root: 'A <b>Postgres</b> node uses a positional placeholder <code>$1</code> in its query, but no <b>query parameter</b> was bound to it, so the driver has nothing to substitute.',
          evidence: [
            'Error "there is no parameter $1" comes from the SQL driver, not n8n.',
            '2 occurrences on the same node — the binding is missing in the node config, not the data.',
          ],
          fix: 'Bind the placeholder:',
          steps: [
            'In the Postgres node, add the value under <b>Query Parameters</b> in <code>$1</code> order.',
            'Or switch to an expression-built query if the value comes from upstream items.',
          ],
          code: '<span class="c">-- query</span>\n<span class="k">SELECT</span> * <span class="k">FROM</span> leads <span class="k">WHERE</span> domain = $1;\n<span class="c">-- Query Parameters: [ {{ $json.domain }} ]</span>',
        },
      },
      {
        name: 'TestCase-Autofix', msg: 'mesage is not defined [line 8]',
        count: 2, time: 'Jun 26, 07:59:38 PM', ago: '17h ago',
        ai: {
          conf: 'high',
          root: 'A <b>typo</b> in a Code node: <code>mesage</code> is referenced on line 8 but never declared. JavaScript throws a <code>ReferenceError</code>. The intended variable is almost certainly <code>message</code>.',
          evidence: [
            'Error names the exact identifier and line: <code>mesage is not defined [line 8]</code>.',
            'Deterministic — fails every run until the name is corrected.',
          ],
          fix: 'Rename the variable on line 8:',
          steps: ['Change <code>mesage</code> to <code>message</code> (or declare it before use).'],
          code: '<span class="del">- return { text: mesage };</span>\n<span class="add">+ return { text: message };</span>',
        },
      },
      {
        name: 'Email Assistant 4 - get many', msg: 'The service failed to process your request',
        count: 1, time: 'Jun 26, 07:59:37 PM', ago: '17h ago',
        ai: {
          conf: 'med',
          root: 'The upstream service returned a <b>5xx</b> — a server-side failure on their end, not a problem with your payload.',
          evidence: [
            'Generic "failed to process" message with no parameter detail = server fault.',
            'Single occurrence — likely transient.',
          ],
          fix: 'Make the call resilient:',
          steps: [
            'Enable <b>Retry On Fail</b> with exponential backoff on the node.',
            'If it persists, check the provider status page before changing the workflow.',
          ],
        },
      },
    ],
    insights: {
      executions: 204, ok: 203, err: 1, running: 0,
      successRate: '99.5%', successOf: '203 of 204',
      errors: 1, errorsLog: '21 in local log', avg: '2.1 s',
      bars: [38, 48, 42, 70, 44, 40, 52, 46, 50, 44, 58, 48, 46, 52, 50, 46, 60, 48, 44, 56, 50, 62, 48, 52, 58, 50, 46, 80, 6, 22],
      errBar: 28, // index that is an error bar
      vol: [
        ['Email Assistant 4 - get many', 144, '100.0%'],
        ['Nightly Build (cron)', 48, '100.0%'],
        ['GLOBAL — Error Poller → Mission Control', 6, '100.0%'],
        ['Profile Scraper - HTTP', 4, '100.0%'],
        ['GLOBAL — Error Handler → Mission Control', 1, '100.0%'],
      ],
      errTable: [['Engagement Tracker', 1, 1]],
    },
    secrets: [
      ['$N8N_KEY_TEST', 'eyJh...z8Y'],
      ['$OPEN_ROUTER_KEY', 'sk-o...ce7'],
      ['$MISSION_CONTROL_KEY', 'mc_...a14'],
    ],
    workflows: [
      ['Email Assistant 4 - get many', 'active', '2m ago', 144, '100%'],
      ['Nightly Build (cron)', 'active', '6h ago', 48, '100%'],
      ['Engagement Tracker', 'active', 'just now', 31, '77%'],
      ['Lead Enrichment', 'active', '17h ago', 22, '82%'],
      ['Lead Scraper', 'active', '17h ago', 14, '86%'],
      ['Profile Scraper - HTTP', 'active', '3h ago', 4, '100%'],
      ['GLOBAL — Error Poller → Mission Control', 'active', '17h ago', 6, '50%'],
      ['Booking Bot (dev)', 'inactive', '17h ago', 1, '0%'],
      ['List Mail Folders (throwaway)', 'inactive', '17h ago', 1, '0%'],
      ['TestCase-Autofix', 'inactive', '17h ago', 2, '0%'],
    ],
    observe: {
      spans: 684,
      kpis: { executions: 175, perHr: '7.29/hr', errorRate: '0.6%', failed: '1 failed', p50: '294.7 ms', p95: '1391.5 ms', spend: '$0.3442' },
      sel: 3,
      runs: [
        { wf: 'Email Assistant 4 - get many', exec: 8407, spans: 3, ms: '159.39ms', ok: true },
        { wf: 'Nightly Build (cron)', exec: 8406, spans: 5, ms: '663.6ms', ok: true },
        { wf: 'Email Assistant 4 - get many', exec: 8405, spans: 3, ms: '255.15ms', ok: true },
        { wf: 'Email Assistant 4 - get many', exec: 8404, spans: 9, ms: '4328.95ms', cost: '$0.0081', ok: true,
          trace: { total: '4329.0 ms', cost: '$0.00809 est', spans: [
            { n: 'Email Assistant 4 - get many', s: 0, w: 100, ms: '4329.0ms' },
            { n: 'Schedule Trigger', in: 1, s: 0, w: 0.6, ms: '0.4ms' },
            { n: 'Get many messages', in: 1, s: 0.6, w: 5, ms: '211.1ms' },
            { n: 'Normalize', in: 1, s: 5.7, w: 0.6, ms: '10.0ms' },
            { n: 'AI Agent', in: 1, s: 6.3, w: 71, ms: '3072.4ms' },
            { n: 'Sonnet 4.6', in: 2, s: 28, w: 50, ms: '2161.3ms', cost: '$0.00809' },
            { n: 'Parse Triage', in: 1, s: 77.5, w: 0.6, ms: '10.6ms' },
            { n: 'Switch', in: 1, s: 78.2, w: 0.6, ms: '9.3ms' },
            { n: 'Move Job Noise', in: 1, s: 77.3, w: 22.7, ms: '982.6ms' },
          ] } },
        { wf: 'Email Assistant 4 - get many', exec: 8403, spans: 3, ms: '151.53ms', ok: true },
        { wf: 'Nightly Build (cron)', exec: 8402, spans: 5, ms: '636.2ms', ok: true },
        { wf: 'Engagement Tracker', exec: 8398, spans: 4, ms: '— failed', ok: false },
      ],
    },
  },

  prod: {
    name: 'Production',
    stats: {
      workflows: 142, active: 58, failureRate: '0.4%', errors24h: 4,
      executions: 1204, successPct: '99.6%', activePct: 41,
    },
    timeline: 'ssssssssssssssssssssesssssssssr',
    errors: [
      {
        name: 'Stripe Webhook Handler', msg: 'Webhook signature verification failed',
        count: 2, time: 'Jun 27, 03:12:40 PM', ago: '1h ago',
        ai: {
          conf: 'high',
          root: 'The incoming Stripe event failed <b>signature verification</b>. The signing secret configured on the node does not match the one for this webhook endpoint — usually a test secret used against a live endpoint (or vice versa) after a key rotation.',
          evidence: [
            'Both failures are signature errors, never reaching your business logic.',
            'Stripe computes the signature from the <b>endpoint-specific</b> secret (<code>whsec_…</code>).',
          ],
          fix: 'Align the signing secret:',
          steps: [
            'Copy the endpoint\'s <code>whsec_…</code> from the Stripe dashboard (Developers → Webhooks).',
            'Update <b>$STRIPE_WEBHOOK_SECRET</b> in Secrets and <b>Sync to n8n</b>.',
            'Confirm you are using the live vs test secret that matches the endpoint.',
          ],
        },
      },
      {
        name: 'Daily Digest (cron)', msg: 'ETIMEDOUT connecting to smtp.sendgrid.net:587',
        count: 1, time: 'Jun 27, 06:00:02 AM', ago: '10h ago',
        ai: {
          conf: 'med',
          root: 'A <b>network timeout</b> reaching the SMTP host on port 587. The connection never completed — DNS resolved but the TCP handshake or TLS upgrade stalled. Almost always transient or a firewall/egress issue, not a credential problem.',
          evidence: [
            'Single failure on a scheduled run; prior digests succeeded.',
            '<code>ETIMEDOUT</code> is a connection-level error, before auth.',
          ],
          fix: 'Make the send resilient:',
          steps: [
            'Enable <b>Retry On Fail</b> (2-3 attempts) so a one-off timeout self-heals.',
            'If recurring, verify outbound 587 is allowed from the host running n8n.',
          ],
        },
      },
      {
        name: 'Inventory Sync', msg: "Cannot read properties of undefined (reading 'sku') [line 14]",
        count: 1, time: 'Jun 26, 11:41:09 PM', ago: '16h ago',
        ai: {
          conf: 'high',
          root: 'A Code node on line 14 reads <code>.sku</code> off an item that is <b>undefined</b>. At least one input item is missing the expected object, so the property access throws.',
          evidence: [
            'Error pinpoints line 14 and the missing property <code>sku</code>.',
            'Single item triggered it — a malformed or partial record slipped through.',
          ],
          fix: 'Guard the access:',
          steps: ['Use optional chaining and a default, or filter out items without a product object first.'],
          code: "<span class=\"del\">- const sku = item.product.sku;</span>\n<span class=\"add\">+ const sku = item.product?.sku ?? null;</span>\n<span class=\"add\">+ if (!sku) continue;</span>",
        },
      },
    ],
    insights: {
      executions: 1204, ok: 1200, err: 4, running: 0,
      successRate: '99.6%', successOf: '1200 of 1204',
      errors: 4, errorsLog: '4 in local log', avg: '1.4 s',
      bars: [60, 72, 64, 80, 70, 66, 78, 74, 82, 70, 88, 76, 72, 84, 80, 74, 90, 78, 70, 86, 80, 92, 78, 84, 88, 80, 74, 96, 10, 40],
      errBar: 28,
      vol: [
        ['Order Fulfillment', 412, '100.0%'],
        ['Inventory Sync', 288, '99.7%'],
        ['Customer Onboarding', 196, '100.0%'],
        ['Daily Digest (cron)', 30, '96.7%'],
        ['Stripe Webhook Handler', 24, '91.7%'],
      ],
      errTable: [['Inventory Sync', 1, 288], ['Stripe Webhook Handler', 2, 24], ['Daily Digest (cron)', 1, 30]],
    },
    secrets: [
      ['$STRIPE_KEY', 'sk_l...9f2'],
      ['$STRIPE_WEBHOOK_SECRET', 'whsec_...c0'],
      ['$SENDGRID_KEY', 'SG.x...Q8'],
      ['$SHOPIFY_TOKEN', 'shpat_...11'],
    ],
    workflows: [
      ['Order Fulfillment', 'active', '1m ago', 412, '100%'],
      ['Inventory Sync', 'active', '4m ago', 288, '99.7%'],
      ['Customer Onboarding', 'active', '12m ago', 196, '100%'],
      ['Slack Alerts', 'active', '2m ago', 180, '100%'],
      ['Daily Digest (cron)', 'active', '10h ago', 30, '96.7%'],
      ['Stripe Webhook Handler', 'active', '1h ago', 24, '91.7%'],
      ['Weekly Report (cron)', 'inactive', '2d ago', 4, '100%'],
    ],
    observe: {
      spans: 5821,
      kpis: { executions: 1204, perHr: '50.2/hr', errorRate: '0.3%', failed: '4 failed', p50: '180.2 ms', p95: '904.0 ms', spend: '$1.284' },
      sel: 0,
      runs: [
        { wf: 'Order Fulfillment', exec: 24180, spans: 6, ms: '842.4ms', ok: true,
          trace: { total: '842.4 ms', cost: '', spans: [
            { n: 'Order Fulfillment', s: 0, w: 100, ms: '842.4ms' },
            { n: 'Webhook (new order)', in: 1, s: 0, w: 0.8, ms: '0.6ms' },
            { n: 'Validate payload', in: 1, s: 0.8, w: 6, ms: '49.1ms' },
            { n: 'Reserve inventory (Postgres)', in: 1, s: 7, w: 22, ms: '186.0ms' },
            { n: 'Create shipment (HTTP)', in: 1, s: 29, w: 58, ms: '488.7ms' },
            { n: 'Notify customer (email)', in: 1, s: 87, w: 13, ms: '110.0ms' },
          ] } },
        { wf: 'Inventory Sync', exec: 24179, spans: 4, ms: '311.2ms', ok: true },
        { wf: 'Customer Onboarding', exec: 24178, spans: 7, ms: '1204.5ms', ok: true },
        { wf: 'Slack Alerts', exec: 24177, spans: 3, ms: '96.0ms', ok: true },
        { wf: 'Inventory Sync', exec: 24176, spans: 4, ms: '— failed', ok: false },
        { wf: 'Order Fulfillment', exec: 24175, spans: 6, ms: '788.1ms', ok: true },
        { wf: 'Daily Digest (cron)', exec: 24090, spans: 5, ms: '— failed', ok: false },
      ],
    },
  },
};

// Shared (host-level, not per-instance)
const CONTAINERS = [
  { grp: 'AGD-FRESH2', running: '1/1', rows: [
    { name: 'agd-fresh2-dashboard-1', id: '7f280b36e69e', tag: 'dashboard', img: 'agd-fresh2-dashboard', ports: '3067→3000/tcp', up: 'Up 27 hours' },
  ] },
  { grp: 'STANDALONE', running: '1/1', rows: [
    { name: 'agd-n8n-1', id: '40cf0d788c0a', img: 'n8nio/n8n:latest', ports: '5678→5678/tcp', up: 'Up 27 hours' },
  ] },
  { grp: 'AGD-OTEL', running: '1/1', rows: [
    { name: 'agd-otel-dashboard-1', id: 'c6abe75efca2', tag: 'dashboard', img: 'agd-otel-dashboard', ports: '3066→3000/tcp', up: 'Up about an hour' },
  ] },
  { grp: 'AGD-SANDBOX-LOCAL', running: '2/2', rows: [
    { name: 'agd-sandbox-local-dashboard-1', id: '9c5ae0e1a1e3', tag: 'dashboard', img: 'agd-sandbox-local-dashboard', ports: '3009→3000/tcp', up: 'Up 28 hours' },
    { name: 'agd-sandbox-local-terminal-1', id: 'a8e831bec82a', tag: 'terminal', img: 'agd-sandbox-local-terminal', ports: '7681/tcp', up: 'Up 28 hours' },
  ] },
  { grp: 'AGENIUSDESK', running: '5/5', rows: [
    { name: 'ageniusdesk-dashboard-1', id: 'b9469e100c29', tag: 'dashboard', img: 'ageniusdesk-dashboard', ports: '3000→3000/tcp', up: 'Up 28 hours' },
    { name: 'ageniusdesk-terminal-1', id: '6857c7e863c3', tag: 'terminal', img: 'ageniusdesk-terminal', ports: '7681/tcp', up: 'Up 28 hours' },
    { name: 'ageniusdesk-vault-1', id: '54a95d24c5aa', tag: 'vault', img: 'ghcr.io/mfrostbutter/agent-vau…', ports: '14321/tcp · 14322/tcp', up: 'Up 28 hours (healthy)' },
    { name: 'ageniusdesk-youtube-transcribe-1', id: 'c3f367bc93f0', tag: 'youtube-transcribe', img: 'ageniusdesk-youtube-transcribe', ports: '8095→8095/tcp', up: 'Up 28 hours' },
    { name: 'ageniusdesk-redis-1', id: 'd11ab90c7711', tag: 'redis', img: 'redis:7-alpine', ports: '6379/tcp', up: 'Up 28 hours' },
  ] },
  { grp: 'AGENIUSJOBS', running: '1/1', rows: [
    { name: 'ageniusjobs-app-1', id: 'f0a1b2c3d4e5', tag: 'app', img: 'ageniusjobs-app', ports: '8094→8094/tcp', up: 'Up 28 hours' },
  ] },
];

const MODELS = [
  { area: 'Code Lab', desc: 'Powers the Code Lab assistant (Code Node + Workflow Builder).', provider: 'OpenRouter', model: 'Anthropic: Claude Sonnet 4', key: '$OPEN_ROUTER_KEY',
    instr: 'You are the n8n Agency Code Lab assistant. You help build automations for n8n.\n\nGeneral:\n- Be concise and practical. Prefer complete, working examples over fragments.\n- Assume the user is building inside n8n unless they say otherwise.\n\nWriting n8n Code-node code:\n- Read input with $input.all(), $input.first(), or $json; reference other nodes via $node["Name"].json.' },
  { area: 'Error Triage', desc: 'Powers the "Diagnose with AI" analysis on workflow errors.', provider: 'OpenRouter', model: 'Anthropic: Claude Sonnet 4', key: '$OPEN_ROUTER_KEY',
    instr: 'You are the n8n Agency error triage analyst. Given an n8n execution error, identify the root cause, cite the evidence, and propose a concrete fix.\n\n- Lead with the single most likely root cause.\n- Distinguish transient (retry) from deterministic (config/code) failures.\n- When the fix is code, show the minimal diff.' },
  { area: 'Lab Notes', desc: 'Powers the newsletter draft + fact-check agent.', provider: 'OpenAI', model: 'GPT-4.1', key: '$OPENAI_KEY',
    instr: 'You are the n8n Agency Lab Notes writer. Gather, fact-check, and draft a concise weekly automation newsletter. Maker voice, no hype, no em-dashes.' },
];

let CURRENT = 'test';
const inst = () => INSTANCES[CURRENT];

/* ── Helpers ───────────────────────────────────────────── */
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));

let toastTimer;
function ADToast(msg) {
  $('#toastMsg').textContent = msg;
  const t = $('#toast');
  t.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.remove('show'), 2200);
}
window.ADToast = ADToast;

/* ── Render: sidebar instances ─────────────────────────── */
function renderInstances() {
  const wrap = $('#instList');
  let html = '';
  Object.keys(INSTANCES).forEach((key) => {
    const active = key === CURRENT;
    html += `<button class="inst ${active ? 'active' : ''}" data-inst="${key}">
      <span class="dot on"></span>
      <span class="name">${INSTANCES[key].name}</span>
      <span class="open" data-open="${INSTANCES[key].name}">Open ↗</span>
    </button>`;
  });
  html += `<button class="inst-add" onclick="ADToast('Demo — connect another n8n instance')">+ Add</button>`;
  wrap.innerHTML = html;
}

/* ── Render: overview ──────────────────────────────────── */
function renderOverview() {
  const s = inst().stats;
  $('#ovStats').innerHTML = `
    <div class="stat"><div class="v">${s.workflows}</div><div class="l">Workflows</div><div class="s">${inst().name}</div></div>
    <div class="stat green"><div class="v">${s.active}</div><div class="l">Active</div><div class="s">${s.activePct}% of total</div></div>
    <div class="stat red"><div class="v">${s.failureRate}</div><div class="l">Failure Rate</div><div class="s bad">${s.errors24h} errors (24h)</div></div>
    <div class="stat amber"><div class="v">${s.executions}</div><div class="l">Executions</div><div class="s ok">${s.successPct} success</div></div>`;

  const map = { s: '', e: ' is-err', r: ' is-run', d: ' is-dim' };
  $('#ovTimeline').innerHTML = inst().timeline.split('').map((c) => `<span class="tl-sq${map[c] || ''}"></span>`).join('');

  $('#ovErrCount').textContent = s.errors24h;
  $('#ovErrors').innerHTML = inst().errors.slice(0, 5).map((e, i) => errorCard(e, i, true)).join('');

  $('#ovHealthTxt').textContent = `${s.active} active / ${s.workflows} total`;
  $('#ovHealthFill').style.width = s.activePct + '%';
}

/* ── Render: executions ────────────────────────────────── */
function renderExecutions() {
  const s = inst().stats;
  $('#exSub').textContent = `${s.errors24h} in last 24h · ${inst().errors.length} groups`;
  $('#exErrors').innerHTML = inst().errors.map((e, i) => errorCard(e, i, false)).join('');
  $('#navErrBadge').textContent = s.errors24h;
}

function errorCard(e, i, compact) {
  const right = compact
    ? `<span class="err-time">${e.ago}</span>`
    : `<span class="count">×${e.count}</span><span class="err-time">${e.time}</span>`;
  return `<div class="err" data-err="${i}">
    <div class="err-top">
      <span class="tag"><span class="dot"></span>${inst().name}</span>
      <span class="err-name">${e.name}</span>
      <span class="err-right">${right}</span>
    </div>
    <div class="err-msg"><b>N/A</b> · Error · ${e.msg}</div>
    <div class="err-cta"><span class="chev">▸</span> ${SPARK} Diagnose with AI</div>
    <div class="ai-mount"></div>
  </div>`;
}

function aiPanelHTML(ai) {
  let h = `<div class="ai">
    <div class="ai-head">${SPARK}<span class="title">AI root-cause analysis</span>
      <span class="model">Claude Sonnet 4 · OpenRouter</span>
      <span class="conf ${ai.conf}">${ai.conf === 'high' ? 'High confidence' : 'Medium confidence'}</span>
    </div>
    <div class="ai-body">
      <div class="ai-sec"><h4>Root cause</h4><p>${ai.root}</p></div>
      <div class="ai-sec"><h4>Evidence</h4><ul>${ai.evidence.map((x) => `<li>${x}</li>`).join('')}</ul></div>
      <div class="ai-sec"><h4>Suggested fix</h4><p>${ai.fix}</p>`;
  if (ai.steps) h += `<ul>${ai.steps.map((x) => `<li>${x}</li>`).join('')}</ul>`;
  if (ai.code) h += `<div class="code">${ai.code}</div>`;
  h += `</div>
      <div class="ai-actions">
        <button class="btn accent" onclick="ADToast('Demo — would open a fix PR / apply to the node')">Apply suggested fix</button>
        <button class="btn" data-screen="codelab" data-nav>Open in Code Lab</button>
        <button class="btn" onclick="ADToast('Analysis copied')">Copy</button>
      </div>
    </div></div>`;
  return h;
}

/* ── Render: code lab ──────────────────────────────────── */
function renderCodeLab() {
  $('#labCode').innerHTML =
    `<span class="c">// n8n Code Node</span>\n` +
    `<span class="c">// Access input with $input.all(), $input.first(), $json</span>\n` +
    `\n` +
    `<span class="k">return</span> $input.all();\n`;
}

const LAB_ANSWERS = {
  'Explain this code': {
    text: 'This is the default n8n Code node body. <code>$input.all()</code> returns every item passed in from the previous node as an array of <code>{ json, binary }</code> objects, and returning it unchanged makes this node a <b>pass-through</b> — useful as a placeholder before you add logic.',
  },
  'Fix bugs in this code': {
    text: 'No bugs here — it is valid, minimal, and will run. If the goal is to transform data, you currently do nothing with the items. Want me to add a mapping step?',
  },
  'Optimize this code': {
    text: 'There is nothing to optimize in a pass-through, but a common pattern is to reshape items in one pass:',
    code: '<span class="k">return</span> $input.all().map(i =&gt; ({\n  json: { id: i.json.id, name: i.json.name?.trim() }\n}));',
  },
  'Add error handling': {
    text: 'Wrap your logic and route bad items instead of throwing the whole batch:',
    code: '<span class="k">const</span> out = [];\n<span class="k">for</span> (<span class="k">const</span> i <span class="k">of</span> $input.all()) {\n  <span class="k">try</span> { out.push({ json: process(i.json) }); }\n  <span class="k">catch</span> (e) { out.push({ json: { error: e.message, src: i.json } }); }\n}\n<span class="k">return</span> out;',
  },
  'Fix n8n syntax': {
    text: 'The syntax is correct for a JavaScript Code node. Remember n8n expects you to return an <b>array of items</b> (each with a <code>json</code> key), which <code>$input.all()</code> already satisfies.',
  },
};

function labAsk(q) {
  const body = $('#asBody');
  // clear the intro on first ask
  if (body.querySelector('.as-intro')) body.innerHTML = '';
  body.insertAdjacentHTML('beforeend', `<div class="as-msg user">${q}</div>`);
  const id = 'm' + Date.now();
  body.insertAdjacentHTML('beforeend', `<div class="as-msg ai" id="${id}"><div class="ai-loading"><span class="spinner"></span> Thinking…</div></div>`);
  body.scrollTop = body.scrollHeight;
  setTimeout(() => {
    const a = LAB_ANSWERS[q] || { text: 'Good question. In the full app this calls your selected model with the editor contents as context and streams a reply. This demo ships a few canned answers — try the quick actions below (Explain, Fix Bugs, Optimize).' };
    let html = `<div class="who">${SPARK} AI Assistant</div><div>${a.text}</div>`;
    if (a.code) html += `<div class="code">${a.code}</div>`;
    $('#' + id).innerHTML = html;
    body.scrollTop = body.scrollHeight;
  }, 850);
}

/* ── Builders (Workflow / Prompt) ──────────────────────── */
const WF_JSON = `<span class="c">// new-lead-router.json</span>
{
  <span class="s">"name"</span>: <span class="s">"New Lead Router"</span>,
  <span class="s">"nodes"</span>: [
    { <span class="s">"name"</span>: <span class="s">"Webhook"</span>, <span class="s">"type"</span>: <span class="s">"n8n-nodes-base.webhook"</span>, <span class="s">"parameters"</span>: { <span class="s">"path"</span>: <span class="s">"new-lead"</span> } },
    { <span class="s">"name"</span>: <span class="s">"Enrich"</span>, <span class="s">"type"</span>: <span class="s">"n8n-nodes-base.httpRequest"</span> },
    { <span class="s">"name"</span>: <span class="s">"Score"</span>, <span class="s">"type"</span>: <span class="s">"@n8n/n8n-nodes-langchain.agent"</span> },
    { <span class="s">"name"</span>: <span class="s">"IF score &gt; 80"</span>, <span class="s">"type"</span>: <span class="s">"n8n-nodes-base.if"</span> },
    { <span class="s">"name"</span>: <span class="s">"Slack"</span>, <span class="s">"type"</span>: <span class="s">"n8n-nodes-base.slack"</span> },
    { <span class="s">"name"</span>: <span class="s">"HubSpot"</span>, <span class="s">"type"</span>: <span class="s">"n8n-nodes-base.hubspot"</span> }
  ],
  <span class="s">"connections"</span>: { <span class="c">/* Webhook -&gt; Enrich -&gt; Score -&gt; IF -&gt; [Slack, HubSpot] */</span> }
}`;

function openBuilder(kind) {
  $('#modal').removeAttribute('hidden');
  if (kind === 'workflow') {
    $('#modalTitle').textContent = 'Workflow Builder';
    $('#modalSub').textContent = 'Describe a workflow in plain English. n8n Agency drafts importable n8n JSON you can push straight to an instance.';
    $('#modalBody').innerHTML =
      `<div class="fld"><label>What should this workflow do?</label>
        <textarea class="tarea" id="wbInput">When a webhook receives a new lead, enrich it with Clearbit, score it with AI, and if the score is above 80 post it to Slack and add it to the CRM.</textarea></div>
      <button class="btn accent" id="wbGen">${SPARK} Generate workflow</button>
      <div class="builder-out" id="wbOut"></div>`;
  } else {
    $('#modalTitle').textContent = 'Prompt Builder';
    $('#modalSub').textContent = 'Compose a structured system prompt for any AI node, then drop it into the Code Lab assistant.';
    $('#modalBody').innerHTML =
      `<div class="fld"><label>Role</label><input class="tarea" style="min-height:auto" id="pbRole" value="n8n automation assistant" /></div>
      <div class="fld"><label>Task</label><textarea class="tarea" id="pbTask">Read incoming support emails, classify urgency, and draft a reply.</textarea></div>
      <div class="model-grid">
        <div class="fld"><label>Tone</label><select class="select" id="pbTone"><option>Concise, professional</option><option>Friendly</option><option>Formal</option></select></div>
        <div class="fld"><label>Output format</label><select class="select" id="pbFmt"><option>JSON</option><option>Plain text</option><option>Markdown</option></select></div>
      </div>
      <button class="btn accent" id="pbGen">${SPARK} Build prompt</button>
      <div class="builder-out" id="pbOut"></div>`;
  }
}
window.openBuilder = openBuilder;

function closeModal() { $('#modal').setAttribute('hidden', ''); }

function genWorkflow() {
  const out = $('#wbOut');
  out.innerHTML = `<div class="ai-loading"><span class="spinner"></span> Designing workflow…</div>`;
  setTimeout(() => {
    out.innerHTML =
      `<div class="lead">Generated a 6-node workflow:</div>
      <div class="node-chips">
        <span class="node-chip"><span class="dot"></span>Webhook</span><span class="node-arrow">→</span>
        <span class="node-chip"><span class="dot"></span>Enrich (Clearbit)</span><span class="node-arrow">→</span>
        <span class="node-chip"><span class="dot"></span>Score (AI Agent)</span><span class="node-arrow">→</span>
        <span class="node-chip"><span class="dot"></span>IF score &gt; 80</span><span class="node-arrow">→</span>
        <span class="node-chip"><span class="dot"></span>Slack</span>
        <span class="node-chip"><span class="dot"></span>HubSpot</span>
      </div>
      <div class="code">${WF_JSON}</div>
      <div class="ai-actions">
        <button class="btn accent" onclick="ADToast('Demo — would import this workflow into the active n8n instance')">Import to n8n</button>
        <button class="btn" onclick="ADToast('Workflow JSON copied')">Copy JSON</button>
      </div>`;
  }, 950);
}

function genPrompt() {
  const out = $('#pbOut');
  const role = ($('#pbRole').value || 'assistant').trim();
  const task = ($('#pbTask').value || '').trim();
  const tone = $('#pbTone').value;
  const fmt = $('#pbFmt').value;
  out.innerHTML = `<div class="ai-loading"><span class="spinner"></span> Composing prompt…</div>`;
  setTimeout(() => {
    const prompt = `You are a ${role}.\n\nTask:\n${task}\n\nGuidelines:\n- Tone: ${tone.toLowerCase()}.\n- Think step by step before you answer.\n- If information is missing, state your assumption instead of guessing silently.\n- Never invent data; only use what the input provides.\n\nReturn your answer as ${fmt}.`;
    out.innerHTML =
      `<div class="lead">Assembled prompt:</div>
      <div class="code">${prompt.replace(/&/g, '&amp;').replace(/</g, '&lt;')}</div>
      <div class="ai-actions">
        <button class="btn accent" onclick="ADToast('Prompt copied to clipboard')">Copy prompt</button>
        <button class="btn" onclick="ADToast('Demo — would load this into the Code Lab assistant')">Use in Code Lab</button>
      </div>`;
  }, 850);
}

/* Send to n8n — push the Code Lab node as a new workflow, then show it land. */
function sendToN8n() {
  const n = inst();
  n._sent = (n._sent || 0) + 1;
  n.workflows.unshift(['Code Lab draft ' + n._sent, 'inactive', 'just now', 0, '—']);
  n.stats.workflows += 1;
  renderWorkflows();
  renderOverview();
  renderInstancesScreen();
  go('workflows');
  ADToast('Sent to n8n — added to Workflows (inactive)');
  const firstRow = document.querySelector('#wfTable tr');
  if (firstRow) {
    firstRow.classList.remove('flash');
    void firstRow.offsetWidth; // restart the animation
    firstRow.classList.add('flash');
  }
}
window.sendToN8n = sendToN8n;

/* ── Render: secrets ───────────────────────────────────── */
const COPY_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>';

function renderSecrets() {
  $('#secList').innerHTML = inst().secrets.map(([name, val]) => `
    <div class="sec-row">
      <span class="sec-name">${name}</span>
      <span class="sec-val">${val}</span>
      <button class="copy" data-copy="${name}">${COPY_ICON} Copy</button>
      <button class="sync" onclick="ADToast('Demo — would push ${name} to the n8n credential store')">Sync to n8n</button>
      <button class="btn ghost-accent" style="padding:5px 11px" onclick="ADToast('Demo — secrets are read-only here')">Remove</button>
    </div>`).join('');
}

/* ── Render: insights ──────────────────────────────────── */
function renderInsights() {
  const n = inst().insights;
  $('#inKpis').innerHTML = `
    <div class="kpi"><div class="l">Executions</div><div class="v">${n.executions}</div><div class="s">${n.ok} ok · ${n.err} err · ${n.running} running</div></div>
    <div class="kpi"><div class="l">Success Rate</div><div class="v green">${n.successRate}</div><div class="s">${n.successOf}</div></div>
    <div class="kpi"><div class="l">Errors</div><div class="v accent">${n.errors}</div><div class="s">${n.errorsLog}</div></div>
    <div class="kpi"><div class="l">Avg Duration</div><div class="v">${n.avg}</div><div class="s">measured per execution</div></div>`;

  const max = Math.max(...n.bars);
  $('#inBars').innerHTML = n.bars.map((h, i) => {
    const isErr = i === n.errBar;
    const pct = isErr ? 6 : Math.round((h / max) * 100);
    return `<div class="b${isErr ? ' err' : ''}" style="height:${pct}%"></div>`;
  }).join('');

  $('#inVol').innerHTML = n.vol.map(([wf, runs, ok]) =>
    `<tr><td><span class="wf">${wf}</span><span class="traces">traces</span></td><td class="r num">${runs}</td><td class="r ok">${ok}</td></tr>`).join('');
  $('#inErr').innerHTML = n.errTable.length
    ? n.errTable.map(([wf, er, of]) => `<tr><td><span class="wf">${wf}</span><span class="traces">traces</span></td><td class="r num er">${er}</td><td class="r">${of}</td></tr>`).join('')
    : `<tr><td colspan="3" style="color:var(--dim);padding:18px 0;">No execution errors in range.</td></tr>`;
}

/* ── Render: workflows ─────────────────────────────────── */
function renderWorkflows() {
  const wf = inst().workflows;
  $('#wfSub').textContent = `${wf.length} workflows · ${wf.filter((w) => w[1] === 'active').length} active`;
  $('#wfTable').innerHTML = wf.map(([name, status, last, runs, succ]) => {
    const pct = parseInt(succ, 10);
    const cls = pct >= 100 ? 'ok' : (pct < 60 ? 'er' : '');
    return `<tr>
      <td><span class="wf">${name}</span></td>
      <td><span class="spill ${status === 'active' ? 'on' : 'off'}"><span class="d"></span>${status}</span></td>
      <td class="r lastrun">${last}</td>
      <td class="r num">${runs}</td>
      <td class="r ${cls}">${succ}</td>
    </tr>`;
  }).join('');
}

/* ── Render: observe ───────────────────────────────────── */
function synthTrace(r) {
  const pool = ['Trigger', 'Fetch data', 'Transform', 'HTTP Request', 'Filter', 'Set fields', 'Respond'];
  const n = Math.max(2, r.spans);
  const cleanMs = r.ms.replace(' failed', '');
  const spans = [{ n: r.wf, s: 0, w: 100, ms: cleanMs }];
  const seg = 92 / (n - 1);
  for (let k = 1; k < n; k++) {
    const w = Math.min(seg - 2, Math.max(3, seg * (0.5 + ((k * 37) % 50) / 100)));
    spans.push({ n: pool[(k - 1) % pool.length], in: 1, s: 2 + seg * (k - 1), w: w, ms: '—' });
  }
  return { total: cleanMs, cost: '', spans: spans };
}

function renderObserve() {
  const o = inst().observe;
  $('#obsSpans').textContent = o.spans.toLocaleString() + ' spans';
  const k = o.kpis;
  $('#obsKpis').innerHTML = `
    <div class="kpi"><div class="l">Executions (24h)</div><div class="v">${k.executions}</div><div class="s">${k.perHr}</div></div>
    <div class="kpi"><div class="l">Error rate</div><div class="v accent">${k.errorRate}</div><div class="s">${k.failed}</div></div>
    <div class="kpi"><div class="l">P50 latency</div><div class="v">${k.p50}</div><div class="s">median run</div></div>
    <div class="kpi"><div class="l">P95 latency</div><div class="v">${k.p95}</div><div class="s">slow tail</div></div>
    <div class="kpi"><div class="l">Spend (24h)</div><div class="v">${k.spend}</div><div class="s">LLM cost (est)</div></div>`;
  $('#obsRuns').innerHTML = o.runs.map((r, i) => `
    <div class="obs-run ${i === o.sel ? 'sel' : ''}" data-obsrun="${i}">
      <div class="top"><span class="wf">${r.wf}</span><span class="ok ${r.ok ? '' : 'bad'}">${r.ok ? 'OK' : 'ERR'}</span></div>
      <div class="meta"><span>exec ${r.exec} · ${r.spans} spans</span><span>${r.ms}${r.cost ? ' · <span class="cost">' + r.cost + '</span>' : ''}</span></div>
    </div>`).join('');
  renderTrace();
}

function renderTrace() {
  const o = inst().observe;
  const r = o.runs[o.sel];
  const t = r.trace || synthTrace(r);
  $('#obsTrace').innerHTML = `
    <div class="trace-head">
      <span class="ttl">${r.wf} · exec ${r.exec}</span>
      <span class="total">${t.spans.length} spans · ${t.total}${t.cost ? ' · <span class="cost">' + t.cost + '</span>' : ''}</span>
    </div>
    ${t.spans.map((sp) => `
      <div class="span-row">
        <span class="nm ${sp.in ? 'in' : ''}"${sp.in === 2 ? ' style="padding-left:34px"' : ''}>${sp.n}</span>
        <span class="span-track"><span class="span-fill ${sp.in ? 'in' : ''}" style="left:${sp.s}%;width:${sp.w}%"></span></span>
        <span class="ms">${sp.ms}${sp.cost ? '<span class="cost">' + sp.cost + '</span>' : ''}</span>
      </div>`).join('')}`;
}

/* ── Render: containers ────────────────────────────────── */
let CTR_FILTER = 'all';
const CTR_ICONS =
  '<button title="Stop"><svg viewBox="0 0 24 24" fill="currentColor"><rect x="6" y="6" width="12" height="12" rx="2"/></svg></button>' +
  '<button title="Restart"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><path d="M3 3v5h5"/></svg></button>' +
  '<button title="Open"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/></svg></button>' +
  '<button title="Logs"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="8" y1="13" x2="16" y2="13"/></svg></button>' +
  '<button title="More"><svg viewBox="0 0 24 24" fill="currentColor"><circle cx="5" cy="12" r="1.6"/><circle cx="12" cy="12" r="1.6"/><circle cx="19" cy="12" r="1.6"/></svg></button>';

function renderContainers() {
  const total = CONTAINERS.reduce((a, g) => a + g.rows.length, 0);
  $('#ctrSub').innerHTML = `<b style="color:var(--green)">${total} running</b> · 0 stopped · 34 images · Docker 29.5.3`;
  const tabs = [['all', 'All'], ['running', 'Running']].concat(
    CONTAINERS.map((g) => [g.grp, g.grp.toLowerCase() + ' (' + g.running + ')']));
  $('#ctrTabs').innerHTML = tabs.map(([key, label]) =>
    `<button class="ctr-tab ${key === CTR_FILTER ? 'on' : ''}" data-ctr="${key}">${label}</button>`).join('');
  const groups = (CTR_FILTER === 'all' || CTR_FILTER === 'running') ? CONTAINERS : CONTAINERS.filter((g) => g.grp === CTR_FILTER);
  let html = '';
  groups.forEach((g) => {
    html += `<tr class="grp"><td colspan="5">${g.grp}<span class="n">${g.running} running</span></td></tr>`;
    g.rows.forEach((c) => {
      html += `<tr>
        <td><div class="cn"><span class="cdot"></span><div>${c.tag ? '<span class="ctag">' + c.tag + '</span> ' : ''}<span class="cname">${c.name}</span><div class="cid">${c.id}</div></div></div></td>
        <td class="cimg">${c.img}</td>
        <td class="cports">${c.ports}</td>
        <td class="cup">${c.up}</td>
        <td><div class="acts">${CTR_ICONS}</div></td>
      </tr>`;
    });
  });
  $('#ctrTable').innerHTML = html;
}

/* ── Render: models ────────────────────────────────────── */
const PROVIDERS = ['OpenRouter', 'OpenAI', 'Anthropic', 'Perplexity', 'DeepSeek', 'Mistral', 'Local (Ollama)'];
const MODEL_LIST = ['Anthropic: Claude Sonnet 4', 'Anthropic: Claude Opus 4.8', 'OpenAI: GPT-4.1', 'OpenAI: GPT-4o', 'DeepSeek: V3', 'Perplexity: Sonar', 'Mistral: Large'];
function opts(list, sel) {
  const l = list.indexOf(sel) >= 0 ? list : [sel].concat(list);
  return l.map((o) => `<option ${o === sel ? 'selected' : ''}>${o}</option>`).join('');
}
function renderModels() {
  $('#modelAreas').innerHTML = MODELS.map((m) => `
    <div class="model-area card">
      <div class="card-head"><h2>${m.area}</h2></div>
      <div class="desc">${m.desc}</div>
      <div class="model-grid">
        <div class="fld"><label>Provider</label><select class="select">${opts(PROVIDERS, m.provider)}</select></div>
        <div class="fld"><label>Model</label><select class="select">${opts(MODEL_LIST, m.model)}</select></div>
      </div>
      <div class="fld"><label>API key</label><select class="select"><option>Use provider default key</option><option>Custom key…</option></select>
        <div class="found">✓ key found in Secrets (<code>${m.key}</code>)</div></div>
      <div class="fld" style="margin-top:14px"><label>Instructions</label><textarea class="ta">${m.instr}</textarea></div>
      <div class="model-actions"><button class="btn accent" onclick="ADToast('Demo — ${m.area} model settings would be saved')">Save</button><button class="reset" onclick="ADToast('Reset to default (demo)')">Reset to default</button></div>
    </div>`).join('');
}

/* ── Render: instances screen ──────────────────────────── */
function renderInstancesScreen() {
  const urls = { test: 'test.n8n.local', prod: 'n8n.acme.io' };
  $('#instTable').innerHTML = Object.keys(INSTANCES).map((key) => {
    const it = INSTANCES[key], s = it.stats, active = key === CURRENT;
    return `<tr>
      <td><span style="font-weight:600">${it.name}</span>${active ? ' <span class="spill on" style="margin-left:8px"><span class="d"></span>active</span>' : ''}</td>
      <td><span class="spill on"><span class="d"></span>connected</span></td>
      <td class="r num">${s.workflows}</td>
      <td class="r ok">${s.active}</td>
      <td class="r">${s.failureRate}</td>
      <td class="r" style="font-family:var(--mono);color:var(--text-2)">${urls[key] || ''}</td>
    </tr>`;
  }).join('');
}

/* ── Render everything ─────────────────────────────────── */
function renderAll() {
  renderInstances();
  renderOverview();
  renderExecutions();
  renderWorkflows();
  renderObserve();
  renderContainers();
  renderModels();
  renderInstancesScreen();
  renderCodeLab();
  renderSecrets();
  renderInsights();
}

/* ── Navigation ────────────────────────────────────────── */
function setActiveNav(screen, title) {
  $$('.nav-item').forEach((n) => {
    const match = n.dataset.screen === screen && (screen !== 'placeholder' || n.dataset.title === title);
    n.classList.toggle('active', match);
  });
}

function go(screen, title) {
  $$('.screen').forEach((s) => s.classList.remove('active'));
  $('#screen-' + screen).classList.add('active');
  if (screen === 'placeholder') {
    $('#phTitle').textContent = title || 'This view';
    $('#phText').textContent = `"${title}" is part of the full n8n Agency app. This demo highlights the Overview, Executions with AI diagnosis, Code Lab, Secrets, and Insights screens.`;
  }
  setActiveNav(screen, title);
  $('#main').scrollTop = 0;
  $('#sidebar').classList.remove('show');
}

/* ── Events ────────────────────────────────────────────── */
document.addEventListener('click', (ev) => {
  const t = ev.target;

  // nav (sidebar items + in-content links carrying data-screen)
  const nav = t.closest('[data-screen]');
  if (nav && !t.closest('[data-open]')) {
    ev.preventDefault();
    go(nav.dataset.screen, nav.dataset.title);
    return;
  }

  // instance switch
  const openBtn = t.closest('[data-open]');
  if (openBtn) {
    ev.stopPropagation();
    ADToast(`Demo — would open the ${openBtn.dataset.open} n8n editor in a new tab`);
    return;
  }
  const instBtn = t.closest('[data-inst]');
  if (instBtn) {
    if (CURRENT !== instBtn.dataset.inst) {
      CURRENT = instBtn.dataset.inst;
      renderAll();
      ADToast(`Switched to ${inst().name}`);
    }
    return;
  }

  // error card → AI diagnosis
  const err = t.closest('[data-err]');
  if (err && !t.closest('.ai') && !t.closest('[data-screen]')) {
    const mount = err.querySelector('.ai-mount');
    const open = err.classList.toggle('open');
    if (!open) { mount.innerHTML = ''; return; }
    const data = inst().errors[+err.dataset.err];
    mount.innerHTML = `<div class="ai"><div class="ai-body"><div class="ai-loading"><span class="spinner"></span> Analyzing execution logs…</div></div></div>`;
    setTimeout(() => { if (err.classList.contains('open')) mount.innerHTML = aiPanelHTML(data.ai); }, 950);
    return;
  }

  // secrets copy
  const copy = t.closest('[data-copy]');
  if (copy) { ADToast(`${copy.dataset.copy} copied to clipboard`); return; }

  // code lab quick action
  const q = t.closest('#asQuick button');
  if (q) { labAsk(q.dataset.q); return; }

  // observe: select a run -> show its trace
  const obsRun = t.closest('[data-obsrun]');
  if (obsRun) { inst().observe.sel = +obsRun.dataset.obsrun; renderObserve(); return; }

  // containers: filter tabs + read-only action buttons
  const ctrTab = t.closest('[data-ctr]');
  if (ctrTab) { CTR_FILTER = ctrTab.dataset.ctr; renderContainers(); return; }
  if (t.closest('.ctable .acts button')) { ADToast('Demo — container controls are read-only'); return; }

  // builder modal: close (X or backdrop) + generate
  if (t.id === 'modalClose' || t === $('#modal')) { closeModal(); return; }
  if (t.closest('#wbGen')) { genWorkflow(); return; }
  if (t.closest('#pbGen')) { genPrompt(); return; }
});

// close modal on Escape
document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeModal(); });

// code lab ask
$('#asAsk').addEventListener('click', () => {
  const v = $('#asInput').value.trim();
  if (!v) return;
  labAsk(v);
  $('#asInput').value = '';
});
$('#asInput').addEventListener('keydown', (e) => { if (e.key === 'Enter') $('#asAsk').click(); });

// code lab copy
$('#labCopy').addEventListener('click', () => ADToast('Code copied to clipboard'));

// secrets save
$('#secSave').addEventListener('click', () => {
  const name = $('#secName').value.trim();
  if (!name) { ADToast('Enter a secret name first'); return; }
  ADToast(`Demo — "${name.startsWith('$') ? name : '$' + name}" would be encrypted and stored`);
  $('#secName').value = ''; $('#secVal').value = '';
});

// mobile menu
$('#menuBtn').addEventListener('click', () => $('#sidebar').classList.toggle('show'));

// boot
renderAll();
