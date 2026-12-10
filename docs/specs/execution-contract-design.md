---
id: execution-contract-design
status: draft
created: 2026-04-26
updated: 2026-04-26
sprint: S2 / harness-v1
owner: agd-architect
inputs:
  - docs/specs/harness-architecture.md §2, §3
  - docs/specs/agent-vault-implementation.md §5, §11
  - docs/specs/d1-agent-resource-bindings.md
  - docs/specs/c3-baseline-instructions.md
hands_off_to: agd-builder (Sonnet pass tomorrow)
---

# Execution Contract — Design Note

This is the spec Sonnet executes against tomorrow. **No Python in this file.** It resolves the ambiguities the harness spec left open, names enforcement surfaces against existing call sites, and ends with an Open Questions section for the maintainer.

The contract is the per-run object that turns "agent runs" from open-ended into bounded. It merges what C4 (guardrails) and D1 (bindings) split: D1 declares the **eligible** set on the agent definition; the contract declares the **runtime subset** for *this* invocation.

---

## 1. Dataclass shape

Lives at `backend/modules/execution_contracts/contracts.py` (new module). Pydantic `BaseModel`, not `@dataclass` — every neighboring spec (D1 schema, C3 schema, F-spec secret_refs) uses Pydantic, the validators below need it, and `model_dump()` / `model_validate()` are how the contract round-trips through the workflow loader and the resolve endpoint.

| Field | Type | Default | Validator |
|---|---|---|---|
| `run_id` | `str` | required | UUID4 hex; `^[a-f0-9]{32}$` |
| `agent_slug` | `str` | required | matches `^[a-z][a-z0-9_]{0,63}$` (D1 alias rule, widened to 64) |
| `required_outputs` | `list[str]` | `[]` | each is a relative path under `artifact_dir`; reject `..`, absolute, drive letters |
| `output_schema` | `dict \| None` | `None` | if set, must be valid JSON Schema (draft-07); validated with `jsonschema.Draft7Validator.check_schema` |
| `max_tokens` | `int` | `DEFAULT_MAX_TOKENS` (100_000) | `> 0`, `<= 2_000_000` (sanity cap) |
| `max_tool_calls` | `int` | `DEFAULT_MAX_TOOL_CALLS` (50) | `> 0`, `<= 1000`. *(`# v2: consider per-tool weights when D6 surfaces cost-per-tool data`)* |
| `max_wall_clock_seconds` | `int` | `DEFAULT_MAX_WALL_CLOCK` (1800) | `>= 5`, `<= 7200` (2h hard cap; longer runs split into phases) |
| `allowed_mcps` | `list[str]` | `[]` | each is a registered MCP slug; subset of agent's D1 `bindings.mcps[].alias`. **Empty list = deny all.** Runner default constructor populates with eligible set. |
| `allowed_containers` | `list[str]` | `[]` | each is a D1 container alias. **Empty list = deny all.** |
| `allowed_knowledge_sources` | `list[str]` | `[]` | each is a D1 knowledge alias. **Empty list = deny all.** |
| `allowed_secrets` | `list[str]` | `[]` | each is a D1 secret alias; subset of agent's `bindings.secrets[].alias`. **Empty list = deny all.** |
| `completion_conditions` | `list[str]` | `[]` | natural language; max 20 entries; max 500 chars each |
| `require_evaluator_sign_off` | `bool` | `False` | — |
| `artifact_dir` | `Path` | derived | `data/agent-runs/{YYYY-MM-DD}/{run_id}/` if not provided; runner creates with `mode=0o700` |
| `tenant_id` | `str` | required (no default) | C1 hook; threaded into Vault grant + knowledge fan-out (D1 §12). Inheritance: session → caller-supplied → `ContractError` if neither. See §6. |
| `agent_definition_hash` | `str` | required | sha256 of the agent's D1 trio (see §8). Stamped by runner pre-spawn; D6 replay uses it to detect "agent definition changed since this run." |

### Module-level default constants

`backend/modules/execution_contracts/contracts.py` exports `DEFAULT_MAX_TOKENS`, `DEFAULT_MAX_TOOL_CALLS`, `DEFAULT_MAX_WALL_CLOCK` as named module-level values. The class-level defaults reference these names rather than embedding the literals. C1 (and license-tier wiring) overrides by **monkey-patching the module attribute** at startup, not by rewriting the constructor. The module docstring documents this pattern explicitly:

> Override pattern for C1 / license tiers: import `backend.modules.execution_contracts.contracts as _c` and reassign `_c.DEFAULT_MAX_TOKENS = 50_000` (etc.) during FastAPI lifespan. The constants are read at construction time, so changes apply to every contract built after the patch. Do not rewrite `ExecutionContract.__init__`.

The class also carries a `# C1: replace with tenant_default_contract()` comment above the constructor as a typed seam — when C1 ships per-tenant defaults, the constructor body delegates to a tenant-resolved factory rather than reading the module constants.

### Cross-field validators

- `allowed_*` lists must be a **subset** of the resolved agent's D1 bindings. The contract constructor takes an `AgentDefinition` (per D1 §11.2) and rejects with `ContractError` on any alias not in the eligible set. This is the "C4 is policy, contract is per-run instance" line from harness §2 made executable.
- If `require_evaluator_sign_off=True`, `completion_conditions` must be non-empty (otherwise the evaluator has nothing to grade).
- `output_schema` requires at least one entry in `required_outputs` (else there's no file to validate against).

### Resolved view

`ExecutionContract.resolved` is a computed `@property` returning the D1 `ResolvedBindings`-shape narrowed to the contract's allow-lists. It is what the runner hands to the Pydantic AI `Deps` builder (D1 §4.3). Nothing in the contract holds plaintext — `allowed_secrets` are alias strings; values reach the agent only through Vault egress (Vault §5b).

---

## 2. Budget enforcement

**Decision: enforcement lives in `AgentRunner.run()` (`backend/modules/agents/pydantic_runner.py`), not in a `httpx` wrapper or a Pydantic AI middleware.**

Why this site:

- The runner is already the single chokepoint that wraps `agent.run()` (current code at `pydantic_runner.py:60-63`). Every Pydantic agent path goes through it. It already extracts `result.usage()` (line 72) and creates step records per tool call. We're adding hard limits to the same loop, not building parallel infrastructure.
- A `httpx` wrapper would catch model HTTP calls but miss the wall-clock and tool-call dimensions, and would have to be re-mounted per provider SDK (Anthropic, OpenAI, Ollama). The runner sees all three uniformly.
- A Pydantic AI middleware (`@agent.tool` decorator chain or `result_validator`) would only fire on tool boundaries, not on token-stream chunks; we'd lose the ability to kill mid-response on `max_tokens` breach. It also couples enforcement to a specific Pydantic AI version, which we've already had to paper over once (`result.output` vs `result.data`, runner line 75).

### How each limit is enforced

| Limit | Mechanism | Hard-kill granularity |
|---|---|---|
| `max_tokens` | Pydantic AI's built-in `UsageLimits(total_tokens=...)` passed to `agent.run(usage_limits=...)`. Pydantic AI raises `UsageLimitExceeded` when the count crosses the threshold; runner catches and records `status='failed', error='budget_tokens'`. | At next chunk / next tool call (Pydantic AI's check granularity). Acceptable — within ~1–2k tokens of cap. |
| `max_tool_calls` | Pydantic AI's `UsageLimits(request_limit=...)`. Each model request increments. | At tool-call boundary. |
| `max_wall_clock_seconds` | `asyncio.wait_for(agent.run(...), timeout=contract.max_wall_clock_seconds)`. On timeout, runner cancels the task, records `status='failed', error='budget_wall_clock'`, then revokes the Vault grant (so any in-flight egress 403s on retry). | Immediate task cancellation; in-flight HTTP calls are cancelled by `httpx` on `CancelledError`. |

### Where the counts come from

The runner already extracts a `usage` dict at line 72 (`_extract_usage`). We extend the post-run path to write a final `trace.jsonl` line with the totals (harness §3 standard artifact layout). `UsageLimitExceeded` carries the breach metadata; it goes into the failed-run record's `error` JSON.

### Non-negotiable: limits are pre-flight checked

Before calling `agent.run()`, the runner asserts `contract.max_tokens >= some_floor` (e.g. 1000) and `contract.max_wall_clock_seconds >= 5`. A contract with `max_tokens=10` that crashes Pydantic AI on the first request is a footgun; the validator at construction time (§1) is the canonical guard, but a runner-level re-check protects against contracts that bypass the constructor (e.g. loaded raw from a workflow JSON).

---

## 3. `allowed_secrets` → Vault scope token

Direct citation of `agent-vault-implementation.md` §5d: the Vault container thinks in **services** (`anthropic`, `openai`, `qdrant`); the contract thinks in **D1 secret aliases** (`anthropic_api_key`, `openai_api_key`). The translation table lives at `backend/modules/vault/service_map.py` (Vault spec §5d). The runner's pre-spawn flow:

1. Read `contract.allowed_secrets` (list of D1 aliases).
2. Map each alias → Vault service via `SECRET_TO_SERVICE`. Unknown alias → `ContractError` (fail-closed, do not mint a partial token).
3. Call `vault_client.mint_scope_token(agent_id=contract.run_id, allowed_services=[...], ttl_seconds=contract.max_wall_clock_seconds + 60)` (Vault §5a).
4. Inject `AGD_SCOPE_TOKEN`, `HTTP_PROXY`, `HTTPS_PROXY`, `AGD_AGENT_ID`, `AGD_ARTIFACT_DIR` into the subprocess env. **Construct from scratch** — no `os.environ.copy()` (Vault §5a).

The grant TTL is `max_wall_clock + 60s`. The +60 is so the runner has a clean window to revoke after timeout-kill before the token would naturally expire. On clean completion, the runner calls `DELETE /v1/grants/{token}` so leaked tokens cannot be replayed (Vault §5c notes tokens are stateless, but Vault holds a small revocation list).

D1 §4.2 specs a richer `mint_grant` shape with per-alias scope hints. The contract's `allowed_secrets` is alias-only — scope hints come from the D1 `SecretBinding.scope` field on the agent definition, which the runner reads when constructing the mint payload. The contract narrows; D1 supplies metadata.

---

## 4. `allowed_mcps` / `allowed_containers` / `allowed_knowledge_sources`

**Decision: reuse the D1 resolver, do not replace it.**

D1 §4 already specs the three-phase resolver (validate → mint grant → inject as Pydantic AI `Deps`). It returns a `ResolvedBindings` dict (D1 §4.1) keyed by category. The contract's job is to filter that dict before it reaches `Deps`.

### The narrowing step

`backend/modules/assistant/bindings/resolver.py` gains an optional `contract: ExecutionContract | None` argument. When present, after Phase 1 returns the eligible bindings, the resolver:

1. Drops any `databases[]`, `containers[]`, `mcps[]`, `knowledge[]` entry whose alias is not in the corresponding `contract.allowed_*` list.
2. Records the dropped aliases on the run record (`agent_runs.contract_filtered_aliases`) for D6 observability.
3. Hands the narrowed dict to Phase 3 (Pydantic AI `Deps` builder).

When `contract=None`, the resolver behaves as it does today (D1 v1 backwards-compat path per Q5).

### Why narrow, not replace

Replacing D1 would mean rebuilding container-handle verb enforcement (D1 §7.2), the read-only DSN logic (D1 §7.3), the MCP tool-list filtering (D1 §4.3.3), and the knowledge fan-out (D1 §4.3.4). Every one of those is already specced and stub-shipped. The contract is a *narrower allow-list over* the eligible set — composition, not replacement.

### Container verbs at the contract layer

D1's `ContainerBinding.allow` is a *verb* allow-list (`inspect`, `logs`, `restart`, `recreate`, `destroy`). The contract's `allowed_containers` is alias-level only — it does not narrow verbs. If a flow needs `inspect` only when D1 declared `inspect, logs, restart`, that goes in the M4 per-flow override (D1 §8), not the contract. Keeps the contract one-dimensional and the verb logic in one place.

---

## 5. Completion conditions

### Function signature

```text
evaluate_completion(
    contract: ExecutionContract,
    run_record: dict,           # storage.complete_run() return value
    artifacts: ArtifactBundle,  # adapter over contract.artifact_dir
) -> EvalResult
```

`EvalResult` shape: `{approved: bool, issues: [{condition: str, status: 'pass|fail|skip', evidence: str}], score: float}` — same shape as harness §4 `eval.json`.

### Invocation point

Called from `AgentRunner.run()` immediately after `storage.complete_run()` (post line 80 in `pydantic_runner.py`), and only when `contract.require_evaluator_sign_off=True`. When the flag is off, the run is marked `complete` regardless and `eval.json` is not written. This matches harness §4 ("Runs after the generator completes each phase or at end of run, depending on `require_evaluator_sign_off`") and stays narrow for v1 (whole-run only, not per-phase).

### What it does

1. Default-criteria pass: `required_outputs` exist on disk; if `output_schema` is set, validate the canonical output file against it; assert `artifact_dir` is non-empty.
2. Per-condition pass: for each string in `contract.completion_conditions`, dispatch to the **evaluator agent** (harness §4) — a separate Pydantic agent with a skeptical system prompt and read-only access to `artifact_dir`. The evaluator returns the structured verdict.
3. If `approved=False`, the run record is marked `status='failed', error='evaluator_rejected'` with the issue list attached. The agent run already wrote its outputs; the failure is policy-level, not generation-level.

### v1 narrowing

The evaluator agent itself is **not** in scope for this contract spec. Harness §8 ("Immediate dogfood — the error triage harness") owns building it. Until the evaluator ships, `evaluate_completion` short-circuits the per-condition pass and only runs the default-criteria pass; `require_evaluator_sign_off` is a no-op flag.

This is deliberate: the contract API is stable from day one, the enforcement light up incrementally as the evaluator agent and the K4 wizard land. Same pattern as D1's `tenant_id` hook (D1 §12) — schema shape now, behavior later.

---

## 6. Instantiation surface

Three plausible callers:

1. **The runner**, constructing a default contract from the agent definition.
2. **A workflow JSON file** (M-canvas node), declaring per-node overrides.
3. **A user form** (K4 wizard), guiding an operator through phase definition + budgets.

**v1 ships path 1 only. Paths 2 and 3 are punted.**

### Path 1 (v1) — runner-constructed default

`AgentRunner.run()` gains a `contract: ExecutionContract | None = None` kwarg. When `None`, the runner builds a default contract:

```text
ExecutionContract(
    run_id=<new uuid4>,
    agent_slug=<from agent definition>,
    required_outputs=[],
    output_schema=None,
    max_tokens=<agent.meta.budgets.tokens or DEFAULT_MAX_TOKENS>,
    max_tool_calls=<agent.meta.budgets.tool_calls or DEFAULT_MAX_TOOL_CALLS>,
    max_wall_clock_seconds=<agent.meta.budgets.wall_clock or DEFAULT_MAX_WALL_CLOCK>,
    allowed_mcps=<all of agent.bindings.mcps aliases>,
    allowed_containers=<all of agent.bindings.containers aliases>,
    allowed_knowledge_sources=<all of agent.bindings.knowledge aliases>,
    allowed_secrets=<all of agent.bindings.secrets aliases>,
    completion_conditions=[],
    require_evaluator_sign_off=False,
    artifact_dir=<derived>,
    tenant_id=<see inheritance rule below>,
    agent_definition_hash=compute_agent_hash(<agent dir>),
)
```

### Tenant inheritance rule

`tenant_id` has no static default. The runner resolves it in this order at construction time:

1. If a session is in scope (HTTP request, WebSocket frame, in-process module call from a session-aware handler), inherit `session.tenant_id`.
2. Else, the caller (cron job, webhook handler, M-flow scheduler) **must** pass `tenant_id` explicitly to `AgentRunner.run()`.
3. If neither is available, raise `ContractError("tenant_id required: no session in scope and no explicit value provided")`.

This forces sessionless triggers to declare intent rather than silently defaulting to `"default"` — a footgun once C1 lands and `"default"` is no longer a valid tenant on every install.

### Agent-definition hash

`compute_agent_hash(agent_dir: Path) -> str` lives in `backend/modules/execution_contracts/contracts.py`. Computation:

```text
sha256(
    read_bytes(<slug>.prompt.md) + b"\0" +
    read_bytes(<slug>.bindings.yaml) + b"\0" +
    read_bytes(<slug>.meta.yaml)
).hexdigest()
```

Fixed file order. `\0` separator between files (length-extension / collision defense — without a separator, moving content from one file to the next yields the same concatenation). Missing files are read as empty bytes (legacy agents pre-D1 have no sidecars; their hash stamps the `.py` content via the equivalent legacy-trio computation, documented in `compute_agent_hash`'s docstring).

The runner computes the hash pre-spawn and stamps it into the contract. D6 replay reads `agent_runs.contract_json.agent_definition_hash` and compares against the current on-disk hash to surface "agent definition has changed since this run."

### Default semantics

Default = "use everything D1 declared, with reasonable budgets." This is the C4-style policy default: contracts narrow, never broaden.

`agent.meta.budgets` is a new optional block on the D1 `<slug>.meta.yaml` sidecar (D1 §11.2). If absent, the constants above apply. agd-builder adds the field to the meta schema as part of step 3 of the D1 punch list.

### Path 2 (deferred) — workflow JSON

When M-canvas ships, each node carries its own `contract:` block in `data/agent-flows/<slug>.yaml`. `ExecutionContract.from_flow_node(flow, node)` is the parser. This is the M4 hook; the spec for that loader is M4's problem.

### Path 3 (deferred) — K4 wizard

K4 produces a `plan.md` + a prefilled contract (harness §4 "K4 output is a `plan.md` + a prefilled `ExecutionContract`"). The form fields map 1:1 onto the dataclass; no special API. Defer until K4 lands.

---

## 7. Failure modes

| Breach | Detection point | Action | Run status | Error code |
|---|---|---|---|---|
| `max_tokens` exceeded | Pydantic AI `UsageLimitExceeded` raised in `agent.run()` | Catch, revoke Vault grant, write trace.jsonl final line | `failed` | `budget_tokens` |
| `max_tool_calls` exceeded | Pydantic AI `UsageLimitExceeded` (request_limit) | Same as above | `failed` | `budget_tool_calls` |
| `max_wall_clock_seconds` exceeded | `asyncio.TimeoutError` from `wait_for` | Cancel task, revoke grant, write partial artifacts as-is | `failed` | `budget_wall_clock` |
| Allowed-list violation: agent attempts MCP tool / container verb / knowledge source not in narrowed set | D1 handle raises `BindingDenied` at call site (D1 §7.2) | Recorded as failed step; agent **continues** running (the call returned an error like any other tool error) | run continues; step `failed` | step-level `binding_denied` |
| Allowed-list violation: subprocess attempts egress to host outside scope token | Vault returns 403 on egress (Vault §5b) | HTTP layer surfaces 403 to agent code; same as above — failed tool call, run continues | run continues; step `failed` | step-level `vault_scope_denied` |
| `required_outputs` missing at end-of-run | `evaluate_completion` default-criteria pass | Run already terminated; eval marks `approved=false`; if `require_evaluator_sign_off=True`, run status flips to `failed`. Otherwise run stays `complete` with eval issues attached. | conditional | `evaluator_missing_outputs` |
| `output_schema` validation fail | Same | Same | conditional | `evaluator_schema_invalid` |
| `completion_conditions` not met (per evaluator agent) | Same — evaluator agent verdict | Same | conditional | `evaluator_rejected` |
| Contract construction fails validation | `ExecutionContract.__init__` | `ContractError` raised; runner does not spawn; surfaced in API as 422 | n/a (no run record) | `contract_invalid` |
| Vault grant mint fails (Vault unreachable) | `vault_client.mint_scope_token()` raises | Run never starts; `agent_runs.status='failed', error='vault_unreachable'`; no subprocess spawned (fail-closed per Vault §7c with `AGD_VAULT_REFS_REQUIRED=false` default for agent paths) | `failed` | `vault_unreachable` |

**Hard kill** = budget breaches (rows 1–3). Task cancellation, grant revocation, immediate teardown. **On every kill the runner appends a single line to `trace.jsonl`:** `{"event": "kill", "reason": "<budget_tokens|budget_tool_calls|budget_wall_clock>", "partial_artifacts": [<paths>]}`. This is the data D6 will need if we revisit post-mortem evaluation later (Q4); writing it now is one line and costs nothing.
**Soft continue** = allow-list breaches (rows 4–5). The agent gets the error back as a tool result and can adapt. This matches D1 §7.2's "defense in depth" framing — denials are events, not crashes.
**Post-hoc warn** = output/eval breaches (rows 6–8). Run finished generating; the policy verdict comes after.

The asymmetry is deliberate: budgets are quantitative invariants the agent cannot reason about (it doesn't know token counts), so the runner kills. Permissions are qualitative — the agent gets a 403, can choose to retry, fall back, or give up. Putting permission breaches in the kill column would make agents that legitimately probe the edge of their scope (try-then-fall-back patterns) impossible.

---

## 8. Files agd-builder will create / modify

New (this contract spec only):

| File | Purpose |
|---|---|
| `backend/modules/execution_contracts/__init__.py` | package marker |
| `backend/modules/execution_contracts/contracts.py` | `ExecutionContract` Pydantic model + validators per §1 |
| `backend/modules/execution_contracts/enforcement.py` | budget enforcement helpers (UsageLimits builder, wait_for wrapper) |
| `backend/modules/execution_contracts/evaluator.py` | `evaluate_completion()` v1 (default-criteria only; per-condition passes are stubs) |
| `tests/test_execution_contract.py` | round-trip, validator coverage, failure-mode coverage |

Modified:

| File | Change |
|---|---|
| `backend/modules/agents/pydantic_runner.py` | Accept `contract: ExecutionContract` kwarg on `run()`; wire UsageLimits + wait_for; call evaluator post-run |
| `backend/modules/agents/builder.py` | Construct default contract pre-spawn (§6 path 1); env-var injection per Vault §5a |
| `backend/modules/assistant/bindings/resolver.py` | Add `contract` kwarg, narrow `ResolvedBindings` per §4 |
| `data/agents/*.meta.yaml` schema | Optional `budgets:` block (`tokens`, `tool_calls`, `wall_clock`) |

No DB migrations. The contract is in-memory + on-disk via `agent_runs.contract_json` (existing column gains structured shape).

---

## 9. Resolved decisions

All six decisions locked 2026-04-26. Sonnet executes against this spec tomorrow.

1. **Tenant default budgets.** **RESOLVED 2026-04-26:** ship the constants in `contracts.py` as named module-level values — `DEFAULT_MAX_TOKENS`, `DEFAULT_MAX_TOOL_CALLS`, `DEFAULT_MAX_WALL_CLOCK`. The class-level defaults reference these names rather than embedding literals, so C1 (and license-tier wiring) overrides by monkey-patching the module attribute at startup, not by rewriting the constructor. The override pattern is documented in the module docstring (§1). The constructor carries a `# C1: replace with tenant_default_contract()` comment as a typed seam for the eventual per-tenant factory.

2. **Per-tool-call cost vs per-run cost.** **RESOLVED 2026-04-26:** punt. No schema change today. The `max_tool_calls` field validator carries a `# v2: consider per-tool weights when D6 surfaces cost-per-tool data` comment so the future hook is discoverable when someone greps for it. Counts are cheap and observable; weights wait for real data.

3. **Agent-definition hash.** **RESOLVED 2026-04-26:** add `agent_definition_hash: str` (required field, §1). Computation: sha256 of `<slug>.prompt.md`, `<slug>.bindings.yaml`, `<slug>.meta.yaml` concatenated in that fixed order with `\0` separators between files (collision defense). Helper `compute_agent_hash(agent_dir: Path) -> str` lives in `backend/modules/execution_contracts/contracts.py` (§6). The runner computes pre-spawn and stamps the contract; D6 replay reads it to detect "agent definition changed since this run."

4. **Post-mortem evaluator on kill.** **RESOLVED 2026-04-26:** no for v1. The runner appends a single line to `trace.jsonl` on every kill: `{"event": "kill", "reason": <budget_*>, "partial_artifacts": [<paths>]}` (§7). That preserves the data D6 needs to revisit post-mortem evaluation later without us building the path now.

5. **`tenant_id` on the contract vs the session.** **RESOLVED 2026-04-26:** carry it on the contract. Cron jobs and webhook handlers have no session, so the contract is the canonical place. Inheritance rule (§6): session-in-scope → inherit from session; sessionless trigger → caller passes `tenant_id` explicitly to `AgentRunner.run()`; neither available → raise `ContractError("tenant_id required: no session in scope and no explicit value provided")`. No silent default to `"default"` once C1 lands.

6. **Empty-list `allowed_*` semantics.** **RESOLVED 2026-04-26:** empty = deny-all. The dataclass default `[]` enforces fail-closed; the runner's path-1 default constructor explicitly populates each list with the agent's full eligible alias set for backwards compat. Each `allowed_*` field carries an explicit `# Empty list = deny all. The runner's default constructor populates with the agent's full eligible set.` comment so the next reader doesn't misread the default (§1).
