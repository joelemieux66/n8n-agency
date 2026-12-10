# AgeniusDesk — Harness Architecture Spec

**Status:** Design spike — 2026-04-26
**Inputs:** Anthropic harness design posts, Stanford meta-harness research, Archon open-source harness builder, Karpathy reliability math, AGD notes-2026-04-25.md

This document defines AGD as a harness platform, not just a management dashboard. It answers four questions: what is an execution contract in AGD, where does state live, how does model routing work per task, and what does the evaluator pattern look like. Every P3 feature (M, K4, N, C4, D6) should be designed against this north star so they're coherent with each other rather than additive silos.

---

## 1. The core finding

The research on harness engineering lands on one result: **agent = model + harness, and the harness drives more performance variation than the model.** Same Opus 4.6, same benchmark — 6× performance gap based on orchestration code alone. Langchain went from outside the top 30 to rank 5 by touching only harness infrastructure, not the model.

Section O of the 2026-04-25 notes arrived at the same conclusion independently: AGD is becoming an Agentic OS, not a management platform. The harness research is external validation that the OS framing is structurally correct — and that the OS analogy maps precisely:

| OS layer | Harness concept | AGD surface (current or specced) |
|---|---|---|
| CPU | Model | Ollama / remote LLM providers |
| RAM | Context window | Per-agent context managed by runner |
| Disk | File-backed state | `data/agent-runs/` (specced in D4, not built) |
| Device drivers | Tool integrations | MCP servers (N), n8n proxy, docker_mgr |
| OS / kernel | Harness orchestration | AGD agent runner + this spec |
| Shell | Composition surface | Agent Lab (one agent), Canvas (M, multi-agent) |
| Package manager | Template catalog | L marketplace |
| Init / boot | Baseline instructions | C3 constitution ✅ |
| Permissions | Execution contracts + guardrails | C4 + D1 (this spec merges them) |
| Observability | Unified runs + artifacts | D6 (depends on file-backed state) |

The missing layer is execution contracts — the mechanism that makes agent calls deterministic and bounded rather than open-ended. Everything else is either shipped or specced. This document defines that layer and shows how it connects the existing pieces.

---

## 2. Execution contracts

### What the research found

The Tingua team's natural language harness separates harness logic into two layers:

- **Charter** — universal runtime physics: how contracts bind, how state persists, how child agents are managed. Fixed across all tasks.
- **NLH (natural language harness)** — task-specific control logic: contracts, roles, stage structure, failure taxonomies. Swappable without touching the charter.

This separation enables clean ablation: swap the NLH while fixing the charter, and you're testing harness design. Fix the NLH while swapping the charter, and you're testing runtime policy.

Their execution contracts give each agent call five elements:
1. **Required outputs** — what must be produced for the call to count as complete
2. **Budgets** — max tokens, max tool calls, max wall-clock time
3. **Permissions** — which tools, which data sources, which containers this call may touch
4. **Completion conditions** — explicit stop criteria so the agent can't declare early victory
5. **Output paths** — where artifacts land on the file-backed state layer

### How this fits AGD

In AGD terms, an execution contract merges what is currently split across C4 (guardrails) and D1 (resource bindings) into a single per-invocation object. Every agent run carries one.

```python
@dataclass
class ExecutionContract:
    # What must be produced
    required_outputs: list[str]          # e.g. ["summary.md", "action_items.json"]
    output_schema: dict | None           # JSON schema for structured outputs
    
    # Resource bounds
    max_tokens: int                      # hard cap — runner kills on breach
    max_tool_calls: int
    max_wall_clock_seconds: int
    
    # Permissions (subset of D1 bindings)
    allowed_mcps: list[str]              # MCP server IDs from registry
    allowed_containers: list[str]        # container IDs agent can introspect/restart
    allowed_knowledge_sources: list[str] # knowledge source IDs for RAG
    allowed_secrets: list[str]           # secret names agent may request via vault
    
    # Completion gate
    completion_conditions: list[str]     # natural language conditions, evaluated by evaluator
    require_evaluator_sign_off: bool     # whether evaluator must approve before run is complete
    
    # State
    artifact_dir: Path                   # data/agent-runs/{date}/{run-id}/
```

The runner enforces budgets hard (kills the subprocess on breach). Permissions are injected as deps before subprocess spawn, replacing the current free-for-all tool access. Completion conditions are checked by the evaluator agent (Section 4).

### Relation to existing specs

- **C4 guardrails** — the per-tenant defaults (drift detectors, output validators, action gates, cost/loop guards) feed into the `ExecutionContract` at instantiation time. C4 is the policy layer; the contract is the per-run instance.
- **D1 bindings** — the agent's declared bindings (`databases, containers, secrets, mcps, knowledge`) are the *eligible* set. The contract's `allowed_*` fields are the *runtime subset* — can be narrowed per flow node in M4.
- **C3 constitution** — injected as a prefix before the contract's system prompt, as currently specced.

---

## 3. File-backed state

### What the research found

File-backed state externalizes memory to path-addressable files that survive context truncation, restarts, and delegation to child agents. The same pass rate at 14× less compute when state lives in files rather than context. The digest agent writing to LEGACY-Docs memory (513fb11) is this pattern in production.

### Standard artifact layout

Every agent run writes to a canonical directory. The runner creates this dir before spawning and passes `AGD_ARTIFACT_DIR` as an env var:

```
data/agent-runs/
  {YYYY-MM-DD}/
    {run-id}/
      plan.md           # what the agent intends to do (written at start)
      progress.json     # phase-by-phase state — enables resume on failure
      context.md        # compressed handoff if context reset is needed
      output.{ext}      # final deliverable (schema from contract)
      eval.json         # evaluator's structured verdict (Section 4)
      trace.jsonl       # append-only tool calls + token counts
```

`progress.json` is the state machine. Each phase writes its status (`pending | in_progress | complete | failed`) before and after execution. If the runner dies, the next invocation reads `progress.json` and resumes from the last complete phase — the same pattern Anthropic used in their initializer/coding agent architecture.

`context.md` is written by the runner's context compaction hook. When the context window hits a configurable threshold (default 80%), the runner writes a structured handoff summary to `context.md` and optionally starts a fresh context window that reads it on boot. This eliminates context anxiety without requiring Opus 4.6 specifically.

### Relation to D6 unified runs view

D6 (unified runs view for Pydantic + Claude Code + n8n) is straightforward once every run has a canonical artifact location. The view reads `data/agent-runs/` for Pydantic runs, `.claude/projects/*/JSONL` for Claude Code sessions, and the n8n API for workflow executions. All three share the same timeline UI; the source column distinguishes them.

---

## 4. The Planner–Generator–Evaluator pattern

### What the research found

Anthropic's internal work converged on a three-agent GAN-inspired architecture. Independent research at Stanford, OpenAI, and the Archon team reached the same structure:

- **Planner**: decomposes the goal into a spec, splits into phases, defines what "done" looks like for each phase
- **Generator**: executes against the spec one phase at a time, writes artifacts to the shared file system
- **Evaluator**: tests the output like a real user — clicks through the result, runs validators, compares against completion conditions — then returns structured feedback

Key finding: **Claude is a poor self-evaluator out of the box.** In early runs, it identified legitimate issues and then talked itself into deciding they weren't a big deal and approved the work anyway. It tested superficially rather than probing edge cases. A *dedicated* evaluator agent with a skeptical system prompt performs dramatically better than asking the generator to review its own work.

Second key finding: **more structure is not always better.** Verifiers actively hurt performance in some configurations (-0.8 to -8.4 on benchmarks). Multi-candidate search hurt (-2.4 to -5.6). Self-evolution (discipline narrowing — the acceptance-gated attempt loop that stays narrow until failure signals justify broadening) was the *only* consistently helpful module (+4.8 on SWE bench).

Implication: don't build the evaluator to do everything. Build it to be narrow and skeptical on the specific completion conditions defined in the contract.

### The pattern in AGD

The three roles map to existing or near-term AGD surfaces:

**Planner → K4 wizard**
The K4 discovery wizard (7-stage: discover → decompose → inputs/outputs → tools → guardrails → dry-run → generate) produces the phase breakdown and completion conditions that feed the execution contract. K4 output is a `plan.md` + a prefilled `ExecutionContract`. K4 is both the user-facing wizard and the planner agent.

**Generator → existing Pydantic agent runner**
Unchanged. Reads the contract, reads `plan.md`, executes phase by phase, writes artifacts to `AGD_ARTIFACT_DIR`. The only addition is writing `progress.json` phase status — a small runner hook.

**Evaluator → new, not yet specced**
A dedicated Pydantic agent with:
- System prompt locked to skeptical evaluation, not generation
- Playwright MCP access so it can interact with running containers / web UIs
- Input: the execution contract's `completion_conditions` + the run's artifact directory
- Output: `eval.json` with a structured verdict: `{approved: bool, issues: [{condition, status, evidence}], score: float}`
- Runs after the generator completes each phase (or at end of run, depending on `require_evaluator_sign_off`)

The evaluator is the first concrete harness to dogfood. The `error_triage` Pydantic agent already shipped (1e10ec1). An evaluator wrapper around it — checking that the triage output matches known-good resolution patterns — is a small scope, real signal, and proves the pattern before M requires it.

### Making subjective quality gradable

Anthropic found they needed to define explicit grading criteria for the evaluator (design quality, originality, craft, functionality) rather than asking "is this good." For AGD:

- **Workflow outputs**: does the n8n workflow run without errors against test data? Does the output JSON match the declared schema?
- **Container outputs**: does the deployed container respond to health checks? Does it expose the expected ports?
- **Agent outputs**: do all required_outputs exist? Do structured outputs validate against `output_schema`? Are banned tokens absent?
- **Knowledge outputs**: does the retrieval response include the expected source citations? Is the answer grounded (no hallucinated entity names)?

These are the default evaluator criteria. Per-agent additions live in `ExecutionContract.completion_conditions` as natural language strings that the evaluator interprets.

---

## 5. Multi-model routing as a harness-level concern

### What the research found

Archon and Stripe Minions both use cheaper, faster models for classification and validation nodes, reserving expensive models only for reasoning and generation nodes. A harness optimized on one model transferred to five others — the reusable asset is the harness, not the model weights.

### Routing table for AGD (informed by local model inventory)

Local models now available via Ollama on this install:

| Task | Model | Rationale |
|---|---|---|
| Classification, tagging | phi3:mini (local, 2.2GB) | Fastest, lowest VRAM, narrow task |
| JSON extraction, structured output | qwen2.5:7b-instruct-q5_K_M (local, 5.4GB) | Top-tier for structured data, fits 8GB GPU |
| Reasoning, summarization | llama3.1:8b-instruct-q4_K_M (local, 4.9GB) | Good reasoning, quantized to fit |
| Code generation, complex planning | deepseek-r1:8b (local) or remote Sonnet | Rotate to remote when local insufficient |
| Error triage, cheap NLP | mistral:7b (local, 4.4GB) | General purpose, low cost |
| Evaluation / QA agent | remote Sonnet (default) | Evaluator needs stronger reasoning than local 8B |
| Embeddings | dedicated embedding model | Separate tier — changing it requires re-embedding all collections |
| High-stakes planning (K4, M3) | remote Opus | Not local — the wizard / canvas planner needs full reasoning |

This table is the H2 per-task override configuration, pre-populated. It ships as the default routing config so operators get sensible defaults without manual configuration.

### How the runner applies routing

```python
model = resolve_model_for(task="error_triage")
# Returns the override if set, else the global default
# Single function used by every call site — auditable routing
```

The `resolve_model_for` helper (H2 spec) takes a task string and returns `{provider, model, api_key_ref}`. Local Ollama is just another provider with `base_url: http://localhost:11434`. The harness doesn't care whether the model is local or remote — the contract just specifies a task, not a model.

---

## 6. UI simplification as a harness principle

The harness research found that complexity kills performance. Verifiers that added structure actively hurt on multiple benchmarks. Multi-candidate search hurt. The winning module was the one that narrowed the attempt loop — discipline, not breadth.

This is the "subtraction as much as addition" principle applied to the AGD UI. Specific reductions that follow from this:

**Knowledge: 4 tabs → 1 unified view**
Sources, Connectors, Instructions, and Notes collapse into a single Knowledge view with collapsible sections. In-app search is removed — the model retrieves, the human browses. This is consistent with the harness principle: don't build retrieval UI into the operator interface when the retrieval layer exists at the agent level.

**Agent Lab: guided fields replace blank textarea**
The K1 structured fields (Goal, Role, Tools, Instructions, Rules, Output format, Error handling) replace the single system prompt textarea. Power users can flip to Raw mode. This is narrower than a blank box and produces better harness specs.

**Remove or consolidate any surface added since B1 that doesn't have a clear OS-layer assignment**
Every feature added from here should answer: which OS layer does this belong to? If it doesn't fit cleanly, it probably shouldn't be added yet. This is Section O's evaluation criteria applied as a filter.

---

## 7. What to build next (sequence)

This spec generates a clear build order because each item unblocks the next:

1. **Execution contract dataclass + runner enforcement** — small, foundational. Merge C4 + D1 into this shape. All other harness work depends on it.

2. **File-backed run artifacts** — `data/agent-runs/{date}/{run-id}/` with `plan.md`, `progress.json`, `trace.jsonl`. Runner writes these; D6 reads them. Cheap.

3. **H2 per-task model routing** — `resolve_model_for(task)` helper + Settings UI for per-task overrides. Default table above as shipped config. Uses local models immediately.

4. **Evaluator agent (v1)** — narrow scope: evaluator for error triage output only. Skeptical system prompt, validates against `completion_conditions`, writes `eval.json`. Proves the pattern.

5. **K4 wizard** — planner stage produces the execution contract. This is when the Planner→Generator→Evaluator loop becomes a complete, user-facing feature.

6. **M canvas** — builds on top of the contract + file-backed state + model routing. Each canvas node carries its own execution contract. Deterministic nodes (shell, api, gate) don't consume tokens. This is the Archon YAML-flow pattern, AGD-native.

---

## 8. Immediate dogfood — the error triage harness

The first concrete harness to build and use internally before shipping M to users:

**Trigger**: error triage workflow in the Errors view (Triage with AI button, 7f3080c)

**Planner** (inline, not a full K4 wizard for v1): reads the error context, writes `plan.md` with 3–5 investigation steps

**Generator**: existing `error_triage` Pydantic agent (1e10ec1), now writing structured artifacts to `data/agent-runs/`

**Evaluator**: new, narrow — reads `eval.json` completion conditions:
- Did the triage identify a root cause (not "unknown")?
- Is the proposed resolution actionable (specific file + line or specific config change)?
- Does the resolution avoid banned actions (no "restart everything", no prod writes without gate)?

**Output**: `eval.json` with verdict + the existing triage output shown in the Errors drilldown panel

**Instrumentation**: `trace.jsonl` feeds D6 unified runs view. Token count per phase feeds the analytics dashboard (cb83b7d).

This harness runs on every Triage with AI click. It's the production signal that the pattern works before committing to M's 2-3 sprint build.
