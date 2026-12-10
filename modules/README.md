# Bundled modules

First-party optional modules shipped with n8n Agency. Each lives under
`modules/<id>/` and is installed like a community module: the same static
scan, the same consent modal, the same copy into `data/modules/<id>/`, and the
same isolation modes. The repo tree is the source; the data copy is the
installed revision. Nothing in `backend/` imports from this tree, and the
scanner flags the reverse (a module importing `backend.*`) as HIGH.

| Module | What it does |
|---|---|
| `proxmox/` | Proxmox VE cluster view with gated power and provisioning. Holds no credential: every call goes through the host `http.request` bridge. Replaces the retired built-in (`Archive/2026-09-06-builtin-proxmox/` on the branch `archive/pre-cleanup-2026-11-24`). |
| `youtube-research/` | YouTube transcription (GPU whisper sidecar, captions sidecar, or inline yt-dlp), structured breakdown plus deep dive, filed into the notes vault under `research/<topic>/` with an in-page folder picker. Sidecars are `http.request` endpoints with per-endpoint timeouts. Replaces the retired built-in (`Archive/2026-09-06-builtin-research/` on the branch `archive/pre-cleanup-2026-11-24`). |
| `_template/` | Scaffold to copy. Never listed as installable. |

## Installing

- **Settings > Modules > Bundled modules**: Install runs `/api/modules/inspect`
  with `source: "local"` (scan in place, no download), shows the consent modal
  with the capability report and any `http.request` endpoints to confirm, then
  `/api/modules/install` copies the subtree into `data/modules/<id>/`. Restart
  to activate. The row shows *update available* when the repo copy differs from
  the installed one (content hash, not a commit sha).
- **`AGD_BUNDLED_AUTO_INSTALL=proxmox,other`**: installs the listed ids on boot
  with no modal. The scan still runs; a CRITICAL finding refuses the install and
  the outcome goes to the `agd.audit` log. Declared `http.request` endpoints are
  seeded *pending*, so the operator still confirms base URLs under Settings >
  Modules > Upstream endpoints. Off by default.

Installation and isolation changes require an installation administrator. Read
access requires a viewer. Community modules run in local or cloud authentication
mode. Each module uses a container by default. An administrator can explicitly
select `subprocess` or `in_process` for fully trusted code. The deployment
variable `AGD_MODULE_ISOLATION` takes precedence over the persisted setting.
Changes apply on restart.

Install audit rows land in `module_installs`; the lock file
`data/modules-lock.json` records `repo: "local"`, `pinned_ref: "bundled"`, and
the installed tree hash.

## Contract version

`pyproject.toml` declares the module contract this build implements:

```toml
[tool.agency]
module_api_version = "0.6.0"
```

A manifest's `min_app_version` is compared with that value, not with the
product version (`0.1.0`). `backend/module_registry.py` reads it once as
`MODULE_API_VERSION`; when the key is absent it falls back to the product
version. A module that needs a newer contract is refused at install with
`Module requires app version >= X`; one already on disk is registered with
status `incompatible` and not mounted. `_template/manifest.json` ships with
`"min_app_version": "0.1.0"`; raise it only if the module depends on a later
contract.

## The contract

1. **`manifest.json`** at the module root with at least `id` and `name`. The
   `id` must match the directory name and is the install key: a lowercase
   slug of `a-z`, `0-9`, `_` and `-`, 1 to 64 characters, starting with a
   letter or digit. Declare
   `min_app_version`, `capabilities`, `secrets_required`, a `frontend.nav`
   entry if the module has a UI (`nav.label` is plain text, 1 to 40 characters,
   no `<` or `>`, no control characters; a manifest that breaks this is refused), and `routes` (route policy) for any path that
   needs more than the viewer role.
2. **`__init__.py`** exposing a `router` (a FastAPI `APIRouter`), prefixed
   `/api/<id>`.
3. **Self-contained.** No imports from sibling modules or shared repo code.
   Only `modules/<id>/` is installed. Do not import `backend.*` either: in
   `subprocess` and `container` isolation the host is not importable, and in
   `in_process` the scanner flags it. The one permitted host import is
   `backend.modules._runtime.http_bridge`, and only from the `_host.py` facade
   when the manifest declares `host.http`.

## Declaring capabilities

The `capabilities` block is the honest statement of what the module does. The
scanner reconciles it against the code; an undeclared capability it detects is
a HIGH finding, an unused declaration is INFO.

```jsonc
"capabilities": {
  "network": { "enabled": false, "hosts": [] },        // direct outbound; prefer host.http
  "filesystem": { "write_paths": ["research"] },       // relative to the workspace vault
  "subprocess": false,
  "docker": false,                                     // Docker daemon access; root-equivalent on the host
  "env": ["SOME_OPTIONAL_URL"],
  "host": {
    "assistant": true,                                  // tool-free completions via the host
    "http": {                                           // host-mediated HTTP with injected secrets
      "enabled": true,
      "endpoints": [{
        "id": "upstream",
        "base_url": "https://api.example.com/v1",
        "auth": { "type": "header", "header": "Authorization",
                  "secret_ref": "MY_TOKEN", "format": "Bearer {value}" },
        "methods": ["GET", "POST"],
        "verify_tls": true,
        "timeout_s": 30                                 // per-call read timeout, 1..1800
      }]
    }
  }
}
```

- `host.http` is the right way to reach an upstream that needs a credential.
  The host owns the base URL (confirmed by the operator at install), injects the
  secret at egress, pins the resolved address, and refuses methods the operator
  did not grant. Module code names an endpoint id and a relative path; it
  never sees the token. Copy `_template/_host.py` for the dual-mode facade.
  `timeout_s` (default 30, max 1800) is the read timeout the host applies to
  that endpoint; declare it for long-running upstreams such as a transcriber.
- `network.hosts` is an allowlist for direct calls (globs allowed). Empty with
  `enabled: true` means any host and is itself flagged.
- `filesystem.write_paths` are vault-relative. Writes through the host bridge
  (`notes.*`) are scoped to these paths server-side.
- `docker: true` declares Docker daemon access. Undeclared use is HIGH;
  declared use is still shown to the operator as INFO before consent.
- `secrets_required` declares credentials the operator supplies in Settings >
  Secrets; the module reads them only through `host.http` auth.

## Route policy and identity

The host authenticates every `/api/<id>/*` request before it reaches the
module, strips any client-supplied `X-AGD-*` headers, applies the manifest's
`routes[].min_role` (mutating methods never below operator), and stamps the
trusted identity: `X-AGD-User`, `X-AGD-User-Id`, `X-AGD-Role`,
`X-AGD-Auth-Source`. Read those headers; do not add host auth dependencies.

## What the scanner flags

| Severity | Examples |
|---|---|
| CRITICAL | `eval`/`exec`, `os.system`, dynamic imports, `pickle` loads, `ctypes` |
| HIGH | undeclared network, subprocess, docker, env reads, or host bridge use; off-allowlist hosts; raw sockets; writes outside declared paths; secret-store access; `backend.*` imports |
| MEDIUM | out-of-tree reads, dynamic attribute access, large opaque literals, cross-module imports |
| INFO | over-declaration, declared host bridge use, `verify_tls: false`, mutating endpoint methods |

## Host contributions

`manifest.contributes` lets a module feed host panes without shipping UI. Each path is a subpath under the module's API prefix, read through one authenticated request; a failing contributor drops out without breaking the pane.

```json
"contributes": {
  "fleet_health": "fleet-health",
  "dashboard_cards": [{"id": "spend", "title": "Spend today", "size": "half", "data": "card"}]
}
```

- `fleet_health`: `GET` returns `{"rows": [{label, status, metrics: [{label, value}], detail_url?, reachable?, error?}]}`, merged into the Fleet view.
- `dashboard_cards`: each card becomes a pinnable Overview widget `module:{id}:{card_id}`. `GET {data}` returns `{title?, metrics: [{label, value, sub?}], rows?: [{label, value, sub?}], footer?, link?}`; `size` is `half` or `full`.

## Frontend (sandboxed iframe)

A `frontend.nav` view ships as an HTML fragment plus optional `module.js`
under `static/`, served at `/modules/<id>/static/`. The host loads it in an
iframe with `allow-scripts` and without `allow-same-origin`: no host DOM,
window, cookies, or storage. The host wraps the fragment with its CSS and the
active theme's variables (`.btn`, `.input`, `.card`, `var(--accent)`,
`var(--bg-panel)`, ...), re-syncs them on theme change, and auto-resizes the
frame. Talk to the host only through `window.AgeniusDesk`:

- `await AgeniusDesk.fetch(path, opts)` calls the module’s own `/api/<id>` routes
  with the viewer’s session. Supply the body as a string. Supported headers are
  `Accept` and `Content-Type`. Redirects are rejected.
- `AgeniusDesk.notify(message, level)`, `AgeniusDesk.navigate(view)`,
  `AgeniusDesk.openInHarness(relPath)` (opens a vault path in the Harness view).

The frame inherits the host's Content-Security-Policy (since 2026-11-24,
`docs/security.md`): scripts, styles, fonts and images load from the host's
origin only, and `fetch` to another host is refused. Ship every asset under
`static/` and import it by relative path, as `youtube-research` does with
`static/vendor/marked.esm.js`. Inline scripts, inline handlers and inline
styles still work. Reach the network through the module's backend.

## Tests and lint

Each module carries its own `tests/`. From the repo root:

```
AGD_BRIDGE_URL=http://127.0.0.1:9/x pytest --import-mode=importlib modules
ruff check modules
```

`AGD_BRIDGE_URL` routes `_host.py` down its isolated branch so tests never
import the host. CI runs this alongside the main suite. The host-side contract
test for the proxmox module (`tests/test_proxmox_bridge_contract.py`) drives a
real subprocess worker through the bridge.

## Dependencies

Modules run inside the n8n Agency Python environment (or a worker built
from the same image). Standard library plus what the host ships: `httpx`,
`fastapi`, `pydantic`, `aiosqlite`. No per-module pip installs; an unmet
import fails the module at load.

`aiosqlite` comes from the `modules` extra and `yt-dlp` (inline captions in
`youtube-research`) from the `youtube` extra. The image installs both. A source
install needs `pip install -e '.[modules,youtube]'` before it installs a
bundled module; the `dev` extra carries `aiosqlite` for the tests.

Building a module with an AI assistant? Give it `AI-SETUP-PROMPT.md`.
