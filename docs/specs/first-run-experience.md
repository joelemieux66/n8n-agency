# First-Run Experience — Spec

**Status:** ready for implementation, no prior spec existed
**Companion to:** `docs/specs/agent-vault-implementation.md` §7 (Vault bootstrap), `docs/specs/execution-contract-design.md` (subprocess agent gating), `docs/DEPLOY.md` (Docker engine guidance from VID-7)
**Audience:** the engineer building the install + first-run wizard.

This spec defines what an operator sees and does the first time they install AgeniusDesk on a fresh host. Today there is no formal first-run flow — operators clone the repo, run `docker compose up`, and discover requirements through error messages. That's the experience this spec retires.

---

## 0. Why this exists

After Sprint 2.5, AGD becomes more opinionated about its environment: subprocess agents require Vault, Vault requires a master password, the embedding stack requires an OpenAI key, the LLM stack expects at least one provider key. A fresh install has more moving parts than it did pre-Sprint-2; without a guided first-run, the time-to-first-successful-agent-run for a new operator is unbounded.

The first-run experience turns that into a measurable property: **a fresh host should be able to install AGD, complete the first-run wizard, and successfully run the `error_triage` agent against a sample error in under 15 minutes.** That's the success criterion this spec optimizes for.

---

## 1. Three-stage flow

```
[1] Install                  [2] Bootstrap wizard                [3] First success
─────────────             ────────────────────────             ──────────────────
fresh host                   browser opens                       agent runs end-to-end
↓                            ↓                                   ↓
docker pull/run              detect platform                     verification screen
docker compose up            check prereqs                       "you're done"
                             prompt for secrets
                             deploy Vault
                             register first agent
```

Stage 1 is unguided (an operator running `curl | bash` or `docker compose up`). Stages 2 and 3 happen in the browser at `localhost:3000` immediately after the container is healthy.

---

## 2. Stage 1 — Install (cross-platform)

Three install paths, one per OS class. Each ships a single canonical command.

### 2a. Linux (production target — VPS, bare metal, LXC)

Per `docs/DEPLOY.md` (the VID-7 work — DEPLOY.md additions, commit `546eaab`):

```bash
curl -sSL https://get.ageniusdesk.com/install.sh | sh
```

The script:
1. Detects distribution (Ubuntu/Debian/RHEL/Arch). Errors out cleanly on unsupported distros with a link to manual install docs.
2. Verifies Docker Engine (≥ 20.10). If missing, prompts to install via the official Docker apt/yum repo (not Docker Desktop — Linux production target). Operator confirms.
3. Verifies the user is in the `docker` group. If not, runs `usermod -aG docker $USER` and instructs the operator to log out + log in.
4. Pulls the AGD compose file to `/opt/ageniusdesk/docker-compose.yml`.
5. Runs `docker compose up -d`. Polls `localhost:3000/api/status` until 200 (timeout 60s).
6. Prints: *"AGD is up. Open http://localhost:3000 in your browser to finish setup."*

Proxmox unprivileged LXC note: the script detects LXC and instructs the operator to set `nesting=1,keyctl=1` at container creation if Docker fails to start.

### 2b. macOS (developer + light-prod)

```bash
brew install ageniusdesk
ageniusdesk start
```

Brew formula installs the binary entry point + Docker Desktop or Colima. The `ageniusdesk start` command:
1. Detects whether Docker Desktop or Colima is the active Docker context. Recommends Colima for M-series Macs (faster, smaller resource footprint).
2. Pulls the compose file to `~/Library/Application Support/ageniusdesk/docker-compose.yml`.
3. Runs `docker compose up -d`.
4. Opens `http://localhost:3000` in the default browser.

### 2c. Windows (developer)

PowerShell:

```powershell
iwr -useb https://get.ageniusdesk.com/install.ps1 | iex
```

The script:
1. Detects Docker Desktop. If absent, links to the Docker Desktop download page (the canonical Windows path; WSL2 + Engine in WSL is a power-user alternative documented separately).
2. Verifies WSL2 is enabled and Docker Desktop is using the WSL2 backend.
3. Pulls the compose file to `$env:LOCALAPPDATA\ageniusdesk\docker-compose.yml`.
4. Runs `docker compose up -d`.
5. Opens `http://localhost:3000`.

### 2d. Self-hosted alternative (manual)

For operators who don't want a third-party install script:

```bash
git clone https://github.com/joelemieux66/n8n-agency
cd ageniusdesk
docker compose up -d
```

Same end state. Documented in DEPLOY.md.

---

## 3. Stage 2 — Bootstrap wizard

Browser at `localhost:3000` after install. AGD detects "no first-run state recorded" and routes to `/setup` instead of the dashboard. Six steps.

### 3a. Welcome + platform detection

- One-screen welcome: name, what it is, what's about to happen.
- AGD-side detection: OS, Docker version, available CPU cores, RAM, GPU presence (NVIDIA via nvidia-smi, Apple Silicon via uname).
- Renders a "Detected" panel: "Linux x86_64, Docker 24.0.6, 16 GB RAM, NVIDIA RTX 3080 detected." Operator confirms or fixes.
- "Next" button.

### 3b. Profile selection

Three profiles, single-select:

| Profile | Defaults |
|---|---|
| **Solo / dev** | Single-operator, local-only. Skips Infisical setup. Vault optional (operator can skip; subprocess agents fail-closed if not bootstrapped, in-process agents work). Light Settings UI. |
| **Team / shared** | Multi-operator. Forces Infisical setup (if not skipped, displays a "you'll lose audit when secrets rotate" warning). Vault required. Full Settings UI. |
| **Production** | Forces TLS reverse proxy advice (links to Caddy/Traefik docs). Forces Vault. Forces Infisical or external secret manager. Sets stricter defaults (e.g., `AGD_VAULT_DRIFT_CHECK_INTERVAL_SECONDS=600` instead of 3600). |

Profile choice is **persisted** in `data/config.json` under `profile: "solo" | "team" | "production"`. Many later wizard screens conditionally skip steps based on this.

### 3c. Provider keys (the actually-painful screen)

The most-friction-prone step. Done well, the operator gets to a working agent in 5 minutes; done poorly, they bounce.

Layout:
- **Required** (must fill at least one or skip-with-warning):
  - **OpenAI API Key** — for embeddings (locked to `text-embedding-3-large` per the architectural decision) and as a default chat provider.
  - **Anthropic API Key** — recommended; AGD's bundled agent prompts target Sonnet/Haiku.
- **Optional** (collapsible "Add more providers"):
  - Voyage (greyed with deprecated tooltip per the migration plan)
  - Ollama (auto-detected if running locally; no key needed)
  - Custom OpenAI-compatible (LiteLLM, vLLM, etc.) — URL + key
- "Skip — I'll add keys later" link, unstyled, low affordance. Operators who skip see in-app banners until they add at least one chat provider.

Each key gets a "Test" button that fires a 1-token noop against the provider per the AGENT-LAB-3 fix (probe the right endpoint per `api_surface` tag).

Keys are written to Local Store (Fernet-encrypted at rest) immediately on save. Vault adoption later (step 3d) mirrors them.

### 3d. Vault bootstrap

Conditional — runs for `team` and `production` profiles automatically; `solo` profile presents it as optional with a "Recommended" tag.

UI:
- Brief explainer: "Vault keeps API keys out of agent process memory. Your agents call Vault as an HTTP proxy; Vault injects auth at egress. AGD never reveals raw keys to subprocess agents."
- **Master password** input (operator-chosen). Show password-strength meter. Warning copy: *"Lose this password and Vault's at-rest credentials are unrecoverable. AGD cannot reset it. Store it in your password manager now."*
- Confirm-master-password input.
- "Deploy Vault" button. Behind the scenes:
  1. AGD installs the `agent-vault` L tile (the `data/templates/agent-vault.json` from S2.7).
  2. Container starts; AGD polls `:7081/healthz`.
  3. AGD fires the `agd:vault_bootstrap` post-deploy hook (S2.8) with the operator-supplied master password.
  4. Hook persists admin JWT, pushes default service registry, mirrors any operator-flagged credentials.
- Success → screen shows "Vault deployed. 4 services registered. Bootstrap complete." → operator clicks Continue.
- Failure → screen shows error banner with the `HookFailed` reason from S2.8 (`vault_unreachable` / `master_password_missing` / `bootstrap_rejected` / etc.) and a "Retry" button.

### 3e. Embeddings + knowledge

Lighter-weight screen. Auto-detects the OpenAI key from step 3c (or the operator-supplied custom-OpenAI-compatible URL); validates it can reach `/v1/embeddings`. No operator input required unless validation fails.

If the operator wants knowledge sources at first-run (uncommon): one optional "Add a knowledge source now" CTA, otherwise advance.

### 3f. First successful run

The wizard's final screen, and the most important one. Goal: prove AGD works end-to-end before the operator leaves the wizard.

Layout:
- "Let's run your first agent." Description: *"AGD ships with `error_triage`, an agent that diagnoses workflow failures. We've staged a sample error for you. Click Run."*
- Single button: **Run sample triage**.
- On click: AGD fires the existing `/api/v1/agents/error_triage/run` endpoint (the v2 HA endpoint addition; if it doesn't exist by first-run wizard build time, fall back to the internal triage route from S2.6).
- Progress UI: phases tick through (`init` → `running` → `complete`), trace events stream in inline.
- On complete: shows the triage diagnosis. Renders the `output.md` from `data/agent-runs/{date}/{run-id}/`.
- "Open AGD →" button takes the operator to the dashboard. First-run state is marked complete in `data/config.json` so the next browser open hits the dashboard directly.

If the run fails: error UI surfaces the failure code (`budget_*` / `vault_unreachable` / etc.) and links back to the relevant wizard step.

---

## 4. Native-tooling handoffs (advanced, post-MVP)

Not in the first-run MVP. Documented here so the wizard architecture supports them without rework.

### 4a. Mac M-series → Ollama

Detect Apple Silicon (`uname -m` returns `arm64`). Offer a "Run a local model on this Mac" CTA in step 3c that:
1. Runs `brew install ollama` if not present.
2. Pulls a recommended model (`llama3.1:8b-instruct-q4_K_M` — fits comfortably on M1/M2 Air, decent quality).
3. Adds Ollama to AGD's provider list automatically.

This makes the M-series Mac path a first-class "AGD just works" story without requiring the operator to configure Ollama by hand.

### 4b. Windows GPU → CUDA detection

Detect NVIDIA GPU + CUDA toolkit. Offer a parallel local-Ollama path (`ollama run llama3.1:8b-instruct-q4_K_M` with GPU acceleration). Same wizard slot as 4a, different OS branch.

### 4c. Profile-driven defaults

Future iteration: the wizard's profile selection (3b) drives more downstream choices. Production profile → default to TLS-required, default to drift-check at 5 min instead of 1 hour, default to Slack/email error notifications. Defer until usage signal indicates the defaults need divergence.

---

## 5. State management

First-run state lives in `data/config.json` under a `setup:` key:

```json
{
  "setup": {
    "completed": false,
    "completed_at": null,
    "profile": null,
    "step_completed": "platform_detection",
    "started_at": "2026-04-26T14:32:00Z"
  },
  ...
}
```

`step_completed` lets the operator close the browser mid-wizard and resume on next open. Each wizard step writes to this on advance. `completed: true` flips on the final "Open AGD →" click.

The dashboard route checks `setup.completed` on every request; if false, redirects to `/setup`. This is the single source of truth — no separate "is first-run done" cookie or env var.

---

## 6. Files to create / modify

### New

- `backend/modules/setup/__init__.py` — package marker.
- `backend/modules/setup/router.py` — `/api/setup/*` endpoints (one per wizard step + a `state` endpoint).
- `backend/modules/setup/detect.py` — OS / Docker / GPU / RAM detection.
- `backend/modules/setup/profiles.py` — profile definitions + their default-overrides.
- `frontend/js/views/setup.js` — the wizard UI (six steps, single SPA-style).
- `frontend/js/views/setup/{platform-detect, profile, providers, vault-bootstrap, embeddings, first-run}.js` — sub-views.
- `install.sh` (Linux), `install.ps1` (Windows) — install scripts. Brew formula lives in a separate Homebrew tap repo.
- `tests/test_setup_router.py` — coverage of the wizard endpoints, state machine, redirect logic.
- `tests/test_first_run_completion.py` — end-to-end test that mocks the wizard, runs all six steps, confirms `setup.completed = true` and dashboard renders post-completion.

### Modified

- `backend/main.py` — add the dashboard-route check that redirects to `/setup` if `setup.completed` is false.
- `frontend/index.html` — wire the `/setup` route alongside existing routes.
- `data/config.json` schema — `setup` key documented in `backend/config_overlay.py`'s `_OVERLAY_MAP` so the post-deploy hook system can write to it.
- `docs/DEPLOY.md` — point to the install scripts as the canonical entry path; manual install becomes the fallback.

---

## 7. Sequencing

This spec sits at the **post-Sprint-2.5 / pre-Sprint-3** intersection — Sprint 2.5 closes the Vault boundary; the wizard's step 3d is what makes Vault adoption operator-friendly. Realistic timing:

1. **Voyage migration** (separate plan, ~2 days) — sequence first to clear the embeddings tier.
2. **First-run experience MVP** (this spec, ~3-4 days) — wizard scaffolding + the six steps, no native-tooling handoffs (§4) yet.
3. **Sprint 3** — model routing + AGENT-LAB fixes. The first-run wizard's step 3c (provider keys) ships against AGENT-LAB-3's `api_surface` tag fix from Sprint 3.

Shipping the wizard before Sprint 3 means new operators get the full benefit of the model catalog work the moment Sprint 3 lands; shipping it after Sprint 3 means at least one cohort of operators sets up against the old Test Connection flow and remembers AGD as worse than it actually became.

---

## 8. What this spec deliberately does NOT cover

- **Multi-tenancy first-run.** C1 tenancy work has its own future spec; the wizard is single-tenant for v1 (only the `production` profile hints at C1 readiness).
- **Cluster install.** Multi-host / Kubernetes / Docker Swarm setups are out of scope. Single-host install only.
- **Recovery flows.** A fresh first-run is what's covered. "I lost my Vault master password" / "I'm restoring from backup" / "I'm migrating from a v1 install" are separate scenarios; document later.
- **Telemetry / opt-in analytics.** The wizard does not ask permission to send telemetry. AGD ships zero outbound telemetry by default; if that ever changes, the wizard adds an explicit opt-in step. Don't pre-build the screen.
- **Localization.** English-only for v1. Internationalize when there's signal.

---

## 9. Success criteria

After this spec ships:

1. **Time-to-first-successful-agent-run < 15 min on a fresh Linux host.** Measured: provision a clean Ubuntu 22.04 box, run the install script, complete the wizard. Stopwatch.
2. **Skip-friendly for power users.** An operator with existing Local Store entries (e.g., re-installing) can skip steps 3c through 3e in under 30 seconds because the wizard detects the existing config and offers "Use existing".
3. **The wizard is the only path for new operators to set Vault's master password.** No CLI alternative documented — keep the surface unified.
4. **`docker compose up` continues to work without the wizard for operators who explicitly disable first-run** (e.g., automated provisioning). Set `AGD_SKIP_FIRST_RUN=true` to bypass; documented for IaC users.
5. **The wizard's failure modes (Vault deploy fails, no providers configured, sample run fails) all produce actionable next steps**, not generic error screens.

---

## 10. Open questions for the maintainer

1. **Brand identity at install time.** Does the install script announce itself as "AgeniusDesk" or "AGD" or include the maker tagline? Pick now so install.sh / install.ps1 / the Brew formula don't drift.
2. **Domain for `get.ageniusdesk.com`.** The install script URL needs a host. Use `get.ageniusdesk.com` (subdomain on the marketing site) or punt to GitHub raw URLs (`raw.githubusercontent.com/...`) for v1?
3. **Native-tooling handoffs (§4).** Ship the M-series Ollama auto-install in MVP, or defer to a follow-up? Strong personal value (M-series Mac is your dev box), but adds OS-specific surface area to the wizard.
4. **Brew formula maintenance.** Homebrew taps require their own repo + GitHub Actions to auto-update on release. Acceptable maintenance cost, or skip Brew for v1 and ship Mac users on the manual `git clone` path?
5. **First-run sample error.** Step 3f assumes a "staged sample error" exists for triage to grade. Where does it come from — bundled fixture in the install? Auto-injected on first wizard load? Pick before building 3f.
