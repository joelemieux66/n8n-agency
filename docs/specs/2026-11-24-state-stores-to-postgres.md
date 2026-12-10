# State stores move from JSON files to Postgres

Status: BUILT 2026-11-24 on branch `fix/state-stores-postgres` (issue #30). Approved by the owner on 2026-11-24. Section 7 lists what is left.

## 1. Problem

Instances, secrets, secret scopes, MCP servers, feature switches, assistant config and several small registries lived in `data/*.json`. Every write was load, change, save, with no lock:

- Two requests that overlapped lost one of the writes. The clearest case was the credential mirror, which loads its state, waits on n8n, then saves.
- Two replicas (the Helm chart) each had their own copy of the files and did not share this state.
- A crash in the middle of a write could leave a truncated file.

Postgres is already required, so the state moves there.

## 2. Inventory (base `c61d0f2`)

Call sites are counted outside the owning module, in `backend/`, `modules/` and `scripts/`.

### State, moved to Postgres

| File | Owner | Accessors | Encrypted values | Call sites | Callers | Table |
|---|---|---|---|---|---|---|
| `config.json`, key `instances` | `backend/config.py` | `get_instances`, `get_instance_by_id`, `get_active_instance`, `add_instance`, `update_instance`, `remove_instance`, `set_instance_topology`, `set_instance_workspace`, `instance_ids_in` | `api_key`, `owner_password`, `events_token` (Fernet, or a `$ref`) | 134 in 50 files | sync, from sync and async code | `n8n_instances` |
| `config.json`, key `mcp_servers` | `assistant/mcp_client.py` | `get_mcp_servers`, `save_mcp_servers`, `put_mcp_server`, `change_mcp_server`, `remove_server` | `token` (Fernet, or a `$ref`) | 8 in 4 files | sync and async | `mcp_servers` |
| `config.json`, key `features` | `backend/features.py` | `enabled`, `gate`, `set_state`, `carry_legacy_overrides` | none | 15 in 11 files | sync, on every request | `feature_flags` |
| `config.json`, key `assistant` | `assistant/router.py`, `providers.py`, `rag.py` | `load_config().get("assistant")`, `assistant_config`, `write_assistant` | `api_key`, `fallback_api_key` (Fernet, or a `$ref`) | part of the 32 below | sync | `assistant_settings` |
| `config.json`, every other key (`active_instance`, `setup_complete`, `theme`, `backups`, `langgraph`, `module_isolation`, `telemetry_enabled`, `vault`, `proxmox`, `_migrations`, `workspaces_imported`, legacy `workspaces` and `feature_overrides`) | `backend/config.py` and the module that owns the key | `load_config`, `save_config`, `get_active_instance_id`, `set_active_instance`, `get_active_theme`, `is_setup_complete` | none | 32 in 18 files | sync | `app_settings` |
| `secrets.json` | `backend/config.py`, `admin/router.py` | `load_secrets`, `save_secrets`, `set_secret`, `has_secret`, `promote_to_secret`, `resolve_ref`, `decrypt_value`, `get_secret_field` | every value (Fernet); compound entries encrypt each field | 149 in 55 files | sync | `secret_store` |
| `secret_scope.json` | `backend/config.py`, `admin/router.py` | `load_secret_scopes`, `save_secret_scopes`, `get_allowed_instances`, `is_secret_allowed_on_instance` | none | 9 in 3 files | sync | `secret_scopes` |
| `docker_hosts.json` | `docker_mgr/hosts.py` | `list_hosts`, `get_host`, `add_host`, `update_host`, `archive_host` | none (`$refs` only) | 8 in 3 files | sync | `docker_hosts` |
| `clusters.json` | `k8s_mgr/clusters.py` | `list_clusters`, `get_cluster`, `add_cluster`, `update_cluster`, `archive_cluster` | none (`$refs` only) | 14 in 6 files | sync | `k8s_clusters` |
| `module-endpoints.json` | `_runtime/endpoints.py` | `get`, `list_for`, `seed`, `update`, `repin`, `remove_module` | none (auth is a `$ref`) | 8 in 3 files | sync | `module_endpoints` |
| `credential_mirrors.json` | `n8n_credentials/router.py`, used by `n8n_promote/promote.py` | `_load_mirrors`, `_save_mirrors` | none (ids and names) | 9 in 2 files | sync, with awaits between load and save | `credential_mirrors` |

### State, left on disk

| File | Owner | Why it stays | What changed |
|---|---|---|---|
| `template_state/<template>/<instance>.json` | `docker_mgr/template_state.py` (12 call sites) | Legacy and adopted bundles keep key material here in plain text, mode 600. A table would put that in database dumps. Bundles also belong to one Docker host | Merge-on-write runs under the process lock; the write is temp file, fsync, rename, created mode 600 |
| `modules-lock.json` | `modules/installer.py` | It describes the module tree under `data/modules/` on the same volume. In a table it would disagree with a replica whose tree differs | Read-modify-write under the process lock, atomic replace |
| `users.json` | `admin/router.py` (`/api/admin/users`) | Legacy. Accounts used for sign-in are tables since migration 015; this file is only their import source and the legacy route | Read-modify-write under the process lock, atomic replace |
| `api_keys.json` | `public_api/api_keys.py` | Import source for the `api_keys` table. Nothing in the app writes it any more | `save_api_keys` writes atomically |
| `price_book.json` | `backend/pricing.py` | Mostly a cache of fetched prices. It also carries operator price overrides, which are state: see section 7 | Read-modify-write under the process lock, atomic replace |
| `run/workers.json` | `_runtime/supervisor.py` | Pids of this host's module workers. Process-local by nature | Atomic replace |
| `ssh_known_hosts`, `.vault_admin_token`, `.vault_admin_creds`, `vault-ca.pem` | `docker_mgr/tunnels.py`, `vault/client.py` | Not JSON stores. Single writer each. See section 7 for `ssh_known_hosts` | None |

### Not state

| Path | What it is |
|---|---|
| `k8s/<cluster>/<release>/values.yaml`, `release.json` | Rendered Helm values and the release record, an artifact of a deploy |
| `backups/<instance>/<stamp>.json` | Workflow snapshots |
| `workspace/` | The notes vault |
| `modules/` | Installed module trees |
| `templates/*.json`, `vault-default-services.json`, `vault-credential-opt-in.json` | Operator-supplied input, read only |
| Agent run artifacts (`output.json`, `eval.json`, `progress.json`) | Per-run output |

## 3. Design

### 3.1 Tables (migration 026)

One table per store. Every table has the same shape:

```sql
key        TEXT PRIMARY KEY
value_json TEXT NOT NULL                      -- the record, as JSON text
pos        BIGINT GENERATED BY DEFAULT AS IDENTITY   -- list order
updated_at TEXT NOT NULL DEFAULT agd_now()
```

JSON is text, not `jsonb`, because `jsonb` reorders object keys and the UI lists compound secret fields in stored order. This is also what the code base does elsewhere (`attributes_json`, `projects_json`).

Row keys:

| Table | Key | Value |
|---|---|---|
| `n8n_instances` | instance id | the instance record |
| `mcp_servers` | server id | the server record |
| `feature_flags` | `profile`, or `overrides.<feature id>` | profile id, or `true`/`false` |
| `assistant_settings` | setting name (`provider`, `model`, `jobs`, ...) | its value |
| `app_settings` | top-level config key | its value |
| `secret_store` | secret name | encrypted string, or `{type, fields}` with each field encrypted |
| `secret_scopes` | secret name | list of instance ids |
| `docker_hosts`, `k8s_clusters` | id | the record |
| `module_endpoints` | `<module id>/<endpoint id>` | one pinned endpoint revision |
| `credential_mirrors` | `<instance id>/<secret name>` | the n8n credential it was mirrored to |

`state_versions (store, version, updated_at)` holds one counter per store.

The 001 tables `instances` and `secrets` have a different shape and no reader. They are left alone, so the new tables are `n8n_instances` and `secret_store`.

### 3.2 The layer (`backend/state_store.py`)

`RowStore(name, table, file=adapter)` is one store. Its API is synchronous, because the accessors in `backend/config.py` are synchronous and are called from several hundred places in both sync and async code.

- **Reads** come from a process cache of `key -> JSON text`, loaded on first use. Every read parses the text, so callers get their own copy and may change it, as they could with a freshly read file.
- **Writes** are row writes in one Postgres transaction: `put`, `delete`, `apply` (several stores in one transaction) and `mutate(key, fn)`, which reads the row `FOR UPDATE`, hands it to `fn` and writes the result. The same transaction bumps the store's row in `state_versions`. The cache is updated after commit.
- **Sync callers reach Postgres through a bridge**: one daemon thread with its own event loop and a two-connection asyncpg pool. A sync call submits a coroutine and waits for the result. The alternative was a sync driver, but `psycopg2` is only in the `langgraph` extra and adding a core dependency was out of scope. A call made on the main event loop blocks it for one round trip, which is what the file write it replaces did. Statements time out after 10 seconds and a caller waits at most 15.
- **Other replicas** learn of a change through the version rows. A read checks them when the last check is older than `AGD_STATE_SYNC_SEC` (default 2 seconds, one small query for all stores) and reloads the stores whose version moved. A failed check serves the cached rows, logs a warning at most once a minute and tries again after 30 seconds. LISTEN/NOTIFY was not used: it needs a dedicated connection with reconnect handling and would still need this poll as a safety net.
- **A write after a missed change** reloads instead of patching the cache: the version returned by the write is compared with the cached version plus one.
- **A process lock** (`state_store.LOCK`, re-entrant) is held around every mutation.

### 3.3 Whole-document callers

Thirty-two call sites use `load_config()`, change a key and call `save_config()`. They were not rewritten. In Postgres mode `load_config()` returns a dict that remembers the rows it was built from, and `save_config()` writes only the rows that differ from that snapshot. Two saves that change different rows both survive, and a row someone else changed in between is not reverted. `load_secrets()` / `save_secrets()`, the scope functions, module endpoints and credential mirrors work the same way (`state_store.load_doc`, `save_doc`, `load_nested`, `save_nested`). A plain dict passed to a save replaces the store, as before.

The hot mutators write rows directly: instance add, update, remove, topology, workspace and active instance; `set_secret` and `promote_to_secret`; MCP server add, edit and remove; feature switches; assistant config; Docker host and cluster add, update and archive. Instance, MCP server, host and cluster edits use `mutate`, so two replicas that change different fields of one record both keep theirs. Two writes of the same field are last write wins on that row.

### 3.4 Encryption

Unchanged. A value is encrypted with `encrypt_value` before it reaches the store, exactly as before it reached the file, and the row holds the same `fernet:` text or `$ref`. The import copies the stored text as it is. Nothing decrypts on the way in or out, and `SECRET_KEY` handling is untouched. No decrypted value is logged.

With more than one replica the key must come from the environment (`SECRET_KEY`), not from `data/.secret_key`, or each replica would encrypt with its own file key. Both deploy packages already set it.

### 3.5 Without a database

`state_store.bind()` routes the stores at Postgres. The lifespan calls it right after migrations. An unbound process (a unit test without the database fixture, a script) uses the JSON files through each store's file adapter, with the process lock and an atomic replace. `scripts/langsmith_eval.py` calls `bind_if_database()`, which binds when `DATABASE_URL` or `PGHOST` is set and the database answers.

Subprocess agents (`backend/modules/agents/subprocess_runner.py`) get a scrubbed environment without the database URL and talk to the dashboard over HTTP. They do not read these stores. Module workers have no `backend` imports and go through the host bridge, which runs in the bound host process.

## 4. Import once at boot

`state_store.run_imports()` runs in the lifespan after the bind, before the account bootstrap. For each file:

1. The file does not exist: nothing happens.
2. A table it feeds already holds rows: the file is not read. A warning says so on every boot until the file is renamed or removed.
3. Otherwise the file is parsed strictly and its rows are inserted in one transaction, under an advisory lock so two replicas that start together import once.
4. The file is renamed to `<name>.imported-<UTC date>` (for example `config.json.imported-2026-11-24`). It is never deleted. An empty file is renamed too.

`config.json` is one unit: it is imported when all five of its tables are empty. The other files are `secrets.json`, `secret_scope.json`, `docker_hosts.json`, `clusters.json`, `module-endpoints.json` and `credential_mirrors.json`.

An unreadable file or a failed insert stops start-up: `state_store` is in `startup_state.CRITICAL`, the log says `state store start-up failed, refusing to start`, and the file stays in place. A second boot after a good import finds no file and does nothing. If the rename fails (a read-only mount), the import still stands and later boots take path 2.

Pre-seeding a `config.json` or `secrets.json` into an empty install keeps working: the first boot imports it. Neither `scripts/` nor `deploy/` seeds these files today; they register instances over the API.

## 5. Tenancy

Unchanged in meaning. An instance record carries `workspace_id`; missing or unknown reads as `default` (`config.workspace_of`). `n8n_instances.workspace_id` is a generated column over the record with the same default for a missing value, indexed, so SQL can join `workspaces` to reach `org_id`.

There is no stored `org_id` column on purpose. The org is derived through the workspace everywhere today, and a second copy would have to be kept in step when a workspace is archived or an unknown id falls back to `default`. `SELECT i.key, w.org_id FROM n8n_instances i JOIN workspaces w ON w.id = i.workspace_id` gives it.

## 6. Tests

- `tests/test_state_store.py`: the layer. File mode, row round trips, order, copies, `mutate`, one transaction across stores, diff saves, thirty concurrent transactions on separate connections, threads, two store objects on one table converging through the version row, the back-off, the import rules.
- `tests/test_state_config.py`, `test_state_secrets.py`, `test_state_mcp_features_assistant.py`, `test_state_registries.py`: each store, including the lost-write cases of issue #30 and a check that no row holds a throwaway plaintext value.
- `tests/test_startup_state.py`: the lifespan imports `config.json` and refuses to start on an unreadable one.
- The database fixture (`tests/conftest_db.py`) binds the stores, so every test that has a database runs on the Postgres path. Tests with only `tmp_data_dir` run on the file path.

## 7. What is left

- **`template_state`** stays on disk (section 2). Moving it needs the legacy plain-text keys promoted into the secrets store first.
- **Price overrides** in `price_book.json` are operator state in a cache file. Two replicas do not share them. They belong in a table.
- **`ssh_known_hosts`** pins the host keys of remote Docker hosts per data volume. A second replica has to trust each host again.
- **`modules-lock.json`** and the module tree are per volume. Running modules on two replicas needs a shared volume or an install step per replica.
- **`/api/admin/users`** still reads and writes `users.json`. It is a legacy route; the account tables are the record.
- **The in-process scheduler** (backups) and other leader-less loops still assume one replica. This change makes the state shared; it does not make every background loop safe to run twice.
- **Subprocess agents and MCP bindings**: `AgentRunner` resolves MCP bindings in the process it runs in. A subprocess agent started with bindings would look for MCP servers in `data/config.json`, which no longer exists after the import. The two shipped subprocess entry points start no bindings. If that changes, resolve the bindings in the parent and pass them in; do not hand the database URL to a process that is meant to hold no credentials.
- **The archived `*.imported-<date>` files** stay in the data volume. `secrets.json.imported-<date>` still holds every secret as it was at import, encrypted. Remove it once a database backup that follows the import exists.
- **The 001 tables `instances` and `secrets`** are still unused and could be dropped in a later migration.
