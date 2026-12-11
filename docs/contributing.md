Last updated: 2026-11-22

# Contributing to n8n Agency

## Requirements

- Python 3.11 or newer (`pyproject.toml` `requires-python`). CI runs 3.13; the image runs 3.12.
- PostgreSQL. There is no SQLite fallback.
- No Node toolchain to build or run. The frontend is vanilla JS ES modules with no build step; its three libraries (marked, CodeMirror, Monaco) are checked in under `frontend/vendor/`. `node` runs the harnesses in `tests/js/` (skipped when it is not on PATH) and `scripts/vendor-browser-libs.mjs`, which needs `npm` to upgrade a library.
- `helm` and `kubectl` only for the Kubernetes integration test.

## Layout

```
backend/
  main.py              FastAPI app, lifespan, middleware, /ws
  config.py            settings (AGD_* env), instances, config document, secret store, Fernet
  state_store.py       state stores: rows in Postgres behind a process cache, JSON files when unbound
  db.py                asyncpg pool, migration runner
  database.py          get_db(), applies migrations on first use
  auth/                accounts, sessions, passwords, MFA, OIDC, SAML, orgs, API keys, ingest tokens, CORS
  auth_gate.py         edge-mode gate, current_user, require_role
  roles.py             role resolution for every mode
  workspaces.py        workspace scope per request
  workspace_records.py workspaces table
  audit.py             agd.audit logger
  net.py               TLS switch, SSRF guard
  webhook_guard.py     token and rate limit for the ingest webhooks
  ratelimit.py         in-process token bucket
  module_registry.py   manifest model, contract version, registry
  migrations/          NNN_name.sql and NNN_rollback.sql, 000 to 032
  modules/             one package per feature, auto-discovered
    _runtime/          isolation runtime for community modules
    modules/           module manager: scanner, installer, routers
frontend/
  index.html, login.html
  js/app.js, api.js, login.js, community-modules.js
  js/views/            one ES module per view
  js/components/, js/onboarding/, css/, themes/, brand/, fonts/
modules/               bundled optional modules; _template/ is the scaffold
agd_module_worker/     worker entrypoint for isolated modules (no backend imports)
services/              sidecar services (separate compose profiles)
deploy/
  enterprise-stack/        Docker Compose platform package
  enterprise-stack-k8s/    Helm platform package
  local-podman/            local stack on Podman
install/               workstation installers (Claude Code hook, LLM Cost forwarder)
tests/                 pytest suite, fixtures/, golden/, js/
docs/                  user docs and specs/
```

## Dev setup

```bash
git clone <repo-url>
cd <checkout>
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e ".[assistant,dev]"
```

Dependencies and extras are in `pyproject.toml`. CI installs `.[assistant,dev]`; the `langgraph` extra is not needed for the suite.

| Extra | Adds | Needed for |
|---|---|---|
| `assistant` | qdrant-client, anthropic, openai, fastembed, pydantic-ai | Qdrant RAG and the PydanticAI agents |
| `langgraph` | langgraph, langchain, langsmith | the LangGraph agent fleet |
| `s3` | minio | offsite backup copies |
| `modules` | aiosqlite | bundled and community modules that keep SQLite state (Proxmox) |
| `youtube` | aiosqlite, yt-dlp | the bundled `youtube-research` module |
| `slack` | slack-bolt, aiohttp | agent chat over Slack Socket Mode |
| `dev` | ruff, pytest, respx, jsonschema, minio, aiosqlite | lint and the test suites |

The image installs every extra except `dev`.

### Lock file

`uv.lock` pins every dependency for every extra. `requirements-lock.txt` is the same set for the image (all extras except `dev`), with hashes; the Dockerfile installs it with `pip install --require-hashes`, so the image needs no uv. After any dependency change in `pyproject.toml`:

```bash
uv lock                      # add --upgrade to move to newer releases
./scripts/lock-export.sh     # rewrites requirements-lock.txt
```

Commit both files with the `pyproject.toml` change. CI fails when either is behind (`uv lock --check`, then a diff of the export). CI runs uv 0.13.9; lock with that version so the files come out the same. A `pip install -e` in a venv does not read the lock and resolves the newest releases the ranges allow; `uv sync --extra assistant --extra dev` installs the locked set.

Start a database, either the bundled one:

```bash
docker compose up -d postgres
```

or any Postgres you have. Copy `.env.example` to `.env`, set `DATABASE_URL`, then:

```bash
python -m uvicorn backend.main:app --reload --port 3000 --no-access-log
```

The bundled `postgres` service publishes no host port; publish one yourself, or point `DATABASE_URL` at another server, when the app runs outside compose.

`docker-compose.test.yml` (project `agd-test`) is a separate stack for trying a clean install: the app on port 3010, its own Postgres and an Infisical server. Its header comment has the command and the variables `.env.test` needs. It is not what the test suite uses. It mounts no engine socket; add `-f docker-compose.docker-socket.yml` for the Containers view.

## Tests

The suite runs against a real Postgres. Start one that matches the default in `tests/conftest_db.py`:

```bash
docker run -d --name agd-test-pg -p 127.0.0.1:55432:5432 \
  -e POSTGRES_USER=agd -e POSTGRES_PASSWORD=agdtest \
  -e POSTGRES_DB=agd_test postgres:16
```

`TEST_DATABASE_URL` overrides the default `postgresql://agd:agdtest@127.0.0.1:55432/agd_test`.

How the fixtures work:

- `tests/conftest_db.py` drops and recreates the `public` schema once per session, runs `run_migrations()`, then truncates every table before each test.
- `tests/conftest.py` adds `tmp_data_dir`, an isolated `data/` directory with an empty `config.json`, and re-exports the database fixtures.
- `test_db` (and so `client`) binds the state stores to the test database: instances, secrets and settings written in such a test are rows, and a file written into `tmp_data_dir` is not read. A test with `tmp_data_dir` alone runs on the JSON files.
- The root `conftest.py` keeps pytest from collecting `backend`, `frontend`, `data` and `build`.
- `asyncio_mode = "auto"`; `testpaths = ["tests"]`.

Two suite runs against one database at the same time collide: both rebuild the schema and truncate. Give a second runner its own database and `TEST_DATABASE_URL`.

Run what CI runs (`.github/workflows/ci.yml`):

```bash
ruff check . --output-format concise
pytest -p no:cacheprovider -q
AGD_BRIDGE_URL=http://127.0.0.1:9/x pytest -p no:cacheprovider -q --import-mode=importlib modules
```

The third command runs the bundled modules' own tests. CI also sets `AGD_MODULE_DATA_DIR` to a temp directory for it.

The `kubernetes-kind` CI job runs `tests/test_k8s_integration.py` on a kind cluster. Locally it needs `AGD_TEST_KUBECONFIG`, `helm` and `kubectl`.

## Lint

```bash
ruff check .
```

`[tool.ruff]`: line length 120, target `py311`, rules `E`, `F`, `I`, `W`. CI fails on any finding.

## Conventions

- **Comments.** Short. What the code is and does. Rationale goes in the commit message or a spec.
- **Docs.** No em-dashes. Plain English. First line `Last updated: YYYY-MM-DD`.
- **CHANGELOG.** A commit that changes runtime behavior adds a dated entry under `[Unreleased]` in `CHANGELOG.md`.
- **Branches and review.** Every change goes to `main` through a pull request from a `joe/<feature>` branch, reviewed with the `change-review` skill and merged by squash after the merge gate passes. GitHub enforces the PR and the CI checks; the gate enforces the review. Steps: [review-process.md](review-process.md).
- **Commits.** Conventional prefixes (`feat:`, `fix:`, `docs:`, `chore:`). Author only; no `Co-Authored-By` or other trailers. No commit hook is checked into this repo, so this is by convention.
- **Secrets.** Never in code or in a config value as plain text. Use the secret store (`$NAME`) or the environment.
- **State.** New persistent state goes in a table. For a small keyed registry use a `state_store.RowStore` and write single rows (`put`, `delete`, `mutate`); do not add a JSON file under `data/` with load, change, save.
- **Syntax-check** changed Python: `python -m py_compile backend/<file>.py`.
- **Frontend styles.** Colours come from the tokens in `frontend/css/base.css`; a theme in `frontend/themes/*.json` only gives them other values. No hex colour in `frontend/js`, except the few literals `tests/js/brand_rules_check.mjs` lists with a reason. An uppercase label uses `--font-mono`. No font weight above 500. Sentence case for headings, buttons and tabs; names of products and features keep their capitals. The ellipsis is the single character. Status is said in words: a check or cross mark may sit next to a label, never in place of one.
- **Borders.** `--border-dim`, `--border-mid` and `--border-bright` are hairlines: card outlines and separators, decoration. `--border-control` is the edge of a control that has no fill of its own (input, select, textarea, the default button) and holds 3:1 against every surface in both official themes. `tests/js/contrast_check.mjs` computes the ratios from the token values; `node tests/js/contrast_check.mjs --table` prints them.
- **JS harnesses.** `for f in tests/js/*.mjs; do node "$f" || echo FAIL $f; done`. Plain Node, no dependencies, no browser.

## Adding a migration

- Add `NNN_name.sql` and `NNN_rollback.sql` in `backend/migrations/`, next free number, never reused.
- Forward files must be idempotent (`IF NOT EXISTS`, `ON CONFLICT DO NOTHING`).
- The runner applies forward files at boot, one transaction each. Rollback files are for manual use.
- Rules: `backend/migrations/README.md`.

## Adding a module

Two kinds.

**Built-in** (ships in the image, imports `backend.*`): a package `backend/modules/<id>/`.

- `__init__.py` exposing `router`, a FastAPI `APIRouter`. `register_modules()` (`backend/modules/__init__.py`) imports the package and mounts the router; a package without `router` is skipped.
- `manifest.json` is optional for a built-in (one is synthesized), but add it: `id`, `name`, `version`, `description`, and `frontend`, `routes`, `secrets_required` as needed. The model is `ModuleManifest` in `backend/module_registry.py`.
- Gate routes with `require_role` from `backend/auth_gate.py`. Scope reads with `current_workspace` and `scope_filter` from `backend/workspaces.py`.
- A failing built-in logs `Built-in module <id> FAILED to load` and the app still starts.

**Bundled or community** (optional, installed into `data/modules/<id>/`, may run isolated): copy `modules/_template/` to `modules/<id>/` and follow [`modules/README.md`](../modules/README.md). These must not import `backend.*`.

`min_app_version` in any manifest is compared with `tool.agency.module_api_version` in `pyproject.toml` (0.6.0), not with the product version. A module that needs more is registered as `incompatible` and not mounted.

Tests for a built-in go under `tests/`. A bundled module carries its own `tests/` directory.
