# My Module (template)

Copy this directory to `modules/<your-id>/`, then rename `id`, `name`,
`routes_prefix`, and the `/api/my-module` prefix together. `_template/` itself
is never listed as installable (module ids cannot start with an underscore).

What is here:

| File | Role |
|---|---|
| `manifest.json` | id, capabilities, secrets, nav entry, route policy. Declare truthfully; the scanner reconciles it against the code. |
| `__init__.py` | exposes `router` |
| `router.py` | routes; identity arrives as host-stamped `X-AGD-*` headers |
| `_host.py` | dual-mode host facade for `http.request` (isolated worker or in-process); copy verbatim, change `MODULE_ID` |
| `static/index.html`, `static/module.js` | the view, an HTML fragment plus a script, loaded in a sandboxed iframe |
| `tests/` | route tests that run without the host |

Run the tests from the repo root:

```
AGD_BRIDGE_URL=http://127.0.0.1:9/x pytest --import-mode=importlib modules/<your-id>
```

Install from Settings > Modules > Bundled modules, or list the id in
`AGD_BUNDLED_AUTO_INSTALL`. The contract is in `modules/README.md`.
