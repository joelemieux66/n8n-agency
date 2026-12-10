# Agent Lab Coding Assistant — Spec

**Status:** Design ready — 2026-04-26
**Depends on:** D1 (resource bindings), H2 (per-task model routing), C3 (baseline constitution)
**Surfaced by:** Click-through screenshots 2026-04-26 084242 + 084354 + Playwright audit `07-agent-builder.png`

---

## Problem

The Agent Lab's AI Assistant panel is a generic chat surface bolted onto a code editor. Three concrete failures observed in live use on 2026-04-26:

1. **Mode confusion.** User is in the *AI Agent* tab (writing a Pydantic agent). They ask: *"I need an agent to check my email every hour..."* The AI replies with an n8n workflow recommendation — `EmailReadImap node + Function node`. The assistant has no idea which tab is active or what shape of code the user is editing.

2. **Generic system prompt.** Default is `"You are a helpful assistant."` After the user explicitly says *"a pydantic agent, that we can build here,"* the AI still produces generic clarifying questions (senders, keywords, notifications) rather than grounding the answer in actual Pydantic AI patterns, AGD's own API surface, or the user's existing bindings.

3. **No access to platform knowledge.** The user's next message is *"Add a useful tool that queries AgeniusDesk APIs."* The AI has no way to know what AGD APIs exist. It has to guess. Meanwhile AGD already has `agenius-dev-mcp` on port 8091 exposing ~75K vectors of `dev_knowledge` — Pydantic AI docs, Anthropic SDK docs, AGD's own internal API patterns. The MCP exists. The Agent Lab assistant just isn't wired to it.

The Bindings drawer in `07-agent-builder.png` shows the right shape — Databases, Containers, Secrets, MCPs, Knowledge as binding slots — but every slot says `(TODO D1 impl)`. The mechanism that *should* attach Dev-MCP doesn't exist yet.

---

## Scope

The Agent Lab AI Assistant is **a distinct surface** from the dashboard chat dock and from the Code Lab AI helper. It deserves its own:
- **Model selection** (per-task routing, Sprint 3 H2)
- **System prompt** (per-surface override of C3 baseline)
- **MCP attachments** (Dev-MCP at minimum, optionally the AGD instance's own MCPs)
- **Context awareness** of the active tab (n8n Code vs. AI Agent) and the user's current bindings

This spec defines all four. Each piece sits inside an existing system (H2, C3, D1) — there's no new infrastructure here, just specific configuration and wiring at the Agent Lab surface.

---

## 1. Model selection — separate task type + coding-tagged filter

Provider choice stays open. The Agent Lab AI Assistant must let the user pick *any* provider/model they've configured — but the model dropdown defaults to a **coding-tagged subset** so the user isn't sifting through 40+ models per provider looking for something good at code.

### 1a. New task type in H2

Add `agent_lab_helper` to the H2 per-task override table. Default routing (used when the user hasn't picked anything explicit):

```json
"agent_lab_helper": {
  "provider": "anthropic",
  "model": "claude-sonnet-4-6",
  "fallback": {"provider": "anthropic", "model": "claude-haiku-4-5"}
}
```

This is the *default*, not a lock. UI override always wins — see 1c.

**Rationale for the default:** Agent Lab writes Pydantic AI code. Haiku underperforms; phi3:mini local definitely does; Sonnet 4.6 is the right tier. Local options (`deepseek-r1:8b`, `qwen2.5-coder:7b`) ship in the catalog with the `coding` tag but aren't the default — they stumble on AGD-specific patterns. Operators on strict local-only can override; the default ships remote.

### 1b. Model catalog with `coding` tag

Models in AGD's catalog gain a tag list. New schema in `data/models.json` (or wherever the catalog is loaded):

```json
{
  "anthropic/claude-sonnet-4-6":   {"tags": ["coding", "reasoning", "general"], "context": 200000},
  "anthropic/claude-opus-4-7":     {"tags": ["coding", "reasoning", "general"], "context": 1000000},
  "anthropic/claude-haiku-4-5":    {"tags": ["general"], "context": 200000},

  "openai/gpt-5-codex":            {"tags": ["coding"], "context": 256000},
  "openai/gpt-5":                  {"tags": ["coding", "reasoning", "general"], "context": 400000},
  "openai/gpt-4o":                 {"tags": ["coding", "general"], "context": 128000},
  "openai/o1":                     {"tags": ["coding", "reasoning"], "context": 200000},

  "google/gemini-2.5-pro":         {"tags": ["coding", "reasoning", "general"], "context": 2000000},

  "deepseek/deepseek-r1":          {"tags": ["coding", "reasoning"], "context": 128000},
  "deepseek/deepseek-coder-v2":    {"tags": ["coding"], "context": 128000},

  "ollama/deepseek-r1:8b":         {"tags": ["coding", "local"], "context": 32000},
  "ollama/qwen2.5-coder:7b":       {"tags": ["coding", "local"], "context": 32000},
  "ollama/codellama:13b":          {"tags": ["coding", "local"], "context": 16000},

  "ollama/llama3.1:8b":            {"tags": ["general", "local"], "context": 128000},
  "ollama/phi3:mini":              {"tags": ["general", "local", "fast"], "context": 4000},
  "ollama/mistral:7b":             {"tags": ["general", "local"], "context": 32000}
}
```

This is a static curated allowlist for known providers/models. AGD ships it. Updates land via release.

**Note on "OpenAI Codex":** the original Codex API was deprecated in 2023. OpenAI's current code-specialized line is the `gpt-5-codex` variants (and the `o1`/`o3` families that score well on coding benchmarks). When operators ask for "Codex," surface those.

### 1c. Picker UX

The Agent Lab AI Assistant model picker:

- **Provider dropdown:** only shows providers the operator has actually configured a key for (no point showing OpenAI if they only have Anthropic). Among configured providers, show only those with ≥1 model in the catalog tagged `coding`.
- **Model dropdown:** filtered to `tags ∋ "coding"` for the selected provider by default. Sorted: catalog default first, then by reverse release date (newer = higher).
- **"Show all models" toggle:** flips the filter off, shows every model the provider exposes (un-tagged custom models, models tagged `general` only, etc.). State is per-session, not persisted globally.
- **Custom model entry:** small "+" button → free-text model name input + a `tags` multi-select (`coding`, `reasoning`, `general`, `local`, `fast`). Adds to `data/models.json` (or a user-editable `data/models.user.json` overlay so the catalog can be re-shipped without losing user additions).
- **Tag indicator:** small badge next to each model name showing its tags. Hover for the full list.

When the user has zero models tagged `coding` for any configured provider, the picker shows: *"No coding-tagged models. Add a model in Settings → AI Settings → Model Catalog, or toggle 'Show all models' to use any."*

### 1d. Custom providers

Operators can add custom providers (any OpenAI-compatible endpoint — OpenRouter, Groq, Together, local LiteLLM proxy, etc.). Today the model list is auto-pulled from the provider's `/models` endpoint. Those models arrive **untagged**.

To make custom-provider models appear in the coding filter:
- Settings → AI Settings → Model Catalog gets a **Tags** column for every cataloged model
- Operator clicks a model row → multi-select of tags → save
- Tags persist to `data/models.user.json` and merge with `data/models.json` at load time
- The user's tags always win over shipped tags (operator override)

This means when GPT-6-codex drops or a new local coding model shows up, the operator tags it once and it appears in the Agent Lab filter. No AGD release required.

### 1e. Routing: defaults vs user override

`resolve_model_for("agent_lab_helper")` returns the H2 default. The Agent Lab UI's picker overrides this per-session. Persistence semantics:

- Picker selection persists for the current Agent Lab session (per-tab, not global)
- User can save a picker selection as the new H2 default for `agent_lab_helper` via a "Make default" button — writes back to the H2 config
- No silent persistence — the user has to opt in to changing the global default

**Where it routes through:** `resolve_model_for("agent_lab_helper")` for the default, picker selection wins when set. Until Sprint 3 lands `resolve_model_for()`, hardcode the default in `backend/modules/agents/builder.py` and add a `model_override` field to the chat request body so the picker selection takes effect.

---

## 2. System prompt — coding-focused, context-aware

Replace the generic `"You are a helpful assistant."` with a structured prompt assembled at request time. Three layers:

### Layer A: C3 baseline (unchanged)
The constitution prefix every agent gets — operating principles, no fabrication, cite sources. Already shipped (c85b39d).

### Layer B: Agent Lab persona (new, per-surface override)
A markdown file at `data/baseline/agent_lab_helper.md` with content roughly:

```markdown
You are an expert Python engineer specializing in Pydantic AI agents.
You are helping the user build code that runs inside AgeniusDesk.

Constraints:
- Only suggest Pydantic AI patterns when the active tab is "AI Agent."
- Only suggest n8n workflow patterns when the active tab is "n8n Code."
- Never propose code that mixes the two.
- When the user wants to call AgeniusDesk APIs, search the dev_knowledge MCP
  for the actual endpoint signatures before answering. Don't invent endpoints.
- Reference the user's declared bindings (databases, containers, secrets,
  MCPs, knowledge sources) when suggesting tools. Don't suggest a binding
  the user hasn't declared.

When asked to write code:
- Use the Pydantic AI Agent class with explicit model, system_prompt, and
  result_type where appropriate.
- Use @agent.tool decorators for tools, with typed signatures and docstrings.
- Wire model selection through the same provider/model pattern the user
  has open in the editor.
```

This is a draft — refine through actual use, version the file, treat as a living artifact.

### Layer C: Runtime context (new, per-request)
Injected at request time, not stored:
- Active tab name (`AI Agent` or `n8n Code`)
- Current code in the editor (truncated to last 200 lines if long)
- Declared bindings list (`databases: [pg-prod, qdrant-dev], mcps: [dev-mcp, n8n-mcp], ...`)
- Last error from Run Agent panel, if present
- Active n8n instance name (so suggestions match the user's actual environment)

The full prompt the model sees: `C3 baseline + Agent Lab persona + runtime context + user message`.

---

## 3. MCP attachments — Dev-MCP at minimum

The Agent Lab assistant must have `agenius-dev-mcp` (port 8091, `dev_knowledge` collection, ~75K vectors) attached by default. This is what lets it answer "Add a useful tool that queries AgeniusDesk APIs" with real endpoint signatures rather than guesses.

Implementation depends on D1 (bindings) being implemented, not just specced. The current state per the Playwright audit: bindings UI exists but every slot says `(TODO D1 impl)`. So:

- **Pre-D1:** hardcode the Dev-MCP attachment for the Agent Lab assistant in `backend/modules/agents/builder.py`. Single MCP, no per-user config. Operators on a different MCP host can edit a constant.
- **Post-D1:** the Agent Lab assistant declares `mcps: [agenius-dev-mcp]` as a default binding. Operators can add more (the `n8n-mcp` for workflow help, the Postgres MCP for query examples, etc.). Removable but with a warning ("Dev-MCP is the recommended default").

Tool-call routing: when the AI calls a tool exposed by Dev-MCP (`search_dev_knowledge` or whatever the MCP names it), the call goes through AGD's existing MCP client layer. No new transport.

---

## 4. Context awareness — active tab signal

The Agent Lab UI shows two tabs: "n8n Code" and "AI Agent." The assistant must know which is active so it doesn't suggest n8n when the user is writing a Pydantic agent (the bug from screenshot 084354).

Wire shape: when the user sends a message from the Agent Lab assistant, the request body includes `active_tab: "ai_agent" | "n8n_code"`. The runtime context layer (above) injects this into the system prompt as the first line: `Active tab: AI Agent. Suggest only Pydantic AI patterns.`

Files: `frontend/js/views/agent-builder.js` (send the field), `backend/modules/agents/builder.py` (read it, inject into system prompt assembly).

---

## 5. Visible runtime bug — fix separately

The screenshot also shows: `AttributeError: 'AgentRunResult' object has no attribute 'data'` in the Run Agent output. This is a Pydantic AI version mismatch — `result.data` was deprecated in favor of `result.output` in a recent release.

**Fix shape:**
- Find the call site in `backend/modules/agents/runner.py` (or wherever the subprocess wraps `agent.run()`)
- Replace `result.data` with `result.output` (or `result.output if hasattr(result, 'output') else result.data` for back-compat)
- Add a version pin to `pyproject.toml` / `requirements.txt` so this can't drift again

This is a separate P1 bug, not part of this spec. Track in punchlist.

---

## Where this slots in

- **Pre-req for full spec:** D1 impl (bindings actually wired) + H2 routing
- **Pre-req for "Dev-MCP attached" minimum:** none — hardcode it in `builder.py` today
- **Pre-req for "context-aware system prompt" minimum:** none — wire it in `builder.py` and `agent-builder.js` today
- **Plays with:** K1 structured prompt fields (Agent Lab is the natural place to dogfood K1; the structured fields produce a better Agent Lab persona than the markdown file in Layer B)
- **Plays with:** K4 wizard — when K4 lands, the Agent Lab assistant becomes the chat-mode counterpart to the wizard's form-mode entry. Same model, same system prompt, different UX.

---

## Priority + sequencing

**P3 — but do it in two passes:**

**Pass 1 (small, ship inside Sprint 3 alongside H2):** ~½ day
1. Add `agent_lab_helper` task key to `resolve_model_for()` defaults
2. Add `data/baseline/agent_lab_helper.md` persona file (Layer B)
3. Wire active tab + bindings into the system prompt (Layer C, minus MCP results)
4. Hardcode Dev-MCP attachment in `builder.py` so the assistant has tool-call access to dev docs
5. Fix the `result.data` → `result.output` bug

**Pass 2 (larger, after D1 ships):** ~1 day
1. Replace hardcoded Dev-MCP attachment with D1 binding
2. Surface MCP picker in the Bindings drawer for the Agent Lab assistant
3. Add the n8n-mcp and other MCPs as opt-in attachments
4. Refine the persona file based on real usage logs

---

## Demo-able behavior after Pass 1

User opens Agent Lab → AI Agent tab. Default code: a 7-line Pydantic agent stub.
User: *"I need an agent to check my email every hour..."*
Assistant (knowing active_tab=ai_agent, model=Sonnet 4.6, system prompt = coding persona, has Dev-MCP tool): Writes a Pydantic agent with `imap-tools` integration, an `@agent.tool` decorator that filters by sender/subject, and a runner harness. Cites the AGD `dev_knowledge` source for the imap pattern. Does not suggest an n8n workflow. Does not invent AGD API endpoints.

That's the success criterion.
