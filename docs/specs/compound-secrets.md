# Compound Secrets

Status: draft
Target: v0.2 (pre-beta)
Owner: The maintainer

## Problem

The secrets store is a flat `{name: encrypted_string}` map. Every `$NAME`
resolves to one string. That covers API keys, bearer tokens, and PATs, which
was enough for the AI providers we ship today.

It breaks for real MSP / agency credentials:

| Platform              | Fields needed                                            |
|-----------------------|----------------------------------------------------------|
| ConnectWise Manage    | `publicKey`, `privateKey`, `clientId`, `companyId`, `siteUrl` |
| Autotask              | `username`, `secret`, `integrationCode`, `apiZone`       |
| Datto RMM             | `apiKey`, `apiSecretKey`, `apiUrl`                       |
| Halo PSA              | `clientId`, `clientSecret`, `tenant`, `authUrl`          |
| Google OAuth2 (any)   | `clientId`, `clientSecret`, plus refresh flow            |
| Slack OAuth2          | `clientId`, `clientSecret`                               |
| AWS                   | `accessKeyId`, `secretAccessKey`, `region`               |
| Azure AD              | `tenantId`, `clientId`, `clientSecret`                   |

n8n's credential types for all of the above require the full field set in one
payload. The current Sync-to-n8n mapper (`_VALUE` sentinel) can only fill one
field, so these types are unreachable from AgeniusDesk today.

## Goals

1. Store multi-field credentials as a single logical secret.
2. Present a typed form in the UI — ConnectWise users fill 4 labeled fields,
   not a freeform blob.
3. Let Sync-to-n8n mirror compound secrets into n8n's typed credentials 1:1.
4. Preserve legacy string secrets (`$ANTHROPIC_KEY = sk-...`) verbatim, with
   no migration required.
5. No API key schema knowledge in the frontend — the backend owns templates.

## Non-goals (this iteration)

- OAuth2 redirect broker / refresh-token handling. OAuth2 compound secrets
  hold the client credentials; the user still completes the OAuth dance in
  n8n the first time. Full broker is v0.3+.
- Per-instance scoping. A compound secret is still global like today.
- Secret versioning / rotation history.

---

## Data model

`data/secrets.json` becomes heterogeneous. Each entry is either:

**Legacy (string):**
```json
"ANTHROPIC_KEY": "gAAAAAB..."
```

**Compound (object):**
```json
"CW_PROD": {
  "type": "connectwise_manage",
  "fields": {
    "publicKey":  "gAAAAAB...",
    "privateKey": "gAAAAAB...",
    "clientId":   "gAAAAAB...",
    "companyId":  "gAAAAAB...",
    "siteUrl":    "gAAAAAB..."
  }
}
```

All field values are individually Fernet-encrypted (same cipher as today —
no new key, no rotation). `type` is a template identifier from the registry
below; unknown types still round-trip (we render a generic KV editor).

### Detection rule

`isinstance(v, dict) and "type" in v and "fields" in v` → compound.
Anything else → legacy string. Keeps the migration free.

---

## Template registry

New module: `backend/modules/admin/secret_templates.py`.

```python
TEMPLATES = {
  "api_key": {
    "label": "API Key / Token",
    "fields": [{"name": "value", "label": "Key", "secret": True}],
    "n8n_types": ["*"],   # any type that needs a single value
  },
  "oauth2_client": {
    "label": "OAuth2 Client",
    "fields": [
      {"name": "clientId",     "label": "Client ID",     "secret": False},
      {"name": "clientSecret", "label": "Client Secret", "secret": True},
    ],
    "n8n_types": ["googleOAuth2Api", "slackOAuth2Api", "oAuth2Api"],
  },
  "connectwise_manage": {
    "label": "ConnectWise Manage",
    "fields": [
      {"name": "siteUrl",    "label": "Site URL",    "secret": False},
      {"name": "companyId",  "label": "Company ID",  "secret": False},
      {"name": "publicKey",  "label": "Public Key",  "secret": True},
      {"name": "privateKey", "label": "Private Key", "secret": True},
      {"name": "clientId",   "label": "Client ID",   "secret": False},
    ],
    "n8n_types": ["connectWiseManageApi"],
  },
  "aws": {
    "label": "AWS",
    "fields": [
      {"name": "accessKeyId",     "label": "Access Key ID",     "secret": False},
      {"name": "secretAccessKey", "label": "Secret Access Key", "secret": True},
      {"name": "region",          "label": "Region",            "secret": False, "default": "us-east-1"},
    ],
    "n8n_types": ["aws"],
  },
  "azure_ad": {
    "label": "Azure AD / Entra",
    "fields": [
      {"name": "tenantId",     "label": "Tenant ID",     "secret": False},
      {"name": "clientId",     "label": "Client ID",     "secret": False},
      {"name": "clientSecret", "label": "Client Secret", "secret": True},
    ],
    "n8n_types": ["microsoftOAuth2Api"],
  },
  "custom": {
    "label": "Custom (key/value)",
    "fields": [],   # user adds rows in the UI
    "n8n_types": [],
  },
}
```

Ship with: `api_key`, `oauth2_client`, `connectwise_manage`, `aws`,
`azure_ad`, `custom`. Add templates opportunistically as users hit gaps.

---

## Reference syntax

Two forms, both resolved by `decrypt_value()` in `backend/config.py`:

- `$NAME` → if legacy string, returns the decrypted string (unchanged).
  If compound, returns JSON of the decrypted `fields` dict (callers that
  know the type can parse; most places expect a string, so this is a
  footgun — see below).
- `$NAME.field` → **new**. Returns the decrypted value of that field. Errors
  with `""` if name/field missing (same failure mode as today).

**Safety rule:** the Sync-to-n8n mapper and instance API-key fields use
`$NAME.field` exclusively for compound secrets. Plain `$NAME` on a compound
is reserved for places that explicitly opt into the JSON shape (AI tool
call args, future broker). The UI guides users to the dotted form with a
subfield picker, so they almost never type a bare `$NAME` for a compound.

---

## Sync-to-n8n mapper

`backend/modules/n8n_credentials/mappings.py`:

Add a new sentinel alongside `_VALUE`:
```python
_FIELD = object()        # sentinel: {"$": "fieldName"} — resolve subfield
```

Shape updates for multi-field types:
```python
"connectWiseManageApi": {
    "compound_template": "connectwise_manage",
    "fields": {
        "siteUrl":    {"$": "siteUrl"},
        "companyId":  {"$": "companyId"},
        "publicKey":  {"$": "publicKey"},
        "privateKey": {"$": "privateKey"},
        "clientId":   {"$": "clientId"},
    },
},
```

Resolution, per field:
- If value is `_VALUE` → substitute the legacy string secret (current
  behavior). Used for single-field types only.
- If value is `{"$": "fieldName"}` → look up `fields[fieldName]` on the
  compound secret, decrypt, substitute.
- Anything else → literal (unchanged).

The Sync-to-n8n UI preloads the compound template picker to match. If the
user picked `connectWiseManageApi` but the selected secret is not a
`connectwise_manage` compound, we refuse the mirror with a clear error
("Secret type mismatch: pick a ConnectWise Manage secret").

---

## UI changes

`frontend/js/views/settings.js` (Secrets tab) — today's flat list stays, two
additions:

1. **Type picker on the Add Secret form.** Default "API Key / Token"
   (matches today). When another template is selected, the single-value
   textarea is replaced by a vertical stack of labeled inputs — secret
   fields are `type=password` with a reveal toggle, non-secret fields are
   `type=text`. `custom` renders an "add row" list.
2. **Row rendering for compound entries.** Existing row → `$NAME` code +
   "last4" + Copy/Sync/Remove. Compound row → `$NAME` code + template
   label ("ConnectWise Manage · 5 fields"), expands on click to show each
   field's masked value, per-field Copy, template-wide Sync.

No redesign — reuse the current card styling.

---

## Backend endpoints

Existing: `POST /api/admin/secrets`, `DELETE /api/admin/secrets/{name}`,
`GET /api/admin/secrets`.

Behavior changes (no new routes):

- `POST /api/admin/secrets` — payload now accepts
  `{name, type, fields}` OR the legacy `{name, value}`. Type defaults to
  `api_key` and wraps the legacy path.
- `GET /api/admin/secrets` — response items gain `type` + `fields_meta`
  (names + labels only, no values). Legacy strings return
  `{"type": "api_key", "value_hint": "sk-…abc"}`.
- New: `GET /api/admin/secret-templates` — returns the template registry,
  sanitized (labels + field metadata, no secrets). Frontend uses this to
  render the type picker and field forms.

---

## Migration

None required. Existing string secrets stay strings. The detection rule
keeps them first-class, and `$NAME` resolution is unchanged.

Adding a compound secret writes a dict entry; the old schema-agnostic
reader (`load_secrets`) already returns `dict[str, Any]`, so no signature
change.

The type hint on `load_secrets` tightens from `dict[str, str]` to
`dict[str, Any]`. `save_secrets` matches.

---

## Failure modes

- **Bare `$COMPOUND` in an API key field.** Returns JSON. AI provider
  calls choke. Mitigation: secret picker in the field autocomplete shows
  `$CW_PROD.publicKey` options, not just `$CW_PROD`. Explicit error in
  `decrypt_value` log when a compound resolves to JSON in a string
  context. Acceptable; we can tighten later.
- **Partial compound (user creates secret, closes wizard mid-flow).**
  Fields dict can be empty. Sync-to-n8n refuses with "secret is
  incomplete". UI shows an incomplete badge.
- **Template removed from registry.** Loader falls back to `custom` view.
  User can still edit / delete, just no preset labels.
- **Fernet key rotation.** Same as today — each field is an independent
  ciphertext, decrypts independently. Losing the key loses every field.

---

## File-level plan

- `backend/config.py` — widen `load_secrets` / `save_secrets` to
  `dict[str, Any]`; helper `get_secret_field(name, field) -> str`;
  extend `decrypt_value` to parse `$NAME.field`.
- `backend/modules/admin/secret_templates.py` — new, defines `TEMPLATES`.
- `backend/modules/admin/router.py` — update POST/GET payload shape,
  add `GET /secret-templates`.
- `backend/modules/n8n_credentials/mappings.py` — add `_FIELD`-style
  resolution; add 3–4 compound types (ConnectWise, Google OAuth2, AWS,
  Azure AD).
- `backend/modules/n8n_credentials/router.py` — validate compound
  template matches target n8n type before mirroring.
- `frontend/js/views/settings.js` — type picker on Add form; compound
  row renderer.
- `frontend/js/components/secret-picker.js` *(new small helper)* —
  autocomplete widget for `$NAME` / `$NAME.field` refs, used by instance
  settings, AI settings, MCP settings. Replaces the three ad-hoc pickers
  that exist today.
- `docs/overview.md` + README — one paragraph on compound secrets with
  ConnectWise example.
- Tests: `tests/test_compound_secrets.py` — round-trip, dotted
  resolution, mapper integration, migration no-op.

### Cut order (so we can ship partial if time runs out)

1. Model + storage + `$NAME.field` resolution + tests (backend only).
2. Template registry + API shape change + `GET /secret-templates`.
3. Mapper support for ConnectWise + generic OAuth2 client.
4. Frontend Add form type picker.
5. Frontend row renderer + inline expand.
6. Remaining templates (AWS, Azure AD, custom).

Steps 1–3 give backend-complete support; a power user could `curl` it in
before the UI lands. Beta-gate on step 5.

---

## Open questions

- Do we want per-field `expires_at` on OAuth2 client secrets? Probably
  yes for v0.3 when the broker lands; skip this pass.
- Should `custom` allow nested objects? No — flat string map keeps the
  UI and the mapper sane.
- Is `$NAME.field` the right syntax, or should we use `${NAME:field}`?
  Dotted is shorter and grep-friendly. Locking it in unless you hate it.

---

## Amendment: per-secret instance scope (2026-04-17)

Added after the first walkthrough — at 5+ instances, showing every
instance in every secret's Sync panel is noisy, and there's no way to
say "this ConnectWise key only applies to the MSP instance."

**Storage**: side-car file `data/secret_scope.json` keyed by secret
name → `list[str]` of allowed instance IDs. Empty list / missing key =
"allowed on all instances" (the old behavior). Side-car keeps legacy
strings and compounds sharing one mechanism with no shape changes.

**Helpers** (backend/config.py):
- `load_secret_scopes() / save_secret_scopes()`
- `get_allowed_instances(name) -> list[str]`
- `is_secret_allowed_on_instance(name, instance_id) -> bool`

**Endpoints** (backend/modules/admin/router.py):
- `GET  /api/admin/secrets/{name}/scope` — read current scope.
- `PUT  /api/admin/secrets/{name}/scope` — set scope. Empty list clears.
- `GET  /api/admin/secrets` — response gains `allowed_instances: list[str]`.
- `DELETE /api/admin/secrets/{name}` — also clears scope side-car entry.

**Mirror guard** (backend/modules/n8n_credentials/router.py): the batch
mirror endpoint refuses items whose secret is not scoped to the target
instance, with a clear "not scoped" error per item.

**UI** (frontend/js/views/secrets.js): each secret row shows an
`Applies to:` editor — chips for scoped instances with an `×` to
remove, and a `+ Add instance` dropdown of unselected ones. Empty scope
renders as a single "All instances" pill. The Sync panel filters to
scoped instances only; when the scope is empty relative to configured
instances, it shows a helpful "no instances in scope" hint instead of
mirror rows.
