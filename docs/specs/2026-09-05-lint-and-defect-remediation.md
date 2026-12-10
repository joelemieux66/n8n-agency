---
title: Lint and defect remediation
status: proposed
created: 2026-09-05
owner: agd-architect
inputs:
  - main at 333f8ad
  - current Ruff and pytest output
reviewed: 2026-09-05, seven of nine defects re-verified against source
hands_off_to: agd-builder
---

# Lint and Defect Remediation

## 1. Scope and baseline

This is a remediation plan only. No application code was changed during the
audit.

Current Ruff output is 306 diagnostics:

| Rule | Count | Triage |
|---|---:|---|
| E501 | 103 | Cosmetic, policy decision plus manual cleanup |
| I001 | 94 | Cosmetic, safe automatic import sorting |
| F401 | 73 | Mostly cosmetic, automatic cleanup with API-surface review |
| F841 | 11 | Mostly cosmetic, inspect deferred feature stubs before removal |
| E402 | 8 | Cosmetic, manual import-order review |
| E702 | 5 | Cosmetic, manual split of semicolon statements |
| F541 | 3 | Cosmetic, safe automatic cleanup |
| E701 | 3 | Archived code only |
| F811 | 2 | One archived vendor finding, one deliberate fixture re-export |
| F821 | 2 | One real defect, one false positive |
| E741 | 1 | Cosmetic test variable rename |
| E731 | 1 | Cosmetic manual conversion to `def` |

276 diagnostics are first-party. The remaining 30 are 19 under `Archive/`
and 11 under `backend/modules/infra_bus_adapter/_vendor/`. No checked
`_archive/` path currently contributes a diagnostic. Ruff reports 169 safe
fixes and another 12 unsafe fixes across the full scan; 150 of the safe fixes
are in first-party scope.

Baseline is `664 passed, 1 skipped, 7 warnings` on two review runs. One audit
run produced `663 passed, 1 failed` on the concurrent bindings-write test in
Section 2.9, and five isolated reruns of that module all passed, so the flake
is real but rare. Four warnings are the test mocking defect in Section 2.2.
The other three are deprecations in Section 4.

There is no CI in this repository. Nothing has ever enforced Ruff or the test
suite on a push, which is how 276 first-party findings accumulated. Section 5
adds the gate before the cleanup batches so they do not accumulate again.

## 2. Confirmed Defects

### 2.1 Triage subprocess raises `NameError`

**Location:** `backend/modules/errors/router.py:433`

**Failure:** With `settings.vault_proxy_url` configured, a request to
`POST /api/errors/{execution_id}/triage` passes the live-execution pre-check,
starts the subprocess, receives a report dictionary, then raises
`NameError: TriageReport is not defined` while validating that result. The
endpoint returns HTTP 500 and marks its artifact progress as failed. The
in-process path does not reach this reference.

**Fix:** Import `TriageReport` alongside `TriageDeps` and `run` in the
function-local import block. Keep the import local because the optional agent
dependency is intentionally loaded at request time.

**Test:** Add a route test that configures a Vault URL, stubs the live n8n
execution lookup and `subprocess_runner.run`, returns a valid report dict, and
asserts HTTP 200 plus the validated report payload. It must not start a real
subprocess or contact Vault.

**Verification:**
```powershell
.venv/Scripts/python.exe -m pytest tests/test_errors_api.py -q
.venv/Scripts/python.exe -m ruff check backend/modules/errors/router.py --select F821
```
Expected: the new subprocess-path test passes and no F821 remains in the
router.

### 2.2 Ollama tests create four un-awaited mock coroutines

**Locations:** `backend/modules/n8n_proxy/client.py:51` and
`backend/modules/assistant/providers.py:1306`, triggered by both
`TestChatOllama` cases.

**Failure:** `chat()` always builds baseline context. That invokes
`n8n_client.list_workflows()`, whose `AsyncClient.get()` is not configured in
the Ollama tests. The nested `AsyncMock` then supplies coroutine-valued
`raise_for_status()` and `json()` attributes. They are created and dropped,
producing two warnings per test. `_baseline_workflow_count()` converts the
bad data into an empty count, so the test still passes.

**Decision:** This is a test-double and coverage defect, not a production
await defect. Production `httpx.Response.raise_for_status()` and `.json()` are
synchronous. Do not add `await` to either production call.

**Fix:** In `TestChatOllama`, stub
`backend.modules.n8n_proxy.client.list_workflows` with an `AsyncMock` returning
a real workflow payload, or configure the nested mocked `get()` response as a
real `httpx.Response`. Prefer the former because it isolates the provider test
from n8n client internals. Assert the baseline workflow count is represented
in the dispatched system prompt, or assert the stub was awaited once.

**Verification:**
```powershell
.venv/Scripts/python.exe -m pytest -p no:cacheprovider tests/test_providers.py -W error -q
```
Expected: 13 provider tests pass with no runtime warnings.

### 2.3 `AGD_REQUIRE_AUTH` does not cover Agents or Containers

**Locations:** `backend/modules/agents/router.py:16` and
`backend/modules/docker_mgr/router.py:23`

**Failure:** Setting `AGD_REQUIRE_AUTH=true` guards admin, modules, promote,
and n8n routers, but neither the Agents nor Containers router has
`Depends(require_trusted_request)`. A direct caller can reach the builder's
subprocess execution endpoint or container lifecycle endpoints without the
configured admin bearer token. The startup warning describes the flag as
protection for a naked-port bind, so this is a real mismatch with the exposed
security posture.

Containers is the worst of the two. `/api/containers/*` is deploy, recreate,
and destroy over the Docker socket. With the flag on and no token, that whole
surface is open. This is the highest-impact finding in the document.

The warning text at `backend/main.py:87` lists "admin, modules, n8n" as the
gated routers. It already omits `promote`, which is gated. Update the list
when the two new routers are added.

**Fix:** Apply the trusted-request dependency at router level to the privileged
Agents and Containers surfaces. Decide explicitly whether event ingest should
remain reachable to an external hook. If it must, split it onto a narrowly
authenticated ingest router rather than leaving the full Agents router open.

**Test:** With auth enabled, assert anonymous requests to `/api/agents/builder/run`
and representative Containers mutation endpoints receive 401 before any work
begins. Assert a valid bearer reaches normal request validation. Cover the
event-ingest policy selected above.

**Verification:**
```powershell
.venv/Scripts/python.exe -m pytest tests/test_auth_gate.py tests/test_agents_* -q
```
Expected: protected routes reject anonymous calls when the flag is enabled;
the chosen ingest surface remains intentionally reachable or authenticated.

### 2.4 The naked-bind warning promises what the gate cannot deliver

**Locations:** `backend/main.py:86-90` and `backend/auth_gate.py:32-35`

**Failure:** `auth_gate.py:32-35` documents that the edge headers
(`Cf-Access-Authenticated-User-Email`, `X-Forwarded-User`) are trusted
because, in the supported deployment, the app is reachable only through the
Access-gated tunnel that sets them. That is a deliberate, recorded design
assumption, not an oversight.

The defect is narrower than "edge headers are spoofable". The startup warning
at `main.py:88-90` tells an operator to set `AGD_REQUIRE_AUTH=true` "to
enforce in-app auth on a naked-port bind". On a naked bind the caller
controls the headers, so the flag enforces nothing: one header and the gate
passes. The warning sends operators to a control that does not do what it
says on exactly the deployment it names.

**Fix, immediate:** Make the warning and `config.py:70-75` truthful. The flag
adds a bearer-token path; it does not make a direct bind safe. State that the
edge-header path requires a proxy that strips client-supplied headers, and
that a naked bind must use the bearer token and nothing else.

**Judgment required, follow-up:** whether to change the gate itself.

1. Accept edge headers only when a configured trusted-proxy source is present,
   or after verifying the Cloudflare Access JWT. Bearer token otherwise.
   Strongest portable Enterprise default. Larger change; do not bundle it
   with the lint work.
2. Leave the gate as documented and rely on the corrected warning. Acceptable
   only while every supported deployment is behind the tunnel.

Do the immediate fix in this pass. Decide on the follow-up separately; it is
an auth design change, not a lint remediation.

**Test:** With auth enabled, assert the startup warning no longer claims
naked-bind enforcement. If option 1 is later selected, add the test that a
direct ASGI request carrying only an identity header receives 401, plus an
accepted-proxy or valid-JWT test for the supported edge path.

**Verification:**
```powershell
.venv/Scripts/python.exe -m pytest tests/test_auth_gate.py -q
```
Expected: existing gate tests still pass; the warning text test passes. Under
option 1, the direct-header bypass is rejected and the trusted path passes.

### 2.5 Vault subprocesses receive raw credential values

**Location:** `backend/modules/agents/subprocess_runner.py:111-130`

**Failure:** After `_build_subprocess_env()` constructs the documented
capability-only environment, `_resolve_secrets_env()` decrypts every allowed
secret and adds values such as `ANTHROPIC_API_KEY` to the child environment.
Any executed subprocess code can read the raw credential. This contradicts the
Vault specification and the security-boundary tests, which inspect only the
environment before this later update.

**Decision, 2026-09-05: option 3 now, option 1 as the follow-up.**

The current provider SDKs need an authentication path. The options were:

1. Make the Vault proxy perform the provider authentication described in the
   secret architecture, so children receive only a scope token and proxy URL.
2. Define a narrowly scoped runtime credential-fetch interface, then update
   agents to call it rather than reading provider environment variables.
3. Keep raw injection temporarily and revise the security claim and test so
   it is an explicit accepted risk.

Options 1 and 2 are feature work and belong in the Vault roadmap. Until
option 1 lands, the injection stays and the claim is corrected: the boundary
is "no inheritance from the parent environment, and exactly the contract's
allowed secrets reach the child", not "capability-only". Exposure is limited
to agents that run only when Vault is configured.

**What changed:** `tests/test_subprocess_security_boundary.py` now drives
`subprocess_runner.run` with a fake spawn, captures the real child env, and
asserts the allowed key is present with its resolved value, no other
secret-shaped key is, and parent-environment canaries never appear. Its
module docstring states the accepted risk and points here. The
`subprocess_runner.py` docstring already described the injection honestly
and is unchanged.

**Closed 2026-09-06, option 1 landed.** The runner was also found to be
aiming at the wrong proxy scheme: it set `HTTP_PROXY` only, but the Vault
proxy is an HTTPS MITM (CONNECT) proxy, so no provider traffic went
through the vault at all. Now `_build_subprocess_env` sets `HTTPS_PROXY`
to the proxy with the scope token as proxy basic-auth (the form
`agent-vault run` emits), the four CA-trust variables to the proxy's
root CA (fetched from `GET /v1/mitm/ca.pem` into `data/vault-ca.pem`
before every spawn, fail-closed), and a placeholder under each allowed
alias's SDK env var so the SDK constructs. `_resolve_secrets_env` is
gone; `decrypt_value` is never called on the spawn path. The Anthropic
service definition became custom headers (`x-api-key` and a pinned
`anthropic-version`) because the broker forwards only an allowlist of
client headers to credentialed hosts. The boundary test now asserts no
credential value reaches the child and fails if the runner resolves one.

**Verification:**
```powershell
.venv/Scripts/python.exe -m pytest tests/test_subprocess_security_boundary.py -q
```
Expected: 9 passed; the spawned environment carries exactly the allowed
secrets and nothing inherited.

### 2.6 Builder advertises Python 3.10 support but requires 3.11

**Locations:** `pyproject.toml:7` and `backend/modules/agents/builder.py:359`

**Failure:** The package declares `requires-python = ">=3.10"`, but the Builder
execution path uses `asyncio.timeout`, which was introduced in Python 3.11.
On Python 3.10, a Vault-enabled builder run reaches the SSE error handler with
`AttributeError` instead of executing or timing out correctly.

**Recommendation:** Raise `requires-python` to `>=3.11` and update the
Dockerfile base image and docs to match. Nothing argues for keeping 3.10:
there is no CI, no 3.10 environment is provisioned, development runs on 3.13,
and the container image sets the runtime. A `wait_for()` rewrite would be
paying to preserve a contract nobody exercises.

Keep 3.10 only if a known deployment runs on it. If so, replace
`asyncio.timeout` with `asyncio.wait_for()` around the existing
process-cleanup logic.

**Test:** Under the bump, the existing builder tests are sufficient; add
`python_requires` to the packaging check so an older interpreter fails at
install rather than at runtime. Under the rewrite, extract the timeout wait
into a helper and test a mocked subprocess timeout.

**Verification:**
```powershell
.venv/Scripts/python.exe -m pytest tests/test_agents_builder.py -q
```
Expected: builder tests pass on 3.13; `pyproject.toml` and the Dockerfile
agree on the minimum version.

### 2.7 Failed bundle init containers are treated as successful

**Location:** `backend/modules/docker_mgr/deployer.py:288-299`

**Failure:** A bundle member with `init` starts a one-shot container and calls
`wait()`, but discards its exit status. A nonzero init command, such as a failed
runner configuration seed, still emits "config prepared" and then starts the
dependent service with incomplete state.

**Fix:** Inspect the `wait()` result and raise on a nonzero status before
starting the member container. Keep deletion in a `finally` path so failure
cleanup is attempted without hiding the original init error.

**Test:** Mock an init container returning a nonzero `StatusCode`; assert an
error event names the member, the primary member is not created, and cleanup
is attempted. Retain a passing-status test.

**Verification:**
```powershell
.venv/Scripts/python.exe -m pytest tests/test_n8n_bundle.py -q
```
Expected: the new lifecycle tests pass. Add a dedicated deployer test module
if the existing bundle-spec tests are intentionally pure.

### 2.8 Vault workflow runs discard prompt and terminal failures

**Location:** `backend/modules/agents/router.py:295-324`

**Failure:** With Vault configured, `health-check` and `error-analyzer` accept
a custom `prompt` and `session_id` then spawn without passing either one. Their
entry points use their default prompt and fixed session ID. Also, any Vault
mint, spawn, timeout, or output failure is swallowed after the endpoint has
returned `queued: true`; unlike the in-process `AgentRunner` path, this wrapper
creates no run record or terminal failure event.

The swallow at `router.py:319-322` is a bare `except Exception: pass`. It does
not log. A Vault outage, a missing agent file, or a timeout leaves no trace
anywhere: not in the response, not in a run record, not in the log.

**Fix:** Pass the workflow-specific prompt and session values in `extra_env`.
Create a tracked run before spawning and record completion or failure, or
return a durable subprocess-run identifier that can be queried. Log the caught
exception with the run ID.

**Test:** Stub `subprocess_runner.run` and assert it receives the expected
environment for both workflows. Make it raise, then assert the persisted run
or reported status becomes failed rather than remaining invisible.

**Verification:**
```powershell
.venv/Scripts/python.exe -m pytest tests/test_agents_router.py -q
```
Expected: new subprocess-workflow tests preserve prompt/session data and make
terminal failure observable. This test module does not yet exist.

### 2.9 Bindings writes are flaky under Windows concurrency

**Location:** `backend/modules/assistant/bindings/io.py:53-70`

**Failure:** One full audit run produced `PermissionError(13, "Access is
denied")` from one of 20 simultaneous `save_bindings()` calls. Review could
not reproduce it: two full-suite runs and five isolated runs of the module
all passed. Treat it as real but rare.

The mechanism is not in doubt. `_write_lock` serializes writers only. A
concurrent reader holding the destination open makes `Path.replace()` raise a
sharing violation on Windows, and nothing catches it. When it raises, the
`.tmp` sidecar is never unlinked, so each failure also leaves an orphan file
in `data/agents/`. The docstring's claim that concurrent readers are safe
holds on POSIX and not on NTFS.

**Fix:** Retain unique temporary files and the write lock. Add a bounded retry
for transient `PermissionError` from replacement while holding the lock, and
unlink the temporary file on every terminal path. Do not weaken atomic replace
to an in-place write.

**Test:** Deterministically make the first replacement raise `PermissionError`
and the next succeed. Assert a valid final YAML file and no orphan temporary
files. Keep the concurrent-writer test as a stress signal, but do not rely on
it as the only proof.

**Verification:**
```powershell
.venv/Scripts/python.exe -m pytest tests/test_bindings_io.py -q
```
Expected: deterministic retry coverage passes and repeated full-suite runs no
longer intermittently fail on Windows.

### 2.10 Promotion re-runs duplicate live workflows on the target

**Location:** `backend/modules/n8n_promote/promote.py` (`promote`),
`backend/modules/n8n_promote/router.py` (`POST /api/promote/run`),
`frontend/js/views/promote.js:134`

**Origin:** Re-run of the v0.1 promotion bug hunt
(`docs/internal/v0.1-test-report-2026-08-21.md` on
`archive/v0.1-governed-control-plane`) against main's module, 2026-09-05.
The archive test used a schema-strict mock n8n; `tests/test_promote_e2e.py`
now does the same via `respx` with two `add_instance`-registered hosts.

| v0.1 finding | Status on main |
|---|---|
| P0-3 import payload rejected by strict n8n | Closed. `n8n_proxy/client.py::import_workflow` strips the read-only fields and defaults `settings`; the strict fake accepts every body. Pinned by `test_import_payload_is_accepted_by_schema_strict_n8n`. |
| P0-2 rollback multiplies copies | Closed 2026-09-05. main had no rollback; one now exists and is restore-or-remove only, so it cannot import a copy. |
| P0-1 promote duplicates instead of updating | **Fixed 2026-09-05.** Detail below. |

**Failure (as found):** `promote()` is create-only. `preflight()` computes
`duplicate_on_target` and `duplicate_target_id`, but `/run` never consults
them and the UI renders the duplicate as a warning that does not block the
button. Re-promoting a workflow that is already live on the target with
`activate=true` therefore leaves two active copies of the same name. For
webhook and schedule triggers that is double execution on the target. The
only mitigation is the optional `name_suffix`, which sidesteps the name
clash while still leaving both copies live.

Was recorded as a strict `xfail` until the fix below landed the same day.

The credential guard is sound: unmapped credentials import but refuse to
activate, and a supplied `cred_map` is rewritten into the nodes before
import. Both are covered in the same file.

**Fix, owner decision (Track B), decided 2026-09-05: option 1 with option
2 as the default.** `promote()` and `POST /api/promote/run` take
`replace: bool = False`. Every run now indexes the target's names and active
ids up front. A name that already exists on the target is refused with
`duplicate_target_id` in the result unless `replace` is set, in which case
`client.update_workflow` PUTs the definition onto the existing id (same
read-only strip as create, tags re-applied). A live target is left live; an
inactive one activates only when `activate` is set. A live target whose
promoted definition still has unmapped credentials is never replaced. Dry
run reports `would_replace`. The UI gained a "Replace existing on target"
checkbox with a confirm, and the preflight badge now says the workflow will
be refused rather than duplicated. Covered end to end in
`tests/test_promote_e2e.py`. Options as they were weighed:

1. **Update in place.** When `duplicate_target_id` is set, `PUT
   /api/v1/workflows/{id}` on the target instead of `POST`, preserving the
   target's id, webhook URLs, and execution history. Closest to what a
   promotion pipeline means. Needs `update_workflow` in the proxy client and
   the same read-only stripping.
2. **Refuse.** `/run` rejects any workflow whose preflight shows a duplicate
   unless the caller passes `name_suffix` or an explicit `replace=true`.
   Smallest change; pushes the decision to the operator.
3. **Deactivate the old copy.** Create the new copy, activate it, then
   deactivate `duplicate_target_id`. Keeps history but changes webhook URLs.

**Rollback (the P0-2 gap), closed 2026-09-05.** Every non-dry run is
recorded in `promotion_runs` with one `promotion_run_items` row per workflow
written (migration 004). An in-place update snapshots the target workflow
first, and no snapshot means no update. `rollback(run_id)` restores each
replaced workflow's definition and prior active state and deactivates and
deletes each created copy. It never imports, so the v0.1 failure (a rollback
that re-imported and multiplied copies) is impossible by construction.
Items are marked as they succeed, so a second rollback is a no-op; a
per-item failure leaves that item pending and the run
`partially_rolled_back`. Routes: `GET /api/promote/runs`,
`GET /api/promote/runs/{id}`, `POST /api/promote/runs/{id}/rollback`. UI:
"Roll back this promotion" on the result card and a Recent promotions
table. A created copy that was hand-edited on the target before rollback
loses those edits; the snapshot in the run record keeps the definition.

**Verification:**
```powershell
.venv/Scripts/python.exe -m pytest tests/test_promote_e2e.py -q -p no:cacheprovider
```
Expected: `22 passed`.

## 3. Deliberate or Deferred Code

- `backend/modules/errors/router.py:294` is a Ruff F821 false positive. Its
  `"ExecutionContract"` annotation is a string and the name is imported before
  construction. Add a `TYPE_CHECKING` import or targeted `# noqa: F821`; do not
  treat it as a runtime undefined name.
- `backend/modules/agents/pydantic_runner.py:109-110` resolves bindings and
  mints a grant but does not consume either result. No production caller passes
  `bindings=`, so this is an unreachable D1 implementation gap, not a current
  runtime defect. Do not delete it in an F841 sweep. Either finish the D1
  injection path as a separately approved feature or suppress the two findings
  with a tracked D1 reference.
- `tests/conftest.py:48-54` deliberately re-exports the `test_db` fixture.
  Preserve it and extend the existing targeted `noqa` to include F811.
- The archived and vendored paths should be retained, not reformatted merely to
  satisfy the active project lint gate.

## 4. Compatibility Warnings

These are not current failures, but should be cleared in the cleanup pass:

- `backend/modules/insights/router.py:32` uses FastAPI's deprecated `regex=`
  argument. Replace it with `pattern=` and retain the validation test.
- `backend/modules/notifications/router.py:30` uses the deprecated
  `@router.on_event("startup")`. Move initialization into a supported lifespan
  hook and test that default routes are still available before the first request.
- Starlette's `BlockingPortal` warning originates in the installed dependency.
  Do not suppress it in project code. Review the FastAPI and Starlette lock
  resolution when updating dependencies.

**Verification:**
```powershell
.venv/Scripts/python.exe -m pytest -p no:cacheprovider -W error::DeprecationWarning -q
```
Expected: no project-originated deprecation warnings. Reassess the third-party
warning against the selected dependency versions.

## 5. Enforcement Gate

Nothing in this repository runs Ruff or pytest on a push. Cleaning 276
findings without a gate resets the clock and nothing more. Land the gate
before the cleanup batches, not after, so every batch is checked by the thing
that will keep it clean.

**Fix:** Add a GitHub Actions workflow at `.github/workflows/ci.yml` running on
push and pull request:

- `ruff check .` against the scope set in Section 6.1.
- `pytest -p no:cacheprovider -q` against a `postgres:16` service container,
  with `TEST_DATABASE_URL` pointed at it. `tests/conftest_db.py` already reads
  that variable.

Until the cleanup batches finish, gate Ruff with `--exit-zero` and a
diff-based check so the workflow reports but does not block; flip it to
blocking as the last step of Section 6.

Optionally add a `pre-commit` config with the same `ruff check` so findings
are caught before they reach a push. This is a convenience for the developer,
not the gate.

**Verification:**
```powershell
gh workflow run ci.yml
gh run watch
```
Expected: the workflow runs Ruff and the suite against a fresh Postgres and
reports the same counts as the local baseline.

## 6. Ruff Scope and Batching

### 6.1 Exclude non-owned trees first

Add `extend-exclude` to `[tool.ruff]` for `Archive` and
`backend/modules/infra_bus_adapter/_vendor`. Use `extend-exclude`, not
`exclude`, to retain Ruff's standard exclusions. Do not add `_archive` until a
checked path actually exists. This removes 30 non-first-party findings while
leaving 276 active findings.

**Verification:**
```powershell
.venv/Scripts/python.exe -m ruff check . --output-format concise
```
Expected: no findings from either excluded tree; 276 active findings before
first-party cleanup.

### 6.2 Safe mechanical batch

After the scope decision, apply only Ruff's safe fixes in a reviewable batch:
I001, ordinary F401, and F541. Review the diff before continuing. Preserve
imports whose only purpose is package registration or re-export, using a
specific `noqa` where needed. Correct the malformed `# noqa` directive in
`tests/test_themes_api.py:29` rather than broadening suppression.

Run tests and application code in separate commits or review batches so test
import cleanup cannot mask product behavior. The initial file density is in
test fixtures, then the optional LangGraph tree, then active backend code.

**Verification:**
```powershell
.venv/Scripts/python.exe -m ruff check . --select I001,F401,F541
.venv/Scripts/python.exe -m pytest -p no:cacheprovider -q
```
Expected: no selected findings in active scope and the full suite is green.

### 6.3 Manual cleanup batch

Review each of the remaining 44 active E402, E702, E731, E741, F811, and F841
findings. Do not bulk-hoist E402 imports: several are deliberately after route
ordering or optional-dependency setup. Split semicolon statements, replace the
single lambda assignment with a named function, rename the ambiguous test
variable, and remove only F841 assignments proven to have no required side
effect. The documented D1 values remain exempt per Section 3.

**Verification:**
```powershell
.venv/Scripts/python.exe -m ruff check . --select E402,E702,E731,E741,F811,F841
```
Expected: zero selected findings, except narrowly documented intentional
suppression where import timing is required.

### 6.4 E501 decision

95 first-party lines exceed the current 120-character standard. Across the
whole current scan, a 140-character limit reduces E501 from 103 to 40, but it
still leaves 40 long lines and would weaken the stated project standard.

**Decision, 2026-09-05: option 1.** 120 retained; all 94 lines wrapped by
hand, row-addressed, in one commit (40 files, +367/-94). `ruff format
--range` was tried first and rejected: it reformats the whole enclosing
function body, which turned a 94-line wrap into a 985-line style diff. No
`noqa` was needed; every line split cleanly into implicit concatenation, a
wrapped call, or a hoisted conditional.

1. Retain 120 and wrap all first-party lines by file area. This is recommended:
   it keeps the existing contract and retains useful pressure on long prompts,
   route declarations, and command construction.
2. Raise the limit to 140, then wrap the remaining extreme lines. This reduces
   churn, but it legitimizes many currently overlong lines.
3. Ignore E501 globally. This is not recommended because it discards the only
   readability limit without isolating generated or prose-heavy files.

If option 1 is selected, wrap production code before tests, then scripts and
optional LangGraph code. Do not rewrite URLs, hashes, or generated payloads
just to meet the limit; use a targeted noqa only when splitting would reduce
clarity.

**Verification:**
```powershell
.venv/Scripts/python.exe -m ruff check . --select E501
```
Expected: zero active-scope E501 findings under the selected policy.

## 7. Execution Order

Two tracks. Track A needs no decision and can start now. Track B is blocked
on the owner's calls in 2.3, 2.5, and 6.4; it should not hold Track A.

**Track A, no decision required:**

1. Gate Containers and Agents behind `require_trusted_request` (2.3). One
   line per router. The event-ingest question is the only judgment call; gate
   everything now and carve ingest back out if a hook needs it.
2. Repair the triage subprocess import and add its route test (2.1). One
   import for a live HTTP 500.
3. Correct the naked-bind warning and config comment (2.4, immediate fix).
   Text only.
4. Make subprocess workflow prompt, session, and failure state observable
   (2.8). Replace the bare `except: pass` first; the run record can follow.
5. Validate init-container exit status (2.7).
6. Raise `requires-python` to 3.11 (2.6).
7. Harden the bindings writer with a bounded retry and temp-file cleanup
   (2.9).
8. Fix the Ollama test doubles (2.2) and clear the deprecation warnings
   (Section 4). Bounded, with focused tests.
9. Land the CI workflow in report-only mode (Section 5).
10. Exclude archived and vendored paths (6.1), then apply the safe Ruff batch
    (6.2), tests and application code as separate commits.
11. Resolve the manual Ruff findings (6.3).

**Track B, owner decisions:**

- Vault credential delivery (2.5). Option 3 on 2026-09-05, option 1 landed
  2026-09-06: the proxy performs provider auth and the child holds no
  credential.
- Auth gate follow-up (2.4, options 1 and 2). Deferred: every current
  deployment is behind the Access tunnel. Revisit when a non-tunnel
  deployment is planned.
- E501 policy (6.4). Decided 2026-09-05: 120 kept, 94 lines wrapped. Ruff
  is at zero findings on every rule.
- CI Ruff step is fully blocking as of 2026-09-05; the E501 exclusion is
  gone.
- Promotion duplicate handling (2.10). Decided 2026-09-05: refuse by
  default, update in place with `replace`. Rollback landed the same day;
  nothing in 2.10 is open.

Final gate after all approved work:

```powershell
.venv/Scripts/python.exe -m ruff check .
.venv/Scripts/python.exe -m pytest -p no:cacheprovider -W error -q
```

Expected: zero Ruff findings in active scope, `715 passed, 1 skipped`, and no
project-originated warnings.