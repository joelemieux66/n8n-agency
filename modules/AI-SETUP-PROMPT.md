# AI setup prompt: scaffold a new bundled module

Copy the block below into your assistant, replace the placeholders in the first
paragraph, and let it scaffold the module. It encodes the contract from
`modules/README.md`; the assistant should still read that file and
`modules/_template/` if it has repo access.

```text
You are scaffolding a new bundled module for n8n Agency under modules/ in
this repo. The module id is `<MODULE_ID>` and it should:
<ONE_SENTENCE_DESCRIPTION_OF_WHAT_THE_MODULE_DOES>.

Start by copying modules/_template/ to modules/<MODULE_ID>/ and follow this
contract exactly. modules/README.md is the authority over this summary.

HOW MODULES ARE INSTALLED (why the rules exist):
The host statically scans ONLY the modules/<id>/ subtree, shows the operator
what the manifest declares versus what the code does, and on consent copies
that ONE subtree into data/modules/<id>/. Depending on AGD_MODULE_ISOLATION
the module then runs in the host process, in a sandboxed subprocess, or in
its own container. Anything outside the subtree does not exist at runtime,
and in the isolated modes the host package (`backend`) is not importable.

HARD RULES:
1. Everything lives under modules/<MODULE_ID>/. Never import from sibling
   modules, shared repo code, or `backend.*`. The one exception is
   `backend.modules._runtime.http_bridge`, imported only inside _host.py's
   in-process branch (copy _template/_host.py verbatim and change MODULE_ID).
2. manifest.json with `id` equal to the directory name, `name`, `version`,
   `description`, `min_app_version`, `routes_prefix` = "/api/<MODULE_ID>",
   and an honest `capabilities` block:
     "capabilities": {
       "network": { "enabled": false, "hosts": [] },
       "filesystem": { "write_paths": [] },
       "subprocess": false,
       "env": [],
       "host": {
         "http": { "enabled": true, "endpoints": [ { "id": "...",
           "base_url": "https://...", "auth": { "type": "header",
           "header": "Authorization", "secret_ref": "SOME_SECRET",
           "format": "Bearer {value}" }, "methods": ["GET"],
           "verify_tls": true, "timeout_s": 30 } ] }
       }
     }
   Reach any upstream that needs a credential through host.http, never with
   a direct httpx call holding a token: the host injects the secret and the
   operator confirms the base URL and allowed methods at install.
   `secrets_required` lists the secret refs; `routes` sets the minimum role
   per path pattern (mutations need operator); `frontend.nav` only if there
   is a UI.
3. __init__.py exposes `router`, a FastAPI APIRouter prefixed /api/<MODULE_ID>.
   Do not add host auth dependencies: the host authenticates, authorizes by
   route class, and stamps X-AGD-User / X-AGD-Role headers. Read those.
4. Dependencies: standard library plus httpx, fastapi, pydantic, aiosqlite.
   No new PyPI dependencies.
5. Scanner-friendly code: literal hosts, declared write paths, no dynamic
   imports, no eval/exec/subprocess unless declared.

FRONTEND (only if the module has a UI):
- static/<view>.html is an HTML FRAGMENT (host CSS and theme variables are
  injected: .btn, .btn-primary, .btn-sm, .input, .card, var(--accent),
  var(--bg-panel), var(--text-secondary), var(--radius)); static/module.js
  loads as <script type="module">.
- It runs in a sandboxed iframe (allow-scripts, NOT allow-same-origin).
  Talk to the host only through window.AgeniusDesk:
  `await AgeniusDesk.fetch(path, opts)` (same-origin /api/ paths only),
  `AgeniusDesk.notify(message, level)`, `AgeniusDesk.navigate(view)`,
  `AgeniusDesk.openInHarness(relPath)`. The frame auto-resizes; a fresh
  iframe is created on every view open.

DELIVERABLES:
- modules/<MODULE_ID>/manifest.json
- modules/<MODULE_ID>/__init__.py exposing `router`
- modules/<MODULE_ID>/router.py and the module's own code files
- modules/<MODULE_ID>/_host.py (from the template) if host.http is declared
- modules/<MODULE_ID>/static/ (only if there is a UI)
- modules/<MODULE_ID>/README.md (what it does, endpoints, secrets, install)
- modules/<MODULE_ID>/tests/ with a conftest.py like the template's and at
  least one test that exercises the routes without network access

Verify before finishing:
  AGD_BRIDGE_URL=http://127.0.0.1:9/x pytest --import-mode=importlib modules/<MODULE_ID>
  ruff check modules/<MODULE_ID>
and re-check that the manifest declares every capability the code uses and
the code uses nothing outside its subtree. Use modules/proxmox/ as the
reference implementation.
```
